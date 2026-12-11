from gitlab import GitlabError
from requests.exceptions import RequestException

from pr_agent.algo.comment_identity import (
    PRCodeSuggestionsHeader,
    PRCodeSuggestionsIdentity,
    comment_matches_any_identity,
    get_pr_review_comment_identifiers,
)
from pr_agent.log import get_logger

from ..git_provider import IncrementalPR

from ._shared import IncompleteGitLabDiffError, _GitLabIncrementalCommit, _GitLabIncrementalNote


class IncrementalMixin:
    # Match the most recent prior note for each incremental kind against any accepted identity,
    # then use its timestamp as the timeline anchor.
    _SUGGESTIONS_STABLE_ANCHORS = (
        PRCodeSuggestionsIdentity.SUMMARY.value,
        PRCodeSuggestionsIdentity.NO_SUGGESTIONS.value,
        "**Suggestion:**",  # committable-suggestions inline mode
    )
    _SUGGESTIONS_LEGACY_ANCHORS = (PRCodeSuggestionsHeader.SUMMARY.value,)
    _INCREMENTAL_ANCHOR_PREFIXES = {
        "review": get_pr_review_comment_identifiers(full=True, incremental=True),
        "suggestions": _SUGGESTIONS_STABLE_ANCHORS + _SUGGESTIONS_LEGACY_ANCHORS,
    }

    def get_incremental_commits(self, incremental: IncrementalPR | None = None, kind: str = "review"):
        """Populate state needed for an incremental run.

        Mirrors `GithubProvider.get_incremental_commits` for `/review -i`, and also supports
        `/improve -i` via `kind="suggestions"` — in that case we anchor on the most recent prior
        `## PR Code Suggestions` or inline `**Suggestion:**` note instead of a review note, so
        re-runs of `/improve` only act on commits added since the last suggestions pass.
        """
        if incremental is None:
            incremental = IncrementalPR(False)
        self.incremental = incremental
        # Provider instances are cached per PR URL in server mode, so `diff_files` may hold
        # a diff computed under a different incremental scope (or none). Invalidate it so the
        # next get_diff_files() call reflects the scope configured here.
        self.diff_files = None
        self._merge_request_changes_cache = None
        self.mr_commits = None
        if not self.incremental.is_incremental:
            return
        self.unreviewed_files_map = {}
        self._incremental_kind = kind
        self._get_incremental_commits()

    def _get_incremental_commits(self):
        kind = getattr(self, '_incremental_kind', 'review')
        prefixes = self._INCREMENTAL_ANCHOR_PREFIXES.get(kind, ())
        self.previous_review = (
            self._find_anchor_note(prefixes, prefer_latest_activity=kind == "suggestions")
            if prefixes
            else None
        )
        if not self.previous_review:
            get_logger().info(
                f"No previous {kind} comment found, will fall back to a full run"
            )
            self.incremental.is_incremental = False
            return

        if not getattr(self, 'mr_commits', None):
            # gitlab returns commits newest-first; reverse to match PyGithub's oldest-first ordering
            self.mr_commits = list(self.mr.commits(per_page=100))[::-1]

        self.incremental.commits_range = self.get_commit_range()
        if not self.incremental.commits_range:
            # Disambiguate two cases:
            # - last_seen_commit is set: we successfully walked the commit timeline and
            #   found that all commits are at-or-before the previous review, i.e. legitimately
            #   no new commits since the last review. Keep is_incremental=True so the reviewer
            #   surfaces "Incremental Review Skipped — no files changed".
            # - last_seen_commit is unset: we couldn't anchor any commit on the timeline
            #   (the previous review's timestamp didn't parse, or every post-review commit was
            #   dateless). Fall back to a full review rather than silently dropping the run.
            if self.incremental.last_seen_commit is None:
                get_logger().info(
                    "Could not establish a commit timeline against the previous review "
                    "(missing/unparseable timestamps); falling back to a full review"
                )
                self.incremental.is_incremental = False
            return

        last_seen_sha = self.incremental.last_seen_commit_sha
        try:
            compare_refs = dict(self.mr.diff_refs)
            head_sha = compare_refs['head_sha']
        except (KeyError, TypeError, AttributeError):
            head_sha = None
        self._incremental_head_sha = head_sha

        if not last_seen_sha or not head_sha:
            # The previous review predates every commit on the branch (or refs unavailable);
            # nothing to anchor an incremental diff against, fall back to a full review.
            get_logger().info(
                "Incremental review cannot anchor a base commit (no last_seen_sha or head_sha); "
                "falling back to a full review"
            )
            self.incremental.is_incremental = False
            return

        try:
            project = self.gl.projects.get(self.id_project, lazy=True)
            compare_result = project.repository_compare(last_seen_sha, head_sha)
        except (GitlabError, RequestException) as e:
            get_logger().error(
                f"Failed to compare commits {last_seen_sha}..{head_sha} for incremental review: {e}"
            )
            self.incremental.is_incremental = False
            return

        if isinstance(compare_result, dict):
            compare_timeout = compare_result.get('compare_timeout')
            diffs = compare_result.get('diffs', []) or []
        else:
            compare_timeout = getattr(compare_result, 'compare_timeout', None)
            diffs = getattr(compare_result, 'diffs', []) or []

        if compare_timeout is True:
            get_logger().info("GitLab comparison is incomplete or timed out; falling back to a full run")
            self.unreviewed_files_map = {}
            self.git_files = None
            self.diff_files = None
            self._merge_request_changes_cache = None
            self.incremental.is_incremental = False
            return

        # `repository_compare(last_seen_sha, head_sha)` walks every commit on the path between
        # the two SHAs, so if `git merge <target>` was run on the MR branch since the last
        # incremental pass, files that only changed in the target branch (and were brought in
        # via the merge) appear in `diffs` — even though they are not part of the MR's own
        # contribution and would never appear in a full /review.
        #
        # Use the MR diff anchored on the merge-base with target to exclude target-side changes.
        # Intersect file paths to drop "phantom" files brought in via merge.
        mr_change_paths = None
        try:
            mr_changes = self._get_merge_request_changes()
            if any(mr_changes["diff_refs"].get(key) != compare_refs.get(key)
                   for key in ("base_sha", "start_sha", "head_sha")):
                get_logger().info("MR diff refs changed since incremental setup; falling back to a full run")
                self.unreviewed_files_map = {}
                self.git_files = None
                self.diff_files = None
                self._merge_request_changes_cache = None
                self.incremental.is_incremental = False
                return
            mr_change_paths = {
                c.get('new_path')
                for c in mr_changes.get('changes', [])
                if c.get('new_path')
            }
        except IncompleteGitLabDiffError:
            raise
        except (GitlabError, RequestException, KeyError, TypeError) as e:
            get_logger().warning(
                f"Could not fetch MR diffs to filter incremental scope; "
                f"merge-from-target changes may leak into the review: {e}"
            )

        for diff in diffs:
            # `repository_compare` normally yields dict entries, but defend against object-shaped
            # responses too — otherwise a stricter library or stubbed client silently empties the
            # incremental set and we degrade to "no new files". Downstream consumers
            # (`filter_ignored`, `get_diff_files`) subscript entries as dicts, so normalize
            # object-shaped entries to the standard compare-diff dict here.
            if not isinstance(diff, dict):
                diff = {key: getattr(diff, key, None)
                        for key in ('new_path', 'old_path', 'diff',
                                    'new_file', 'deleted_file', 'renamed_file')}
            new_path = diff.get('new_path')
            if not new_path:
                continue
            if mr_change_paths is not None and new_path not in mr_change_paths:
                get_logger().debug(
                    f"Excluding {new_path} from incremental scope: not part of the MR diff "
                    f"(likely brought in via a merge from the target branch)"
                )
                continue
            self.unreviewed_files_map[new_path] = diff

    def get_commit_range(self):
        last_review_time = getattr(self.previous_review, 'anchor_time', None)
        if last_review_time is None:
            return []
        first_new_commit_index = None
        for index in range(len(self.mr_commits) - 1, -1, -1):
            adapter = _GitLabIncrementalCommit(self.mr_commits[index])
            commit_time = adapter.commit.author.date
            if commit_time is None:
                # A commit without a parseable timestamp cannot be placed on the timeline;
                # skip it so it never lands in last_seen_commit (PRReviewer compares that
                # date with `>`, which would TypeError against None).
                get_logger().warning(
                    f"Skipping commit {adapter.sha} with unparseable timestamp during incremental review"
                )
                continue
            if commit_time > last_review_time:
                self.incremental.first_new_commit = adapter
                first_new_commit_index = index
            else:
                self.incremental.last_seen_commit = adapter
                break
        return self.mr_commits[first_new_commit_index:] if first_new_commit_index is not None else []

    def get_previous_review(self, *, full: bool, incremental: bool):
        if not (full or incremental):
            raise ValueError("At least one of full or incremental must be True")
        identifiers = get_pr_review_comment_identifiers(full=full, incremental=incremental)
        return self._find_anchor_note(identifiers)

    def _find_anchor_note(self, identities, *, prefer_latest_activity: bool = False):
        """Return the most recent MR note whose body matches any supplied identity.

        Used by incremental flows (`/review -i`, `/improve -i`) to find the timestamp
        we anchor the commit timeline on. Returns a `_GitLabIncrementalNote` adapter
        with `.created_at` parsed to a naive UTC datetime (possibly `None` when the
        GitLab payload had an unexpected shape), or `None` if no match.

        By default, rely on GitLab returning notes in `created_at DESC` order (the API
        default) and take the first match. Suggestions can instead compare `anchor_time`
        across every matching stable or legacy identity so an older persistent note that
        was edited more recently wins. If the newest-created match has an unparseable
        timestamp, retain it so `_get_incremental_commits` safely falls back to a full run
        instead of silently demoting it in favour of an older parseable note.

        Notes authored by other users are skipped when the authenticated (bot) user is
        known: a human comment that merely starts with `**Suggestion:**` must not shift
        the anchor. When authorship can't be established (e.g. job-token auth), we keep
        identity-only matching rather than disabling incremental runs.
        """
        if not identities:
            return None
        # Use hasattr (not truthy) so a legitimately empty notes list still counts as cached;
        # otherwise we'd re-fetch from GitLab on every call for MRs that have no notes.
        if not hasattr(self, '_incremental_notes_cache'):
            try:
                self._incremental_notes_cache = list(self.mr.notes.list(get_all=True))
            except (GitlabError, RequestException) as e:
                get_logger().error(f"Failed to list MR notes for incremental review: {e}")
                return None
        mr_web_url = getattr(self.mr, 'web_url', None)
        own_user_id = self._get_own_user_id()
        selected_note = None
        for note in self._incremental_notes_cache:
            body = getattr(note, 'body', None)
            if not isinstance(body, str):
                continue
            if not comment_matches_any_identity(body, identities):
                continue
            if own_user_id is not None:
                author = getattr(note, 'author', None)
                author_id = author.get('id') if isinstance(author, dict) else None
                if author_id is not None and author_id != own_user_id:
                    get_logger().debug(
                        f"Skipping anchor-shaped note {getattr(note, 'id', None)} from another "
                        f"user (author {author_id}, bot {own_user_id})"
                    )
                    continue
            candidate = _GitLabIncrementalNote(note, mr_web_url=mr_web_url)
            if not prefer_latest_activity:
                return candidate
            if selected_note is None:
                selected_note = candidate
                if selected_note.anchor_time is None:
                    return selected_note
            elif candidate.anchor_time is not None and candidate.anchor_time > selected_note.anchor_time:
                selected_note = candidate
        return selected_note

    def _get_own_user_id(self) -> int | None:
        """ID of the authenticated user (the one posting pr-agent notes), or None when
        it cannot be determined. Cached per provider instance."""
        if not hasattr(self, '_own_user_id'):
            try:
                self.gl.auth()
                self._own_user_id = getattr(self.gl.user, 'id', None)
            except (GitlabError, RequestException) as e:
                get_logger().warning(
                    f"Could not resolve the authenticated GitLab user; "
                    f"author-based filtering is disabled for this run: {e}"
                )
                self._own_user_id = None
        return self._own_user_id
