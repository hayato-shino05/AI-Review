import binascii
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

from github import GithubException, RateLimitExceededException
from github.Commit import Commit
from requests.exceptions import RequestException
from retry.api import retry_call
from starlette_context import context
from starlette_context.errors import ContextDoesNotExistError

from pr_agent.algo.file_filter import filter_ignored
from pr_agent.algo.language_handler import is_valid_file
from pr_agent.algo.review_fingerprint import parse_patch_new_line_ranges
from pr_agent.algo.token_budget import clip_tokens
from pr_agent.algo.types import EDIT_TYPE
from pr_agent.algo.utils import load_large_diff
from pr_agent.config_loader import get_settings
from pr_agent.git_providers.git_provider import (
    MAX_FILES_ALLOWED_FULL,
    ConcurrentFileUpdateError,
    FileContentSnapshot,
    FilePatchInfo,
    IncompletePullRequestFilesError,
)
from pr_agent.log import get_logger
from pr_agent.servers.utils import RateLimitExceeded

from ._cache import (
    _is_github_rate_limit_error,
    _is_permanent_github_error,
    _next_page_url,
)


class FilesMixin:
    @staticmethod
    def _file_collection_marker(pr) -> tuple[str, str, str, int]:
        head = getattr(pr, "head", None)
        base = getattr(pr, "base", None)
        revision = (getattr(head, "sha", None), getattr(base, "sha", None), getattr(base, "ref", None))
        count = getattr(pr, "changed_files", None)
        if (not all(isinstance(value, str) and value for value in revision)
                or isinstance(count, bool) or not isinstance(count, int) or count < 0):
            raise IncompletePullRequestFilesError("GitHub returned invalid pull-request revision metadata")
        return (*revision, count)

    def _get_complete_files(self):
        if context.exists():
            context_files = context.get("git_files", None)
            if context_files is not None:
                return context_files

        git_files = getattr(self, "git_files", None)
        if git_files is not None:
            return git_files

        original_marker = None
        for attempt in range(2):
            try:
                if original_marker is None:
                    original_marker = self._file_collection_marker(self.pr)
                git_files = list(self.pr.get_files())  # 'list' to handle pagination
                fresh_marker = self._file_collection_marker(self._get_pr())
                if fresh_marker != original_marker:
                    raise IncompletePullRequestFilesError(
                        "GitHub pull-request revision changed while collecting files"
                    )
                changed_files = original_marker[3]
                if len(git_files) != changed_files:
                    raise IncompletePullRequestFilesError(
                        f"GitHub returned {len(git_files)} pull-request files but reported {changed_files}"
                    )
                break
            except IncompletePullRequestFilesError as e:
                # A head/base change mid-collection means the PR moved — a retry
                # cannot help. A file-count mismatch is usually GitHub API
                # inconsistency or pagination lag, so it earns one fresh attempt
                # before failing the review.
                if "revision changed" in str(e) or attempt == 1:
                    raise
            except RateLimitExceededException:
                raise
            except GithubException as e:
                if (_is_github_rate_limit_error(e) or _is_permanent_github_error(e)
                        or attempt == 1):
                    raise
            except RequestException:
                if attempt == 1:
                    raise

        self.git_files = git_files
        if context.exists():
            context["git_files"] = git_files
        return git_files

    def get_files(self):
        if self.incremental.is_incremental and self.unreviewed_files_map:
            return list(self.unreviewed_files_map.values())
        return self._get_complete_files()

    def get_pr_file_paths(self):
        """Return the complete PR file set regardless of incremental review state.

        get_files() returns only the unreviewed subset once an incremental review
        is active, so per-directory settings would change between commands based on
        which files the review already covered. Discovery instead walks the full PR
        file set, preserving rename metadata (previous_filename so both sides of a
        move apply). Reuses the same context["git_files"] cache as get_files() and
        never falls back to the incremental-aware listing.
        """
        return self._get_complete_files()

    def get_num_of_files(self):
        if hasattr(self.git_files, "totalCount"):
            return self.git_files.totalCount
        else:
            try:
                return len(self.git_files)
            except TypeError:
                return -1

    def get_diff_files(self) -> list[FilePatchInfo]:
        """
        Retrieves the list of files that have been modified, added, deleted, or renamed in a pull request in GitHub,
        along with their content and patch information.

        Returns:
            diff_files (List[FilePatchInfo]): List of FilePatchInfo objects representing the modified, added, deleted,
            or renamed files in the merge request.
        """
        # the retry settings are read at call time rather than in a decorator, so that importing this module
        # does not require a [github] settings section (issue #2427)
        return retry_call(self._get_diff_files, exceptions=RateLimitExceeded,
                          tries=get_settings().get("GITHUB.RATELIMIT_RETRIES", 5), delay=2, backoff=2, jitter=(1, 3))

    def _get_diff_files(self) -> list[FilePatchInfo]:
        try:
            try:
                diff_files = context.get("diff_files", None)
                if diff_files:
                    self.filtered_diff_file_names = context.get("filtered_diff_file_names", [])
                    return diff_files
            except ContextDoesNotExistError:
                pass

            if self.diff_files is not None:
                return self.diff_files

            files_original = self.get_files()
            files = filter_ignored(files_original)
            if files_original != files:
                try:
                    names_original = [file.filename for file in files_original]
                    names_new = [file.filename for file in files]
                    get_logger().info("Filtered out [ignore] files for pull request:", extra=
                    {"files": names_original,
                     "filtered_files": names_new})
                except AttributeError:
                    pass

            merge_base_commit = None
            merge_base_resolved = False
            repo = self.repo_obj
            pr = self.pr

            is_close_to_rate_limit = False

            counter_valid = 0
            new_fetch_tasks = []
            orig_fetch_tasks = []
            file_decision = {}
            invalid_files_names = []

            for file in files:
                if not is_valid_file(file.filename):
                    invalid_files_names.append(file.filename)
                    continue

                idx = len(file_decision)
                is_renamed = file.status == "renamed" and getattr(file, "previous_filename", None)
                old_filename = file.previous_filename if is_renamed else None

                counter_valid += 1
                avoid_load = False
                if counter_valid >= MAX_FILES_ALLOWED_FULL and file.patch and not self.incremental.is_incremental:
                    avoid_load = True
                    if counter_valid == MAX_FILES_ALLOWED_FULL:
                        get_logger().info("Too many files in PR, will avoid loading full content for rest of files")

                pr_level_status = not (self.incremental.is_incremental and self.unreviewed_files_map)

                decision = {
                    "file": file,
                    "status": file.status,
                    "old_filename": old_filename,
                    "avoid_load": avoid_load,
                    "need_new": False,
                    "need_orig": False,
                    "orig_sha": None,
                }

                if is_close_to_rate_limit:
                    decision["need_new"] = False
                    decision["need_orig"] = False
                elif avoid_load or (pr_level_status and file.status == "removed"):
                    decision["need_new"] = False
                else:
                    decision["need_new"] = True

                if self.incremental.is_incremental and self.unreviewed_files_map:
                    decision["need_orig"] = True
                    decision["orig_sha"] = self.incremental.last_seen_commit_sha
                else:
                    if avoid_load or file.status == "added":
                        decision["need_orig"] = False
                    else:
                        decision["need_orig"] = True
                        if not merge_base_resolved:
                            try:
                                compare = repo.compare(pr.base.sha, pr.head.sha)
                                merge_base_commit = compare.merge_base_commit
                            except (GithubException, RequestException) as e:
                                get_logger().error(f"Failed to get merge base commit: {e}")
                                merge_base_commit = pr.base
                            merge_base_resolved = True
                            if merge_base_commit.sha != pr.base.sha:
                                get_logger().info(
                                    f"Using merge base commit {merge_base_commit.sha} instead of base commit ")
                        decision["orig_sha"] = merge_base_commit.sha if merge_base_commit else pr.base.sha

                file_decision[idx] = decision
                if decision["need_new"]:
                    new_fetch_tasks.append((file, pr.head.sha, None, "new"))
                if decision["need_orig"]:
                    orig_fetch_tasks.append((file, decision["orig_sha"], old_filename, "orig"))

            new_contents = self._fetch_file_contents_parallel(new_fetch_tasks)
            orig_contents = self._fetch_file_contents_parallel(orig_fetch_tasks)

            diff_files = []
            for idx in range(len(file_decision)):
                decision = file_decision[idx]
                file = decision["file"]
                status = decision["status"]
                old_filename = decision["old_filename"]
                avoid_load = decision["avoid_load"]

                new_file_content_str = ""
                if decision["need_new"]:
                    new_file_content_str = new_contents.get((file.filename, pr.head.sha, None), "")
                original_file_content_str = ""
                if decision["need_orig"]:
                    original_file_content_str = orig_contents.get((file.filename, decision["orig_sha"], old_filename), "")

                patch = file.patch

                if self.incremental.is_incremental and self.unreviewed_files_map:
                    patch = load_large_diff(file.filename, new_file_content_str, original_file_content_str)
                    self.unreviewed_files_map[file.filename] = patch
                else:
                    if avoid_load or file.status == "added":
                        original_file_content_str = ""
                    if not patch:
                        patch = load_large_diff(file.filename, new_file_content_str, original_file_content_str)

                if status == 'added':
                    edit_type = EDIT_TYPE.ADDED
                elif status == 'removed':
                    edit_type = EDIT_TYPE.DELETED
                elif status == 'renamed':
                    edit_type = EDIT_TYPE.RENAMED
                elif status == 'modified':
                    edit_type = EDIT_TYPE.MODIFIED
                else:
                    get_logger().error(f"Unknown edit type: {status}")
                    edit_type = EDIT_TYPE.UNKNOWN

                if hasattr(file, 'additions') and hasattr(file, 'deletions'):
                    num_plus_lines = file.additions
                    num_minus_lines = file.deletions
                else:
                    patch_lines = patch.splitlines(keepends=True)
                    num_plus_lines = len([line for line in patch_lines if line.startswith('+')])
                    num_minus_lines = len([line for line in patch_lines if line.startswith('-')])

                file_patch_canonical_structure = FilePatchInfo(original_file_content_str, new_file_content_str, patch,
                                                               file.filename, edit_type=edit_type,
                                                               old_filename=old_filename,
                                                               num_plus_lines=num_plus_lines,
                                                               num_minus_lines=num_minus_lines,)
                diff_files.append(file_patch_canonical_structure)

            if invalid_files_names:
                get_logger().info(f"Filtered out files with invalid extensions: {invalid_files_names}")

            self.filtered_diff_file_names = invalid_files_names
            self.diff_files = diff_files
            try:
                context["diff_files"] = diff_files
                context["filtered_diff_file_names"] = invalid_files_names
            except ContextDoesNotExistError:
                pass

            return diff_files

        except (IncompletePullRequestFilesError, RateLimitExceeded):
            raise
        except (GithubException, RequestException) as e:
            get_logger().error(f"Failing to get diff files: {e}",
                               artifact={"traceback": traceback.format_exc()})
            if isinstance(e, GithubException) and _is_permanent_github_error(e):
                raise
            raise RateLimitExceeded("Retryable GitHub API failure while collecting diff files.") from e
        except Exception as e:
            get_logger().error(f"Failing to get diff files: {e}",
                               artifact={"traceback": traceback.format_exc()})
            raise

    def get_files_changed_since(self, since_sha: str) -> set[str]:
        """Return the file names changed between ``since_sha`` and the PR head.

        Backs delta review: the caller scopes the review diff to this set
        instead of the whole PR diff. Renames contribute both the new and the
        previous filename so either side of the move stays in scope. Any API
        failure propagates — callers must treat it as "no delta" and fall back
        to the full diff.
        """
        head_sha = self.get_pr_head_sha()
        if not since_sha or not head_sha:
            raise ValueError("delta review requires both a base and a head SHA")
        compare = self._get_repo().compare(since_sha, head_sha)
        # GitHub's compare API truncates the files array at 300 entries with
        # no pagination; a full page means the set may be incomplete, so treat
        # it as inconclusive and let the caller fall back to a full review.
        if len(compare.files) >= 300:
            raise RuntimeError(
                f"delta compare returned {len(compare.files)} files; GitHub caps compare at 300, scope inconclusive")
        names = set()
        for changed_file in compare.files:
            filename = getattr(changed_file, "filename", None)
            if filename:
                names.add(filename)
            previous = getattr(changed_file, "previous_filename", None)
            if previous:
                names.add(previous)
        return names

    def get_changed_lines_since(self, since_sha: str) -> dict:
        """Return ``{path: [(start, end), ...]}`` of head-side lines changed
        between ``since_sha`` and the PR head, for addressed-finding detection.

        Each range is an inclusive ``(start, end)`` span parsed from the
        compare file's unified-diff patch (hunk ``+start,count`` headers).
        A file whose patch is missing or carries no hunks maps to an empty
        list — callers treat that as a file-level touch, not "no change".
        Renames contribute both the new and previous filename. Any API
        failure propagates; callers must treat it as "no line data" and
        resolve findings exactly as before (fail-open).
        """
        head_sha = self.get_pr_head_sha()
        if not since_sha or not head_sha or since_sha == head_sha:
            return {}
        compare = self._get_repo().compare(since_sha, head_sha)
        # Same truncation guard as get_files_changed_since: GitHub caps the
        # compare files array at 300 with no pagination, so a full page means
        # the delta is inconclusive and callers must not trust partial data.
        if len(compare.files) >= 300:
            raise RuntimeError(
                f"delta compare returned {len(compare.files)} files; GitHub caps compare at 300, scope inconclusive")
        lines: dict[str, list] = {}
        for changed_file in compare.files:
            patch = getattr(changed_file, "patch", None)
            ranges = parse_patch_new_line_ranges(patch if isinstance(patch, str) else "")
            for name in (getattr(changed_file, "filename", None),
                         getattr(changed_file, "previous_filename", None)):
                if name:
                    lines[name] = ranges
        return lines

    def get_pr_file_content(self, file_path: str, branch: str, propagate_errors: bool = False) -> str:
        try:
            file_content_str = str(
                self._get_repo()
                .get_contents(file_path, ref=branch)
                .decoded_content.decode()
            )
        except GithubException as e:
            if e.status == 404:
                return ""
            if propagate_errors:
                raise
            file_content_str = ""
        except (RequestException, UnicodeDecodeError, binascii.Error, AssertionError, AttributeError):
            # Decoding corrupt base64 content can raise binascii.Error; submodule entries
            # without file content may raise AssertionError.
            if propagate_errors:
                raise
            file_content_str = ""
        return file_content_str

    def get_pr_file_content_snapshot(self, file_path: str, branch: str) -> FileContentSnapshot:
        try:
            file_obj = self._get_repo().get_contents(file_path, ref=branch)
        except GithubException as e:
            if e.status != 404:
                raise
            return FileContentSnapshot("", False, None)
        contents = file_obj.decoded_content.decode()
        if not isinstance(file_obj.sha, str) or not file_obj.sha:
            raise ValueError("GitHub file snapshot is missing its blob SHA")
        return FileContentSnapshot(contents, True, file_obj.sha)

    def create_or_update_pr_file(
        self, file_path: str, branch: str, contents="", message="", *, expected_snapshot: FileContentSnapshot
    ) -> Commit:
        if not self._pr_head_in_base_repo():
            raise ValueError("Cannot write to a fork pull request")
        repo = self._get_repo()
        if expected_snapshot.exists:
            if not isinstance(expected_snapshot.revision, str) or not expected_snapshot.revision:
                raise ValueError("GitHub file update requires the captured blob SHA")
            response = repo.update_file(
                path=file_path,
                message=message,
                content=contents,
                sha=expected_snapshot.revision,
                branch=branch,
            )
        else:
            try:
                repo.get_contents(file_path, ref=branch)
            except GithubException as e:
                if e.status != 404:
                    raise
                # Do not retry the final creation conflict as an update; GitHub
                # rejects a file created after the preliminary absence check.
                response = repo.create_file(
                    path=file_path, message=message, content=contents, branch=branch
                )
            else:
                raise ConcurrentFileUpdateError("The file appeared after the changelog snapshot")
        return response["commit"]

    def _pr_head_in_base_repo(self) -> bool:
        """True when the pull request head branch lives in the base repository itself.

        A fork pull request carries a bare head ref that the contents API resolves
        against the base repository, so writing to that ref would land on the base
        repository's same-named branch. A deleted head fork (``head.repo`` is null)
        cannot be confirmed as same-repository, so it is treated as a fork.
        """
        pr = getattr(self, "pr", None)
        head_name = getattr(getattr(getattr(pr, "head", None), "repo", None), "full_name", None)
        base_name = getattr(getattr(getattr(pr, "base", None), "repo", None), "full_name", None)
        if not isinstance(head_name, str) or not head_name:
            return False
        if not isinstance(base_name, str) or not base_name:
            return False
        return head_name.casefold() == base_name.casefold()

    def _get_pr_file_content(self, file: FilePatchInfo, sha: str, path: str = None) -> str:
        file_path = path or file.filename
        lock = self._diff_files_lock
        cache = getattr(self, "_revision_file_contents", None)
        if cache is None:
            with lock:
                cache = getattr(self, "_revision_file_contents", None)
                if cache is None:
                    cache = self._revision_file_contents = {}
        key = (self.repo, sha, file_path)
        with lock:
            if key in cache:
                return cache[key]
        content = self.get_pr_file_content(file_path, sha)
        if content:
            with lock:
                cache[key] = content
        return content

    def _get_file_content_direct(self, file_path: str, sha: str) -> str:
        """Fetch one file's decoded content via a thread-local requests.Session.

        Shares the provider's installation token but never touches PyGithub's
        shared requests.Session concurrently. Mirrors get_pr_file_content's error
        handling: 404 -> "", network/decode errors -> "".
        """
        lock = self._diff_files_lock
        cache = getattr(self, "_revision_file_contents", None)
        if cache is None:
            with lock:
                cache = getattr(self, "_revision_file_contents", None)
                if cache is None:
                    cache = self._revision_file_contents = {}
        key = (self.repo, sha, file_path)
        with lock:
            if key in cache:
                return cache[key]
        try:
            decoded = self.get_pr_file_content(file_path, sha)
        except Exception as e:
            get_logger().warning(f"Failed to fetch file content for {file_path} at {sha}: {e}")
            return ""
        if decoded:
            with lock:
                cache[key] = decoded
        return decoded

    def _fetch_file_contents_parallel(self, tasks, max_workers: int = 8) -> dict:
        """
        Fetch GitHub file contents in parallel using a thread pool.

        Each task is a (file, sha, path, kind) tuple. Returns a dict mapping the
        task tuple to the fetched content string (empty string on failure). Uses a
        thread-safe revision cache so concurrent workers do not duplicate API
        calls for the same (repo, sha, path). Each worker fetches via a
        thread-local requests.Session using the provider's installation token, so
        PyGithub's shared session is never touched concurrently.
        """
        results: dict = {}
        if not tasks:
            return results

        lock = self._diff_files_lock

        def fetch_one(file, sha, path, kind):
            file_path = path or file.filename
            cache = getattr(self, "_revision_file_contents", None)
            if cache is None:
                with lock:
                    cache = getattr(self, "_revision_file_contents", None)
                    if cache is None:
                        cache = self._revision_file_contents = {}
            key = (self.repo, sha, file_path)
            with lock:
                if key in cache:
                    return cache[key]
            try:
                content = self._get_file_content_direct(file_path, sha)
            except Exception as e:
                get_logger().warning(
                    f"Failed to fetch file content for {file_path} at {sha}: {e}"
                )
                content = ""
            if content:
                with lock:
                    cache[key] = content
            return content

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_task = {
                executor.submit(fetch_one, file, sha, path, kind): (file, sha, path, kind)
                for file, sha, path, kind in tasks
            }
            for future in as_completed(future_to_task):
                file, sha, path, kind = future_to_task[future]
                try:
                    results[(file.filename, sha, path)] = future.result()
                except Exception as e:
                    get_logger().warning(
                        f"Failed to fetch file content for {path or file.filename} at {sha}: {e}"
                    )
                    results[(file.filename, sha, path)] = ""
        return results

    def get_pr_check_runs(self) -> dict:
        """Fetch check runs and commit statuses for the PR head via REST.

        Returns ``{"check_runs": [...], "statuses": [...]}`` raw payloads.
        Check-run fetch errors propagate so the caller can fail open; a
        missing/failed statuses response yields an empty list instead, since
        check runs are the primary signal.
        """
        sha = self.get_pr_head_sha()
        if not sha:
            return {"check_runs": [], "statuses": []}
        base = f"{self.base_url}/repos/{self.repo}/commits/{sha}"
        check_runs: list = []
        url = f"{base}/check-runs"
        parameters = {"per_page": 100}
        # Cap pagination so a pathological run count cannot stall the command.
        for _ in range(3):
            if not url:
                break
            headers, data = self.pr._requester.requestJsonAndCheck(
                "GET", url, parameters=parameters)
            if isinstance(data, dict):
                check_runs.extend(data.get("check_runs") or [])
            url = _next_page_url(headers)
            parameters = None  # next-page URL carries its own query
        statuses: list = []
        try:
            _, data = self.pr._requester.requestJsonAndCheck(
                "GET", f"{base}/status")
            if isinstance(data, dict):
                statuses = data.get("statuses") or []
        except (GithubException, RequestException) as e:
            get_logger().warning(f"Failed to fetch commit statuses: {e}")
        return {"check_runs": check_runs, "statuses": statuses}

    def get_pr_file_names(self, max_pages: int = 5) -> list[str]:
        """Return changed file paths for the PR via REST ``pulls/{n}/files``.

        Bounded pagination (``max_pages`` × 100) — used by repo-config filters
        like ``allowOnlyFolders``; a truncated list can only fail open.
        """
        names: list[str] = []
        url = f"{self.base_url}/repos/{self.repo}/pulls/{self.pr_num}/files"
        parameters = {"per_page": 100}
        for _ in range(max_pages):
            if not url:
                break
            headers, data = self.pr._requester.requestJsonAndCheck(
                "GET", url, parameters=parameters)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("filename"):
                        names.append(str(item["filename"]))
            url = _next_page_url(headers)
            parameters = None
        return names

    def get_commit_messages(self) -> str:
        """
        Retrieves the commit messages of a pull request.

        Returns:
            str: A string containing the commit messages of the pull request.
        """
        max_tokens = get_settings().get("CONFIG.MAX_COMMITS_TOKENS", None)
        try:
            commit_list = self.pr.get_commits()
            commit_messages = [commit.commit.message for commit in commit_list]
            commit_messages_str = "\n".join([f"{i + 1}. {message}" for i, message in enumerate(commit_messages)])
        except (GithubException, RequestException, AttributeError) as e:
            get_logger().warning(f"Failed to get commit messages: {e}")
            commit_messages_str = ""
        if max_tokens:
            commit_messages_str = clip_tokens(commit_messages_str, max_tokens)
        return commit_messages_str

    def get_pr_id(self):
        try:
            pr_id = f"{self.repo}/{self.pr_num}"
            return pr_id
        except AttributeError:
            return ""
