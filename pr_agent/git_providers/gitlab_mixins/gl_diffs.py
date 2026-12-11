from urllib.parse import quote

from pr_agent.algo.file_filter import filter_ignored
from pr_agent.algo.git_patch_processing import count_patch_lines, decode_if_bytes
from pr_agent.algo.language_handler import is_valid_file
from pr_agent.algo.types import EDIT_TYPE, FilePatchInfo
from pr_agent.algo.utils import load_large_diff
from pr_agent.log import get_logger

from ..git_provider import MAX_FILES_ALLOWED_FULL

from ._shared import (
    _DIFF_READY_RETRY_DELAYS,
    GitLabDiffNotReadyError,
    IncompleteGitLabDiffError,
    _diff_ready_sleep,
)


class DiffsMixin:
    def _get_merge_request_changes(self) -> dict:
        """Collect all MR diff pages with stable metadata and their matching refs."""
        cached_changes = getattr(self, "_merge_request_changes_cache", None)
        if cached_changes is not None:
            return dict(cached_changes)

        project_id = quote(str(self.id_project), safe="")
        path = f"/projects/{project_id}/merge_requests/{self.id_mr}"
        attempts = len(_DIFF_READY_RETRY_DELAYS) + 1
        for attempt, delay in enumerate((*_DIFF_READY_RETRY_DELAYS, None), start=1):
            try:
                changes = self._collect_merge_request_changes(path)
                if isinstance(changes.get("changes_count"), str) and changes["changes_count"].isdecimal():
                    self._merge_request_changes_cache = dict(changes)
                return changes
            except GitLabDiffNotReadyError as e:
                if delay is None:
                    raise IncompleteGitLabDiffError(
                        f"{e} after {attempt} attempts. GitLab may still be preparing this large "
                        "merge request; re-run the command in a few minutes."
                    ) from e
                get_logger().warning(
                    f"Merge request {self.id_mr} diff not ready yet "
                    f"(attempt {attempt}/{attempts}), retrying in {delay}s: {e}"
                )
                _diff_ready_sleep(delay)
        # Unreachable in practice: the final loop iteration always re-raises. Keeps the
        # explicit return contract if the delays tuple ever changes shape.
        raise IncompleteGitLabDiffError(
            f"GitLab merge request {self.id_mr} diff collection ended without a verdict"
        )

    def _collect_merge_request_changes(self, path: str) -> dict:
        """Collect the diff pages once, failing on unstable or not-yet-ready responses."""
        for attempt in range(2):
            before = self.gl.http_get(path)
            changes = self.gl.http_list(f"{path}/diffs", get_all=True)
            after = self.gl.http_get(path)
            if any(before.get(key) != after.get(key) for key in ("sha", "diff_refs", "changes_count")):
                if attempt == 0:
                    continue
                raise IncompleteGitLabDiffError(
                    f"GitLab merge request {self.id_mr} changed while collecting its diff pages"
                )

            changes_count = after.get("changes_count")
            if isinstance(changes_count, str):
                if not changes_count:
                    raise GitLabDiffNotReadyError(f"GitLab merge request {self.id_mr} diff is not ready")
                if changes_count.endswith("+"):
                    raise IncompleteGitLabDiffError(
                        f"GitLab merge request {self.id_mr} exceeds GitLab's diff limits ({changes_count} files); "
                        "split it into smaller merge requests"
                    )
                if changes_count.isdecimal() and len(changes) != int(changes_count):
                    raise IncompleteGitLabDiffError(
                        f"GitLab returned {len(changes)} merge-request files but reported {changes_count}"
                    )
            diff_refs = after.get("diff_refs")
            if changes and (not isinstance(diff_refs, dict) or any(
                not isinstance(diff_refs.get(key), str) or not diff_refs[key] for key in ("base_sha", "head_sha")
            )):
                raise GitLabDiffNotReadyError(
                    f"GitLab merge request {self.id_mr} diff refs are not ready"
                )
            return {"changes": changes, "diff_refs": diff_refs if isinstance(diff_refs, dict) else {},
                    "changes_count": changes_count}

    def get_diff_files(self) -> list[FilePatchInfo]:
        """
        Retrieves the list of files that have been modified, added, deleted, or renamed in a pull request in GitLab,
        along with their content and patch information.

        Returns:
            diff_files (List[FilePatchInfo]): List of FilePatchInfo objects representing the modified, added, deleted,
            or renamed files in the merge request.
        """

        if self.diff_files is not None:
            return self.diff_files

        incremental_active = bool(
            getattr(self, 'incremental', None)
            and getattr(self.incremental, 'is_incremental', False)
            and getattr(self, 'unreviewed_files_map', None)
        )

        if incremental_active:
            raw_changes = list(self.unreviewed_files_map.values())
            base_sha_for_content = self.incremental.last_seen_commit_sha
            # `_incremental_head_sha` is populated by `_get_incremental_commits()` whenever
            # incremental_active is true; we still guard for defensive callers.
            head_sha_for_content = getattr(self, '_incremental_head_sha', None)
            if not head_sha_for_content:
                head_sha_for_content = (self.mr.diff_refs or {}).get('head_sha')
            diff_refs = {"base_sha": base_sha_for_content, "head_sha": head_sha_for_content}
        else:
            mr_changes = self._get_merge_request_changes()
            raw_changes = mr_changes.get('changes', [])
            diff_refs = mr_changes["diff_refs"]
            base_sha_for_content = diff_refs.get('base_sha')
            head_sha_for_content = diff_refs.get('head_sha')
        raw_changes = self._expand_submodule_changes(raw_changes, diff_refs)
        diffs_original = raw_changes
        diffs = filter_ignored(diffs_original, 'gitlab')
        if diffs != diffs_original:
            try:
                names_original = [diff['new_path'] for diff in diffs_original]
                names_filtered = [diff['new_path'] for diff in diffs]
                get_logger().info(f"Filtered out [ignore] files for merge request {self.id_mr}", extra={
                    'original_files': names_original,
                    'filtered_files': names_filtered
                })
            except (KeyError, TypeError):
                # Keep logging best-effort: a diff entry without a path must not stop diff collection.
                pass

        diff_files = []
        invalid_files_names = []
        counter_valid = 0
        for diff in diffs:
            if not is_valid_file(diff['new_path']):
                invalid_files_names.append(diff['new_path'])
                continue

            # allow only a limited number of files to be fully loaded. We can manage the rest with diffs only
            counter_valid += 1
            content_fetch_failed = False
            if counter_valid < MAX_FILES_ALLOWED_FULL or not diff['diff']:
                # Missing GitLab patches require every applicable content read. Treat an
                # unexpected 404 as a failed read, or an empty side would invent changes.
                strict_options = {"propagate_errors": True, "missing_is_error": True} if not diff['diff'] else {}
                old_options = (
                    {"propagate_errors": True}
                    if incremental_active and diff['new_file'] and not diff['diff'] else strict_options
                )
                new_options = (
                    {"propagate_errors": True}
                    if incremental_active and diff['deleted_file'] and not diff['diff'] else strict_options
                )
                try:
                    original_file_content_str = (
                        ''
                        if not incremental_active and diff['new_file']
                        else self.get_pr_file_content(diff['old_path'], base_sha_for_content, **old_options)
                    )
                    new_file_content_str = (
                        ''
                        if not incremental_active and diff['deleted_file']
                        else self.get_pr_file_content(diff['new_path'], head_sha_for_content, **new_options)
                    )
                except Exception as e:
                    if diff['diff']:
                        raise
                    get_logger().warning(f"Cannot reconstruct missing GitLab patch for {diff['new_path']}: {e}")
                    original_file_content_str = ''
                    new_file_content_str = ''
                    content_fetch_failed = True
            else:
                if counter_valid == MAX_FILES_ALLOWED_FULL:
                    get_logger().info("Too many files in PR, will avoid loading full content for rest of files")
                original_file_content_str = ''
                new_file_content_str = ''

            # Ensure content is properly decoded
            original_file_content_str = decode_if_bytes(original_file_content_str)
            new_file_content_str = decode_if_bytes(new_file_content_str)

            edit_type = EDIT_TYPE.MODIFIED
            if diff['new_file']:
                edit_type = EDIT_TYPE.ADDED
            elif diff['deleted_file']:
                edit_type = EDIT_TYPE.DELETED
            elif diff['renamed_file']:
                edit_type = EDIT_TYPE.RENAMED

            filename = diff['new_path']
            patch = diff['diff']
            if not patch and not content_fetch_failed:
                patch = load_large_diff(filename, new_file_content_str, original_file_content_str)


            num_plus_lines, num_minus_lines = count_patch_lines(patch)
            diff_files.append(
                FilePatchInfo(original_file_content_str, new_file_content_str,
                              patch=patch,
                              filename=filename,
                              edit_type=edit_type,
                              old_filename=None if diff['old_path'] == diff['new_path'] else diff['old_path'],
                              num_plus_lines=num_plus_lines,
                              num_minus_lines=num_minus_lines,
                              content_fetch_failed=content_fetch_failed, ))
        if invalid_files_names:
            get_logger().info(f"Filtered out files with invalid extensions: {invalid_files_names}")

        self.filtered_diff_file_names = invalid_files_names
        # Retry provisional empty diffs until GitLab reports a verified change count.
        if not diff_files and not incremental_active:
            change_count = mr_changes.get("changes_count")
            if not isinstance(change_count, str) or not change_count.isdecimal():
                return diff_files
        self.diff_files = diff_files
        return diff_files

    def get_files(self) -> list:
        if (getattr(self, 'incremental', None)
                and getattr(self.incremental, 'is_incremental', False)
                and getattr(self, 'unreviewed_files_map', None)):
            return list(self.unreviewed_files_map.keys())
        if not self.git_files:
            mr_changes = self._get_merge_request_changes()
            raw_changes = self._expand_submodule_changes(mr_changes.get('changes', []), mr_changes["diff_refs"])
            self.git_files = [c.get('new_path') for c in raw_changes if c.get('new_path')]
        return self.git_files

    def get_pr_file_paths(self) -> list:
        """Return the complete MR file set regardless of incremental review state.

        get_files() returns only the unreviewed subset once an incremental review
        is active, so per-directory settings would change between commands based on
        which files the review already covered. Discovery instead walks the full MR
        changes, keeping both old_path and new_path so both sides of a rename apply.
        """
        mr_changes = self._get_merge_request_changes()
        raw_changes = self._expand_submodule_changes(mr_changes.get('changes', []), mr_changes["diff_refs"])
        return [c for c in raw_changes if c.get('new_path') or c.get('old_path')]

    def get_relevant_diff(self, relevant_file: str, relevant_line_in_file: str) -> dict | None:
        _changes = self._get_merge_request_changes()
        _changes['changes'] = self._expand_submodule_changes(_changes.get('changes', []), _changes["diff_refs"])
        changes = _changes
        if not changes:
            get_logger().error('No changes found for the merge request.')
            return None
        all_diffs = self.mr.diffs.list(page=1, per_page=1, get_all=False)
        if not all_diffs:
            get_logger().error('No diffs found for the merge request.')
            return None
        for change in changes['changes']:
            if change['new_path'] == relevant_file and relevant_line_in_file in change['diff']:
                return all_diffs[0]
        get_logger().debug(
            f'No relevant diff found for {relevant_file} {relevant_line_in_file}. Falling back to latest diff.')
        return self.last_diff  # fallback to the latest diff if no relevant diff is found
