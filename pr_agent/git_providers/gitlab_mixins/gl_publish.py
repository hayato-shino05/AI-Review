from gitlab import GitlabError
from requests.exceptions import RequestException

from pr_agent.algo.inline_comment_dedup import (
    get_inline_comment_store,
    marker_fingerprints,
)
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from ._shared import (
    _eligible_own_inline_thread,
    _flagged_line_removed,
    _is_outdated_own_inline_thread,
    _removed_lines_from_patch,
)


class PublishMixin:
    def publish_description(self, pr_title: str, pr_body: str) -> None:
        try:
            if pr_title is not None:
                self.mr.title = pr_title
            self.mr.description = pr_body
            self.mr.save()
        except (GitlabError, RequestException) as e:
            get_logger().exception(f"Could not update merge request {self.id_mr} description: {e}")
            raise

    def publish_comment(self, mr_comment: str, is_temporary: bool = False, as_thread: bool = False):
        if is_temporary and not get_settings().config.publish_output_progress:
            get_logger().debug(f"Skipping publish_comment for temporary comment: {mr_comment}")
            return None
        mr_comment = self.limit_output_characters(mr_comment, self.max_comment_chars)
        # Reply to the triggering GitLab discussion only when explicitly enabled and available.
        if (not is_temporary and self.should_reply_to_trigger_comment()
                and (comment_id := get_settings().get("comment_id", ""))):
            try:
                return self.reply_to_comment_from_comment_id(comment_id, mr_comment)
            except Exception as e:
                get_logger().warning(f"Failed to reply to trigger discussion, falling back to a note: {e}")

        # When as_thread is set (only the review's final comment requests this), post it as a resolvable
        # thread (discussion) instead of a plain note. Temporary progress comments are never threaded.
        if as_thread and not is_temporary:
            try:
                discussion = self.mr.discussions.create({'body': mr_comment})
            except (GitlabError, RequestException) as e:
                get_logger().warning(f"Failed to publish comment as a thread, falling back to a note: {e}")
            else:
                # Return the underlying note so callers keep note-level semantics (edit/remove/url by id).
                # The thread already exists here, so a failure must not fall back to a note
                # (it would duplicate the review); return None instead.
                try:
                    return self.mr.notes.get(discussion.attributes['notes'][0]['id'])
                except (GitlabError, RequestException, KeyError, IndexError, TypeError) as e:
                    get_logger().warning(f"Published review thread but failed to fetch its note: {e}")
                    return None
        comment = self.mr.notes.create({'body': mr_comment})
        if is_temporary:
            self.temp_comments.append(comment)
        return comment

    def edit_comment(self, comment, body: str):
        body = self.limit_output_characters(body, self.max_comment_chars)
        self.mr.notes.update(comment.id,{'body': body} )

    def unresolve_comment_thread(self, comment):
        try:
            # Notes carry their own resolution state; skip the full discussions scan (the API offers no
            # note -> discussion lookup) unless the note reports it is actually resolved.
            if getattr(comment, 'resolvable', None) is False or getattr(comment, 'resolved', None) is False:
                return
            for discussion in self.mr.discussions.list(iterator=True, per_page=100):
                notes = discussion.attributes.get('notes', [])
                if not any(note.get('id') == comment.id for note in notes):
                    continue
                if any(note.get('resolvable') and note.get('resolved') for note in notes):
                    discussion.resolved = False
                    discussion.save()
                return
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to reopen resolved review thread: {e}")

    def resolve_comment_thread(self, comment_id) -> bool:
        # Resolves by note id. /ask_line addresses threads by discussion id instead, so
        # supports_thread_resolution() stays False and that path keeps skipping GitLab.
        try:
            for discussion in self.mr.discussions.list(iterator=True, per_page=100):
                notes = discussion.attributes.get('notes', [])
                if not any(note.get('id') == comment_id for note in notes):
                    continue
                if any(note.get('resolvable') and not note.get('resolved') for note in notes):
                    discussion.resolved = True
                    discussion.save()
                    return True
                return False
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to resolve comment thread: {e}")
        return False

    def resolve_outdated_inline_threads(self):
        if not get_settings().get("GITLAB.RESOLVE_OUTDATED_INLINE_THREADS", False):
            return
        own_user_id = self._get_own_user_id()
        try:
            current_head_sha = self.mr.diff_refs['head_sha']
        except (KeyError, TypeError, AttributeError):
            current_head_sha = None
        if own_user_id is None or not current_head_sha:
            get_logger().warning(
                f"Skipping outdated inline thread cleanup on merge request {self.id_mr} "
                f"(bot user: {own_user_id}, current head sha: {current_head_sha})"
            )
            return
        try:
            discussions = self.mr.discussions.list(get_all=True)
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to list discussions of merge request {self.id_mr}: {e}")
            return
        resolved = 0
        released_fps = set()
        for discussion in discussions:
            discussion_id = getattr(discussion, 'id', None)
            try:
                if not _is_outdated_own_inline_thread(discussion, own_user_id, current_head_sha):
                    continue
                discussion.resolved = True
                discussion.save()
                resolved += 1
                for note in discussion.attributes.get('notes') or []:
                    if isinstance(note, dict):
                        released_fps |= marker_fingerprints(note.get('body'))
            except (GitlabError, RequestException) as e:
                get_logger().warning(f"Failed to resolve outdated inline thread {discussion_id}: {e}")
        if released_fps:
            get_inline_comment_store(self).release(released_fps)
        if resolved:
            get_logger().info(
                f"Resolved {resolved} outdated inline thread(s) on merge request {self.id_mr}")

    def _removed_lines_since(self, base_sha: str, head_sha: str) -> dict:
        """Base-side line numbers removed per path between two commits, via repository_compare."""
        removed = {}
        try:
            project = self.gl.projects.get(self.id_project, lazy=True)
            # straight=True: direct base..head comparison. The default merge-base
            # comparison reports lines dropped by a rebase/merge as removed, which
            # would resolve threads whose flagged code still exists at head.
            comparison = project.repository_compare(base_sha, head_sha, straight=True)
        except (GitlabError, RequestException) as e:
            get_logger().warning(
                f"Could not compare {base_sha[:12]}..{head_sha[:12]} for fixed-thread detection: {e}")
            return removed
        if isinstance(comparison, dict):
            diffs = comparison.get('diffs', []) or []
        else:
            diffs = getattr(comparison, 'diffs', []) or []
        for diff in diffs:
            # Compare entries are dicts in practice; normalize object-shaped
            # responses the same way the incremental-review path does.
            if not isinstance(diff, dict):
                diff = {key: getattr(diff, key, None)
                        for key in ('new_path', 'old_path', 'diff')}
            path = diff.get('old_path') or diff.get('new_path')
            if path:
                removed.setdefault(path, set()).update(_removed_lines_from_patch(diff.get('diff')))
        return removed

    def reconcile_code_suggestion_threads(self) -> int:
        if not get_settings().get("GITLAB.AUTO_RESOLVE_FIXED_INLINE_THREADS", False):
            return 0
        if getattr(self, '_fixed_threads_swept', False):
            return 0  # one sweep per process: repeats only burn API calls
        own_user_id = self._get_own_user_id()
        try:
            current_head_sha = self.mr.diff_refs['head_sha']
        except (KeyError, TypeError, AttributeError):
            current_head_sha = None
        if own_user_id is None or not current_head_sha:
            get_logger().warning(
                f"Skipping fixed inline thread cleanup on merge request {self.id_mr} "
                f"(bot user: {own_user_id}, current head sha: {current_head_sha})"
            )
            return 0
        try:
            discussions = self.mr.discussions.list(get_all=True)
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to list discussions of merge request {self.id_mr}: {e}")
            return 0
        self._fixed_threads_swept = True
        # Threads pinned to the same head share one compare call.
        removed_lines_cache = {}

        def removed_lines_for(position) -> dict:
            recorded = position.get('head_sha')
            if not recorded or recorded == current_head_sha:
                return None  # nothing pushed since the comment - nothing could be fixed yet
            if recorded not in removed_lines_cache:
                removed_lines_cache[recorded] = self._removed_lines_since(recorded, current_head_sha)
            return removed_lines_cache[recorded]

        resolved = 0
        released_fps = set()
        for discussion in discussions:
            discussion_id = getattr(discussion, 'id', None)
            try:
                notes = discussion.attributes.get('notes') or []
                # Cheap eligibility guards first: ineligible discussions must not
                # trigger a repository_compare call.
                position = _eligible_own_inline_thread(discussion, own_user_id)
                if position is None:
                    continue
                removed_lines = removed_lines_for(position)
                if removed_lines is None:
                    continue
                if not _flagged_line_removed(position, removed_lines):
                    continue
                discussion.resolved = True
                discussion.save()
                resolved += 1
                for note in notes:
                    if isinstance(note, dict):
                        released_fps |= marker_fingerprints(note.get('body'))
            except (GitlabError, RequestException, KeyError, TypeError) as e:
                get_logger().warning(f"Failed to resolve fixed inline thread {discussion_id}: {e}")
        if released_fps:
            get_inline_comment_store(self).release(released_fps)
        if resolved:
            get_logger().info(
                f"Resolved {resolved} fixed inline thread(s) on merge request {self.id_mr}")
        return resolved

    def reply_to_comment_from_comment_id(self, comment_id: int, body: str):
        body = self.limit_output_characters(body, self.max_comment_chars)
        discussion = self.mr.discussions.get(comment_id)
        return discussion.notes.create({'body': body})

    def remove_initial_comment(self):
        try:
            for comment in self.temp_comments:
                self.remove_comment(comment)
        except (GitlabError, RequestException, AttributeError) as e:
            get_logger().exception(f"Failed to remove temp comments, error: {e}")

    def remove_comment(self, comment):
        try:
            comment.delete()
        except (GitlabError, RequestException) as e:
            get_logger().exception(f"Failed to remove comment, error: {e}")

    def add_reaction(self, issue_comment_id: int, reaction: str) -> int | None:
        try:
            if not self.id_mr:
                get_logger().warning("Cannot add a reaction: merge request ID is not set.")
                return None

            # lazy: the ids are already known, so fetching the project, the merge request and
            # the note first would spend three GETs on objects the emoji endpoint does not need
            mr = self.gl.projects.get(self.id_project, lazy=True).mergerequests.get(self.id_mr, lazy=True)
            comment = mr.notes.get(issue_comment_id, lazy=True)

            if not comment:
                get_logger().warning(f"Comment with ID {issue_comment_id} not found in merge request {self.id_mr}.")
                return None

            award_emoji = comment.awardemojis.create({
                'name': reaction
            })
            return award_emoji.id
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to add the {reaction} reaction, error: {e}")
            return None

    def remove_reaction(self, issue_comment_id: int, reaction_id: int) -> bool:
        try:
            if not self.id_mr:
                get_logger().warning("Cannot remove reaction: merge request ID is not set.")
                return False

            # lazy: the ids are already known, so fetching the project, the merge request and
            # the note first would spend three GETs on objects the emoji endpoint does not need
            mr = self.gl.projects.get(self.id_project, lazy=True).mergerequests.get(self.id_mr, lazy=True)
            comment = mr.notes.get(issue_comment_id, lazy=True)

            if not comment:
                get_logger().warning(f"Comment with ID {issue_comment_id} not found in merge request {self.id_mr}.")
                return False

            # Delete by id: that is the value `add_reaction` hands back and what
            # `_remove_start_reaction` passes on, so matching on the emoji's name could never find
            # it. Use a lazy emoji handle to delete directly without listing first.
            comment.awardemojis.get(reaction_id, lazy=True).delete()
            return True
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to remove reaction, error: {e}")
            return False

    def publish_labels(self, pr_types):
        try:
            # Send an incremental diff instead of assigning ``self.mr.labels``, which
            # would PUT the whole array and wipe any label added to the MR after this
            # snapshot was taken. python-gitlab forwards ``add_labels`` /
            # ``remove_labels`` to the identically named parameters of
            # ``PUT /projects/:id/merge_requests/:merge_request_iid``, so labels the
            # snapshot never saw are left untouched by the server.
            desired = set(pr_types)
            current = set(self._read_mr_labels())
            to_add = sorted(desired - current)
            to_remove = sorted(current - desired)
            if not to_add and not to_remove:
                return
            try:
                if to_add:
                    self.mr.add_labels = ",".join(to_add)
                if to_remove:
                    self.mr.remove_labels = ",".join(to_remove)
                self.mr.save()
            finally:
                # save() clears pending attributes on success, but not when it raises.
                # Drop them so an unrelated later save() (publish_description runs
                # moments later) cannot resend the diff.
                self._clear_pending_mr_attrs("add_labels", "remove_labels")
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to publish labels, error: {e}")

    def _read_mr_labels(self):
        # Reading ``mr.labels`` is not free of side effects: python-gitlab cannot detect
        # in-place list edits, so __getattr__ copies every list attribute into the
        # pending-attribute set to make sure it gets saved. Left there, the next save()
        # on this MR would PUT the whole labels array — exactly the overwrite the
        # add/remove diff exists to avoid. Drop it again so a read stays a read.
        labels = self.mr.labels or []
        self._clear_pending_mr_attrs("labels")
        return list(labels)

    def _clear_pending_mr_attrs(self, *names):
        # python-gitlab keeps attributes assigned on a merge request in ``_updated_attrs``
        # rather than ``__dict__``, so ``delattr`` cannot reach them. That is private API
        # and ``self.mr`` is not guaranteed to be a python-gitlab object, so check before
        # touching it: failing to clear a pending write must not break the caller.
        pending = getattr(self.mr, "_updated_attrs", None)
        if not isinstance(pending, dict):
            return
        for name in names:
            pending.pop(name, None)

    def publish_inline_comments(self, comments: list[dict]):
        pass

    def get_pr_labels(self, update=False):
        # ``update`` used to be ignored, so callers that re-read labels to preserve
        # user additions (PRReviewer.set_review_labels, PRDescription.run) kept seeing
        # the snapshot cached when the provider was built, and dropped any label added
        # after the webhook fired.
        if update:
            try:
                self.mr = self._get_merge_request()
            except (GitlabError, RequestException) as e:
                # Best-effort, like the other providers: fall back to the cached
                # snapshot. publish_labels diffs against that same snapshot, so a
                # stale read narrows what gets updated rather than clobbering labels.
                get_logger().warning(f"Failed to refresh merge request {self.id_mr}, using cached labels, error: {e}")
        return self._read_mr_labels()
