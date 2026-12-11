import copy
import difflib
import re
import time

from github import GithubException
from requests.exceptions import RequestException

from pr_agent.algo.git_patch_processing import extract_hunk_headers
from pr_agent.algo.inline_comment_dedup import (
    body_fingerprint,
    body_with_markers,
    code_fingerprint,
    get_inline_comment_store,
    has_marker,
)
from pr_agent.algo.utils import (
    find_line_number_of_relevant_line_in_file,
    replace_suggestion_blocks,
    set_file_languages,
)
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from ._cache import (
    _PR_COMMENTS_CACHE_TTL_SECONDS,
    _issue_comments_cache,
    _next_page_url,
    _pr_review_comments_cache,
    _shared_cache_get,
    _shared_cache_invalidate,
    _shared_cache_put,
)


class CommentsPublishMixin:
    def publish_description(self, pr_title: str, pr_body: str):
        if pr_title is None:
            self.pr.edit(body=pr_body)
        else:
            self.pr.edit(title=pr_title, body=pr_body)

    def publish_persistent_comment(self, pr_comment: str,
                                   initial_header: str,
                                   update_header: bool = True,
                                   name='review',
                                   final_update_message=True,
                                   as_thread: bool = False,
                                   identity_marker: str | None = None,
                                   legacy_initial_header: str | None = None,
                                   require_agent_authorship: bool = False):
        if get_settings().github.publish_as_check_run:
            if self._publish_check_run(pr_comment, name):
                return
        return self.publish_persistent_comment_full(
            pr_comment,
            initial_header,
            update_header,
            name,
            final_update_message,
            as_thread=as_thread,
            identity_marker=identity_marker,
            legacy_initial_header=legacy_initial_header,
            require_agent_authorship=require_agent_authorship,
        )

    @staticmethod
    def _check_run_name(name: str) -> str:
        return f"PR Agent - {name.capitalize()}"

    def _publish_check_run(self, text: str, name: str) -> bool:
        check_run_name = self._check_run_name(name)
        summary = text.split("\n\n")[0] if "\n\n" in text else text[:200]
        summary = summary.strip(" #")
        # GitHub Checks API limits: text 65535 chars, summary 65535 chars
        max_text = 65535
        if len(text) > max_text:
            text = text[:max_text]
        body = {
            "status": "completed",
            "conclusion": "neutral",
            "output": {
                "title": check_run_name,
                "summary": summary[:300],
                "text": text,
            },
        }
        if self._upsert_check_run(name, body):
            self._check_runs_in_progress.discard(name)
            self._check_run_base_summaries.pop(name, None)
            self._check_runs_progress_blocked.discard(name)
            return True
        return False

    def start_check_run(self, name: str, summary: str) -> bool:
        """Open the tool's check run as in_progress before it has any output to publish.

        Automatic commands publish no progress comment, so this is the first sign that the
        pull request was picked up. `_publish_check_run` completes the same run in place.
        """
        body = {
            "status": "in_progress",
            "output": {"title": self._check_run_name(name), "summary": summary[:300]},
        }
        if self._upsert_check_run(name, body):
            self._check_runs_in_progress.add(name)
            self._check_run_base_summaries[name] = summary
            # A reopened run starts fresh: a progress write that failed for the previous
            # run of this name must not block the new one.
            self._check_runs_progress_blocked.discard(name)
            return True
        return False

    def update_check_run_progress(self, line: str) -> bool:
        """Append a progress line to every in-progress check run's output summary.

        The run keeps its ``in_progress`` status; GitHub allows repeated output PATCHes.
        Returns True when at least one run was updated. With no run in progress (manual
        commands, or check runs disabled) this is a no-op returning False.
        """
        updated = False
        for name in list(self._check_runs_in_progress - self._check_runs_progress_blocked):
            base = self._check_run_base_summaries.get(name, "")
            summary = f"{base} {line}".strip() if line else base
            body = {"output": {"title": self._check_run_name(name), "summary": summary[:300]}}
            run_id = self._check_run_ids[name]
            try:
                # PATCH only: the create fallback in _upsert_check_run would open a second run
                # and leave this one in_progress forever.
                self.pr._requester.requestJsonAndCheck(
                    "PATCH", f"{self.base_url}/repos/{self.repo}/check-runs/{run_id}", input=body)
                updated = True
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Failed to update check run {run_id} progress, error: {e}")
                # Stop retrying a run whose progress write keeps failing, but keep it in
                # _check_runs_in_progress: finish_check_run completes runs by that
                # membership, so a failed progress write must not strand the run.
                self._check_runs_progress_blocked.add(name)
        return updated

    def finish_check_run(self, name: str, conclusion: str, summary: str) -> bool:
        """Complete a check run opened by `start_check_run` that no tool completed.

        A no-op when the tool already published its output to the run, so its conclusion
        and text are kept. Otherwise the run would stay in_progress on the commit forever.
        """
        if name not in self._check_runs_in_progress:
            return False
        body = {
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": self._check_run_name(name), "summary": summary[:300]},
        }
        if self._upsert_check_run(name, body):
            self._check_runs_in_progress.discard(name)
            self._check_run_base_summaries.pop(name, None)
            self._check_runs_progress_blocked.discard(name)
            return True
        return False

    def publish_commit_status(self, state: str, context: str, description: str) -> bool:
        """Create a commit status on the PR head SHA via the Statuses API (P1-4).

        Unlike check runs, each call appends a new status under ``context``;
        GitHub shows the latest one. Returns True when the status was
        accepted; failures are logged and return False so a status write can
        never break the review that triggered it.
        """
        if not self.repo:
            get_logger().warning("Cannot publish commit status without a repository")
            return False
        head_sha = self.get_pr_head_sha()
        if not head_sha:
            last_commit = getattr(self, "last_commit_id", None)
            head_sha = getattr(last_commit, "sha", "") or ""
        if not head_sha:
            get_logger().warning("Cannot publish commit status without a head SHA")
            return False
        body = {
            "state": state,
            "context": context,
            # The Statuses API rejects descriptions longer than 140 characters.
            "description": (description or "")[:140],
        }
        try:
            target_url = self.get_pr_url()
            if isinstance(target_url, str) and target_url:
                body["target_url"] = target_url
        except Exception:
            pass
        try:
            self.pr._requester.requestJsonAndCheck(
                "POST",
                f"{self.base_url}/repos/{self.repo}/statuses/{head_sha}",
                input=body,
            )
            return True
        except (GithubException, RequestException) as e:
            get_logger().warning(
                f"Failed to publish commit status '{context}' on {head_sha}, error: {e}")
            return False

    def _upsert_check_run(self, name: str, body: dict) -> bool:
        """Update the `PR Agent - {Name}` check run on the head commit, creating it if absent."""
        if not getattr(self, 'last_commit_id', None):
            get_logger().error("Cannot publish check run without a commit SHA")
            return False
        check_run_name = self._check_run_name(name)
        create_body = {"name": check_run_name, "head_sha": self.last_commit_id.sha, **body}
        update_body = body
        existing_id = self._check_run_ids.get(name)
        if not existing_id:
            existing_id = self._find_existing_check_run(check_run_name, self.last_commit_id.sha)
        if existing_id:
            try:
                self.pr._requester.requestJsonAndCheck(
                    "PATCH",
                    f"{self.base_url}/repos/{self.repo}/check-runs/{existing_id}",
                    input=update_body,
                )
                self._check_run_ids[name] = existing_id
                return True
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Failed to update check run {existing_id}, creating new one, error: {e}")
        try:
            headers, data = self.pr._requester.requestJsonAndCheck(
                "POST",
                f"{self.base_url}/repos/{self.repo}/check-runs",
                input=create_body,
            )
            self._check_run_ids[name] = data["id"]
            return True
        except (GithubException, RequestException, KeyError, TypeError) as e:
            # TypeError: PyGithub decodes an empty response body to None, so subscripting the
            # created check run is a body problem rather than a failed request.
            get_logger().warning(f"Failed to create check run, error: {e}")
            return False

    def _find_existing_check_run(self, check_run_name: str, head_sha: str) -> int | None:
        pr = getattr(self, 'pr', None)
        if not pr:
            return None
        url = f"{self.base_url}/repos/{self.repo}/commits/{head_sha}/check-runs"
        parameters = {"check_name": check_run_name}
        while url:
            try:
                headers, data = pr._requester.requestJsonAndCheck("GET", url, parameters=parameters)
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Failed to look up existing check runs, error: {e}")
                return None
            try:
                for run in data.get("check_runs", []):
                    if run.get("name") == check_run_name:
                        return run["id"]
            except (KeyError, TypeError, AttributeError) as e:
                get_logger().warning(f"Failed to read the check runs payload, error: {e}")
                return None
            url = _next_page_url(headers)
            parameters = None  # Use the filter embedded in the next-page URL.
        return None

    def publish_comment(self, pr_comment: str, is_temporary: bool = False):
        if not self.pr and not self.issue_main:
            get_logger().error("Cannot publish a comment if missing PR/Issue context")
            return None

        if is_temporary and not get_settings().config.publish_output_progress:
            get_logger().debug(f"Skipping publish_comment for temporary comment: {pr_comment}")
            return None
        pr_comment = self.limit_output_characters(pr_comment, self.max_comment_chars)

        # In case this is an issue, can publish the comment on the issue.
        if self.issue_main:
            response = self.issue_main.create_comment(pr_comment)
            self._invalidate_comment_caches()
            return response

        response = self.pr.create_issue_comment(pr_comment)
        self._invalidate_comment_caches()
        if hasattr(response, "user") and hasattr(response.user, "login"):
            self.github_user_id = response.user.login
        response.is_temporary = is_temporary
        if not hasattr(self.pr, 'comments_list'):
            self.pr.comments_list = []
        self.pr.comments_list.append(response)
        return response

    def publish_inline_comment(self, body: str, relevant_file: str, relevant_line_in_file: str,
                               original_suggestion=None):
        body = self.limit_output_characters(body, self.max_comment_chars)
        comment = self.create_inline_comment(body, relevant_file, relevant_line_in_file)
        if comment.get("subject_type") == "file":
            # File-level comments use the single review-comment endpoint. The
            # create_review endpoint does not accept subject_type in its payload.
            self.pr.create_review_comment(
                comment["body"], self.last_commit_id, comment["path"], subject_type="file"
            )
            self._invalidate_comment_caches()
            return
        self.publish_inline_comments([comment])


    def create_inline_comment(self, body: str, relevant_file: str, relevant_line_in_file: str,
                              absolute_position: int = None):
        body = self.limit_output_characters(body, self.max_comment_chars)
        path = relevant_file.strip().strip('`').strip()
        position, absolute_position = find_line_number_of_relevant_line_in_file(self.diff_files,
                                                                                path,
                                                                                relevant_line_in_file,
                                                                                absolute_position)
        if position == -1:
            get_logger().info(f"Could not find position for {relevant_file} {relevant_line_in_file}")
            # Preserve the finding as a file-level review comment when no line can be anchored.
            return dict(body=body, path=path, subject_type="file")
        return dict(body=body, path=path, position=position)

    def publish_inline_comments(self, comments: list[dict], disable_fallback: bool = False):
        store = None
        pending_fingerprints = []
        dedup_code_fp_key = "_dedup_code_fp"
        if get_settings().get("config.persistent_inline_comments", False):
            store = get_inline_comment_store(self)
            local_seen = set()
            deduped = []
            skipped = 0
            for comment in comments:
                if not comment:
                    deduped.append(comment)
                    continue
                path = comment.get("path", "")
                body = comment.get("body", "")
                # GitHub committable comments are anchored by diff position, which
                # shifts as the PR gains commits; anchor the fingerprint on the file
                # path and comment content instead so it stays stable across runs.
                body_fp = body_fingerprint(path, None, body)
                pre_transform_code_fp = comment.get(dedup_code_fp_key)
                code_fp = pre_transform_code_fp or code_fingerprint(path, None, body)
                # A fallback re-publish (disable_fallback=True) is for a comment
                # that has not been posted yet, so do not filter it; only the
                # top-level call drops duplicates. The fallback still gets marked
                # and recorded below so it dedups on later runs.
                if not disable_fallback and (
                        store.seen(body_fp) or store.seen(code_fp)
                        or body_fp in local_seen or (code_fp and code_fp in local_seen)):
                    skipped += 1
                    continue
                marked = dict(comment)
                marked.pop(dedup_code_fp_key, None)
                if has_marker(body):
                    pass  # already carries a marker from the first pass
                else:
                    marked["body"] = body_with_markers(
                        body, body_fp, code_fp, getattr(self, "max_comment_chars", None))
                deduped.append(marked)
                local_seen.add(body_fp)
                if code_fp:
                    local_seen.add(code_fp)
                pending_fingerprints.append((body_fp, code_fp))
            if skipped and not any(deduped):
                get_logger().info(
                    f"Persistent inline comments: all {skipped} suggestion(s) "
                    f"already posted; nothing to publish")
                return True
            comments = deduped
        else:
            comments = [
                {key: value for key, value in comment.items() if key != dedup_code_fp_key}
                if comment else comment
                for comment in comments
            ]
        try:
            # publish all comments in a single message with overall review body (Cubic style)
            review_body = getattr(self, "_pending_review_body", "") or ""
            if review_body:
                self.pr.create_review(commit=self.last_commit_id, event="COMMENT", body=review_body, comments=comments)
                self._review_body_published = True
            else:
                self.pr.create_review(commit=self.last_commit_id, event="COMMENT", comments=comments)
            self._invalidate_comment_caches()
            self._remember_published_inline_comment_bodies(comments)
            # The whole batch posted; record its fingerprints so the rest of this
            # run dedups against them. Cross-run dedup relies on the markers in the
            # posted bodies, so comments the fallback below drops stay unrecorded
            # and can be retried on a later run.
            if store is not None:
                for body_fp, code_fp in pending_fingerprints:
                    store.add(body_fp)
                    store.add(code_fp)
            return True
        except (GithubException, RequestException) as e:
            get_logger().info("Initially failed to publish inline comments as committable")

            if (getattr(e, "status", None) == 422 and not disable_fallback):
                pass  # continue to try _publish_inline_comments_fallback_with_verification
            else:
                raise e # will end up with publishing the comments one by one

            try:
                published_count = self._publish_inline_comments_fallback_with_verification(comments)
                return bool(published_count)
            except Exception as e:
                get_logger().error(f"Failed to publish inline code comments fallback, error: {e}")
                raise

    def _publish_inline_comments_fallback_with_verification(self, comments: list[dict]):
        """
        Check each inline comment separately against the GitHub API and discard of invalid comments,
        then publish all the remaining valid comments in a single review.
        For invalid comments, also try removing the suggestion part and posting the comment just on the first line.
        """
        published_count = 0
        verified_comments, invalid_comments = self._verify_code_comments(comments)

        # publish as a group the verified comments
        if verified_comments:
            review_body = getattr(self, "_pending_review_body", "") or ""
            if review_body and not getattr(self, "_review_body_published", False):
                self.pr.create_review(commit=self.last_commit_id, event="COMMENT", body=review_body, comments=verified_comments)
                self._review_body_published = True
            else:
                self.pr.create_review(commit=self.last_commit_id, event="COMMENT", comments=verified_comments)
            self._invalidate_comment_caches()
            self._remember_published_inline_comment_bodies(verified_comments)
            published_count += len(verified_comments)

        # try to publish one by one the invalid comments as a one-line code comment
        if invalid_comments and get_settings().github.try_fix_invalid_inline_comments:
            invalid_comments_list = [comment for comment, _ in invalid_comments]
            fixed_comments_as_one_liner = self._try_fix_invalid_inline_comments(invalid_comments_list)
            for comment in fixed_comments_as_one_liner:
                try:
                    if self.publish_inline_comments([comment], disable_fallback=True):
                        published_count += 1
                        get_logger().info(f"Published invalid comment as a single line comment: {comment}")
                except (GithubException, RequestException) as e:
                    get_logger().error(
                        f"Failed to publish invalid comment as a single line comment: {comment}, error: {e}"
                    )

            dropped_count = len(invalid_comments) - len(fixed_comments_as_one_liner)
            if dropped_count > 0:
                dropped_paths = [c.get("path") for c, _ in invalid_comments]
                for fixed_c in fixed_comments_as_one_liner:
                    fixed_path = fixed_c.get("path")
                    if fixed_path in dropped_paths:
                        dropped_paths.remove(fixed_path)
                get_logger().warning(
                    f"Dropped {dropped_count} invalid comments that could not be fixed. Paths: {dropped_paths}"
                )
        elif invalid_comments:
            dropped_paths = [c.get("path") for c, _ in invalid_comments]
            get_logger().warning(
                f"Dropped {len(invalid_comments)} invalid comments "
                f"(try_fix_invalid_inline_comments is off). Paths: {dropped_paths}"
            )
        return published_count

    def _verify_code_comment(self, comment: dict):
        is_verified = False
        e = None
        try:
            # event ="" # By leaving this blank, you set the review action state to PENDING
            input = dict(commit_id=self.last_commit_id.sha, comments=[comment])
            headers, data = self.pr._requester.requestJsonAndCheck(
                "POST", f"{self.pr.url}/reviews", input=input)
            pending_review_id = data["id"]
            is_verified = True
        except (GithubException, RequestException, KeyError, TypeError) as err:
            # TypeError: an empty review body decodes to None, so the id read fails on the body.
            is_verified = False
            pending_review_id = None
            e = err
        if pending_review_id is not None:
            try:
                self.pr._requester.requestJsonAndCheck("DELETE", f"{self.pr.url}/reviews/{pending_review_id}")
            except (GithubException, RequestException):
                # Attempt best-effort cleanup of the pending review; GitHub drops it on its own if this fails.
                pass
        return is_verified, e

    def _verify_code_comments(self, comments: list[dict]) -> tuple[list[dict], list[tuple[dict, Exception]]]:
        """Very each comment against the GitHub API and return 2 lists: 1 of verified and 1 of invalid comments"""
        verified_comments = []
        invalid_comments = []
        for comment in comments:
            time.sleep(1)  # for avoiding secondary rate limit
            is_verified, e = self._verify_code_comment(comment)
            if is_verified:
                verified_comments.append(comment)
            else:
                invalid_comments.append((comment, e))
        return verified_comments, invalid_comments

    def _try_fix_invalid_inline_comments(self, invalid_comments: list[dict]) -> list[dict]:
        """
        Try fixing invalid comments by removing the suggestion part and setting the comment just on the first line.
        Return only comments that have been modified in some way.
        This is a best-effort attempt to fix invalid comments, and should be verified accordingly.
        """
        import copy
        fixed_comments = []
        for comment in invalid_comments:
            try:
                fixed_comment = copy.deepcopy(comment)  # avoid modifying the original comment dict for later logging
                opener = re.search(r"(?<!`)(`{3,})suggestion", comment["body"])
                if opener:
                    # Keep what follows the block, where the dedup markers live. The
                    # block may be fenced with more than three backticks.
                    fence = opener.group(1)
                    before, rest = comment["body"][:opener.start()], comment["body"][opener.end():]
                    fixed_comment["body"] = before + rest.rsplit(fence, 1)[-1]
                if "start_line" in comment:
                    fixed_comment["line"] = comment["start_line"]
                    del fixed_comment["start_line"]
                if "start_side" in comment:
                    fixed_comment["side"] = comment["start_side"]
                    del fixed_comment["start_side"]
                if fixed_comment != comment:
                    fixed_comments.append(fixed_comment)
            except (KeyError, TypeError) as e:
                get_logger().error(f"Failed to fix inline comment, error: {e}")
        return fixed_comments

    def _prepare_code_suggestions(self, code_suggestions: list) -> list:
        code_suggestions_with_fingerprints = copy.deepcopy(code_suggestions)
        for suggestion in code_suggestions_with_fingerprints:
            suggestion["_dedup_code_fp"] = code_fingerprint(
                suggestion.get("relevant_file", ""), None, suggestion.get("body", ""))
        return self.validate_comments_inside_hunks(code_suggestions_with_fingerprints)

    def _build_code_suggestion_payload(self, suggestion: dict) -> dict:
        body = suggestion["body"]
        if len(body) > self.max_comment_chars:
            body = self.limit_output_characters(replace_suggestion_blocks(body, ""), self.max_comment_chars)
        relevant_file = suggestion["relevant_file"]
        relevant_lines_start = suggestion["relevant_lines_start"]
        relevant_lines_end = suggestion["relevant_lines_end"]
        if relevant_lines_end > relevant_lines_start:
            return {
                "body": body,
                "path": relevant_file,
                "line": relevant_lines_end,
                "start_line": relevant_lines_start,
                "start_side": "RIGHT",
                "_dedup_code_fp": suggestion.get("_dedup_code_fp"),
            }
        return {
            "body": body,
            "path": relevant_file,
            "line": relevant_lines_start,
            "side": "RIGHT",
            "_dedup_code_fp": suggestion.get("_dedup_code_fp"),
        }

    def edit_comment(self, comment, body: str):
        try:
            body = self.limit_output_characters(body, self.max_comment_chars)
            comment.edit(body=body)
            self._invalidate_comment_caches()
        except GithubException as e:
            if hasattr(e, "status") and e.status == 403:
                # Log as warning for permission-related issues (usually due to polling)
                get_logger().warning(
                    "Failed to edit github comment due to permission restrictions",
                    artifact={"error": e})
            else:
                get_logger().exception("Failed to edit github comment", artifact={"error": e})
            return False
        except RequestException as e:
            get_logger().exception("Failed to edit github comment", artifact={"error": e})
            return False

    def reply_to_comment_from_comment_id(self, comment_id: int, body: str):
        try:
            # self.pr.get_issue_comment(comment_id).edit(body)
            body = self.limit_output_characters(body, self.max_comment_chars)
            headers, data_patch = self.pr._requester.requestJsonAndCheck(
                "POST", f"{self.base_url}/repos/{self.repo}/pulls/{self.pr_num}/comments/{comment_id}/replies",
                input={"body": body}
            )
            self._invalidate_comment_caches()
        except (GithubException, RequestException) as e:
            get_logger().exception(f"Failed to reply comment, error: {e}")
            raise

    def remove_initial_comment(self):
        try:
            for comment in getattr(self.pr, 'comments_list', []):
                if comment.is_temporary:
                    self.remove_comment(comment)
        except (AttributeError, TypeError) as e:
            get_logger().exception(f"Failed to remove initial comment, error: {e}")

    def remove_comment(self, comment):
        try:
            comment.delete()
            self._invalidate_comment_caches()
        except (GithubException, RequestException) as e:
            get_logger().exception(f"Failed to remove comment, error: {e}")

    def _pr_comment_cache_key(self):
        """Process-cache key for this PR's comment lists, or None to bypass."""
        repo = getattr(self, "repo", None)
        pr_num = getattr(self, "pr_num", None)
        if not repo or pr_num is None:
            return None
        return (repo, getattr(self, "base_url", ""), pr_num)

    def _invalidate_comment_caches(self) -> None:
        key = self._pr_comment_cache_key()
        if key is None:
            return
        _shared_cache_invalidate(_issue_comments_cache, key)
        _shared_cache_invalidate(_pr_review_comments_cache, key)

    def get_issue_comments(self):
        key = self._pr_comment_cache_key()
        if key is None:
            return self.pr.get_issue_comments()
        cached = _shared_cache_get(_issue_comments_cache, key)
        if cached is not None:
            return list(cached)
        comments = list(self.pr.get_issue_comments())
        _shared_cache_put(_issue_comments_cache, key, comments,
                          _PR_COMMENTS_CACHE_TTL_SECONDS)
        return comments

    def _get_pr_review_comments(self) -> list:
        """Materialized PR review (inline) comments, deduped across provider instances."""
        key = self._pr_comment_cache_key()
        if key is not None:
            cached = _shared_cache_get(_pr_review_comments_cache, key)
            if cached is not None:
                return list(cached)
        comments = list(self.pr.get_comments())
        if key is not None:
            _shared_cache_put(_pr_review_comments_cache, key, comments,
                              _PR_COMMENTS_CACHE_TTL_SECONDS)
        return comments

    def get_persistent_comment_bodies(self) -> list[str]:
        """Return existing inline review bodies for cross-run deduplication."""
        bodies = self.get_recent_inline_comment_bodies()
        seen = set(bodies)
        if self.pr is None:
            return bodies
        for comment in self._get_pr_review_comments():
            body = getattr(comment, "body", None)
            if isinstance(body, str) and body and body not in seen:
                bodies.append(body)
                seen.add(body)
        return bodies

    def get_recent_inline_comment_bodies(self) -> list[str]:
        """Return inline review bodies published by this provider run."""
        return list(getattr(self, "_published_inline_comment_bodies", []))

    def _remember_published_inline_comment_bodies(self, comments: list[dict]) -> None:
        """Remember bodies after GitHub accepts an inline review batch."""
        recent = getattr(self, "_published_inline_comment_bodies", None)
        if recent is None:
            recent = []
            self._published_inline_comment_bodies = recent
        for comment in comments:
            body = comment.get("body") if isinstance(comment, dict) else None
            if isinstance(body, str) and body and body not in recent:
                recent.append(body)

    def publish_labels(self, pr_types):
        try:
            headers, data = self.pr._requester.requestJsonAndCheck(
                "PUT", f"{self.pr.issue_url}/labels", input=pr_types
            )
        except (GithubException, RequestException) as e:
            get_logger().warning(f"Failed to publish labels, error: {e}")

    def auto_approve(self) -> bool:
        try:
            res = self.pr.create_review(event="APPROVE")
            if res.state == "APPROVED":
                return True
            return False
        except (GithubException, RequestException, AttributeError) as e:
            get_logger().exception(f"Failed to auto-approve, error: {e}")
            return False

    def approve_pull_request(self, body: str = "") -> bool:
        """Approve via POST /repos/{owner}/{repo}/pulls/{n}/reviews (event=APPROVE).

        ``body`` becomes the approval review's comment, which is how the
        auto-approve policy explains itself on the PR. Returns False on any
        API failure - including GitHub rejecting an approval on a PR the App
        itself authored.
        """
        try:
            kwargs = {"event": "APPROVE"}
            if body:
                kwargs["body"] = body
            res = self.pr.create_review(**kwargs)
            return getattr(res, "state", None) == "APPROVED"
        except (GithubException, RequestException, AttributeError) as e:
            get_logger().exception(f"Failed to approve pull request, error: {e}")
            return False

    def validate_comments_inside_hunks(self, code_suggestions):
        """
        validate that all committable comments are inside PR hunks - this is a must for committable comments in GitHub
        """
        code_suggestions_copy = copy.deepcopy(code_suggestions)
        diff_files = self.get_diff_files()
        RE_HUNK_HEADER = re.compile(
            r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[ ]?(.*)")

        diff_files = set_file_languages(diff_files)

        for suggestion in code_suggestions_copy:
            try:
                relevant_file_path = suggestion['relevant_file']
                for file in diff_files:
                    if file.filename == relevant_file_path:

                        # generate on-demand the patches range for the relevant file
                        patch_str = file.patch
                        if not hasattr(file, 'patches_range'):
                            file.patches_range = []
                            patch_lines = patch_str.splitlines()
                            for line in patch_lines:
                                if line.startswith('@@'):
                                    match = RE_HUNK_HEADER.match(line)
                                    # identify hunk header
                                    if match:
                                        section_header, size1, size2, start1, start2 = extract_hunk_headers(match)
                                        file.patches_range.append({'start': start2, 'end': start2 + size2 - 1})

                        patches_range = file.patches_range
                        comment_start_line = suggestion.get('relevant_lines_start', None)
                        comment_end_line = suggestion.get('relevant_lines_end', None)
                        original_suggestion = suggestion.get('original_suggestion', None) # needed for diff code
                        if not comment_start_line or not comment_end_line or not original_suggestion:
                            continue

                        # check if the comment is inside a valid hunk
                        is_valid_hunk = False
                        min_distance = float('inf')
                        patch_range_min = None
                        # find the hunk that contains the comment, or the closest one
                        for patch_range in patches_range:
                            d1 = comment_start_line - patch_range['start']
                            d2 = patch_range['end'] - comment_end_line
                            if d1 >= 0 and d2 >= 0:  # found a valid hunk
                                is_valid_hunk = True
                                min_distance = 0
                                patch_range_min = patch_range
                                break
                            elif d1 * d2 <= 0:  # comment is possibly inside the hunk
                                d1_clip = abs(min(0, d1))
                                d2_clip = abs(min(0, d2))
                                d = max(d1_clip, d2_clip)
                                if d < min_distance:
                                    patch_range_min = patch_range
                                    min_distance = min(min_distance, d)
                        if not is_valid_hunk:
                            # 10 lines - a reasonable distance to consider the comment inside the hunk
                            if min_distance < 10:
                                # make the suggestion non-committable, yet multi line
                                new_start = max(suggestion['relevant_lines_start'], patch_range_min['start'])
                                new_end = min(suggestion['relevant_lines_end'], patch_range_min['end'])
                                body = suggestion['body'].strip()

                                # present new diff code in collapsible
                                existing_code = original_suggestion['existing_code'].rstrip() + "\n"
                                improved_code = original_suggestion['improved_code'].rstrip() + "\n"
                                diff = difflib.unified_diff(existing_code.split('\n'),
                                                            improved_code.split('\n'), n=999)
                                patch_orig = "\n".join(diff)
                                patch = "\n".join(patch_orig.splitlines()[5:]).strip('\n')
                                diff_code = (f"\n\n<details><summary>New proposed code:</summary>\n\n"
                                             f"```diff\n{patch.rstrip()}\n```")
                                # replace ```suggestion ... ``` with diff_code:
                                body = replace_suggestion_blocks(body, diff_code)
                                body += "\n\n</details>"
                                suggestion['relevant_lines_start'] = new_start
                                suggestion['relevant_lines_end'] = new_end
                                suggestion['body'] = body
                                get_logger().info(f"Comment was moved to a valid hunk, "
                                                  f"start_line={new_start}, end_line={new_end}, file={file.filename}")
                            else:
                                get_logger().error(f"Comment is not inside a valid hunk, "
                                                   f"start_line={suggestion['relevant_lines_start']}, "
                                                   f"end_line={suggestion['relevant_lines_end']}, "
                                                   f"file={file.filename}")
            except (KeyError, TypeError, IndexError, AttributeError, re.error) as e:
                # re.error subclasses Exception directly, so none of the types above cover a
                # pattern that fails to compile or substitute.
                get_logger().error(f"Failed to process patch for committable comment, error: {e}")
        return code_suggestions_copy

    def list_agent_review_comments(self, limit: int = 30) -> list[dict]:
        """Return the bot's most recent inline review comments, newest first.

        Each entry is a plain dict (``id``, ``body``, ``path``, ``html_url``,
        ``in_reply_to_id``, ``pr_number``) so polling callers never touch
        PyGithub objects. Returns [] on any failure.
        """
        try:
            pr = getattr(self, "pr", None)
            if pr is None:
                return []
            agent_comments = []
            for comment in self._get_pr_review_comments():
                comment_id = getattr(comment, "id", None)
                if not isinstance(comment_id, int):
                    continue
                try:
                    if not self.is_comment_authored_by_pr_agent(comment):
                        continue
                except RuntimeError:
                    continue
                created = getattr(comment, "created_at", None)
                try:
                    created_ts = created.timestamp() if created else 0.0
                except (AttributeError, TypeError, ValueError):
                    created_ts = 0.0
                agent_comments.append((created_ts, {
                    "id": comment_id,
                    "body": getattr(comment, "body", "") or "",
                    "path": getattr(comment, "path", "") or "",
                    "html_url": getattr(comment, "html_url", "") or "",
                    "in_reply_to_id": getattr(comment, "in_reply_to_id", None),
                    "pr_number": getattr(self, "pr_num", None),
                }))
            agent_comments.sort(key=lambda item: item[0], reverse=True)
            return [entry for _, entry in agent_comments[: max(0, int(limit))]]
        except (GithubException, RequestException, AttributeError, TypeError) as e:
            get_logger().warning(f"Failed to list agent review comments: {e}")
            return []
