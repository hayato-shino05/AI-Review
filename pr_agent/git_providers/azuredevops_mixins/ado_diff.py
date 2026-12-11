from __future__ import annotations

import difflib
import re

from pr_agent.algo.comment_identity import (
    PRCodeSuggestionsIdentity,
    add_comment_identity,
    format_pr_code_suggestions_header,
)
from pr_agent.algo.file_filter import filter_ignored
from pr_agent.algo.inline_comment_dedup import (
    body_with_markers,
    code_fingerprint,
    full_body_fingerprint,
    get_inline_comment_store,
    has_marker,
)
from pr_agent.algo.language_handler import is_valid_file
from pr_agent.algo.types import EDIT_TYPE, FilePatchInfo
from pr_agent.algo.utils import load_large_diff, replace_suggestion_blocks
from pr_agent.config_loader import get_settings
from pr_agent.git_providers.git_provider import IncrementalPR
from pr_agent.log import get_logger

from .ado_shared import (
    _get_azure_change_old_path,
    _get_azure_change_path,
    _get_azure_change_type,
    _is_not_found_error,
)

try:
    # noinspection PyUnresolvedReferences
    from azure.devops.released.git import (
        Comment,
        CommentPosition,
        CommentThread,
        CommentThreadContext,
        GitVersionDescriptor,
    )
except ImportError:
    pass


class DiffMixin:
    def _resolve_diff_file_path(self, relevant_file: str) -> str | None:
        if not isinstance(relevant_file, str) or not relevant_file.strip():
            return None
        relevant_file = relevant_file.strip().strip("`").strip()
        if not relevant_file:
            return None
        path_map = getattr(self, "_diff_path_map", None)
        if path_map is None or getattr(self, "diff_files", None) is None:
            diff_paths = [f.filename for f in (self.get_diff_files() or []) if f.filename]
            path_map = {path: path for path in diff_paths}
            for path in diff_paths:
                path_map.setdefault(path.lstrip("/"), path)
            if getattr(self, "diff_files", None) is not None:
                self._diff_path_map = path_map
        return path_map.get(relevant_file) or path_map.get(relevant_file.lstrip("/"))

    def _get_suggestion_end_offset(self, relevant_file: str, relevant_lines_end: int) -> int | None:
        for file in self.diff_files or []:
            if file.filename != relevant_file or not isinstance(file.head_file, str):
                continue
            lines = file.head_file.splitlines()
            if relevant_lines_end > len(lines):
                return None
            line = lines[relevant_lines_end - 1]
            return len(line.encode("utf-16-le")) // 2 + 1
        return None

    @staticmethod
    def _render_suggestion_as_diff(body: str, original_suggestion: dict | None) -> str:
        """Azure DevOps has no committable suggestion blocks, so a ```suggestion fence is
        published verbatim and renders as an uneditable raw block. Replace it with a diff
        block, the same way the Bitbucket providers do."""
        if not original_suggestion:
            return body
        try:
            existing_code = original_suggestion['existing_code'].rstrip() + "\n"
            improved_code = original_suggestion['improved_code'].rstrip() + "\n"
            diff = difflib.unified_diff(existing_code.split('\n'),
                                        improved_code.split('\n'), n=999)
            patch_orig = "\n".join(diff)
            patch = "\n".join(patch_orig.splitlines()[5:]).strip('\n')
            if not patch.strip():
                return body
            diff_code = f"\n\n```diff\n{patch.rstrip()}\n```"
            return replace_suggestion_blocks(body, diff_code)
        except Exception as e:
            get_logger().exception(f"Azure failed to render a code suggestion as a diff, error: {e}")
            return body

    @staticmethod
    def _fallback_suggestion_section(suggestion: dict, reason: str) -> str:
        relevant_file = str(suggestion["relevant_file"]).strip().strip("`").strip().replace("`", "")
        location = (f"`{relevant_file}` "
                    f"(lines {suggestion['relevant_lines_start']}-{suggestion['relevant_lines_end']})")
        return f"{location} - {reason}\n\n{suggestion['body']}"

    @staticmethod
    def _fallback_suggestion_body(section: str, match: re.Match) -> str:
        """Extract the suggestion body from a fallback section."""
        body_start = section.find("\n\n", match.end())
        if body_start == -1:
            return section
        return section[body_start + 2:]

    def _publish_fallback_suggestions(self, suggestions: list[tuple[dict, str]]) -> list[dict]:
        prepared = []
        for suggestion, reason in suggestions:
            try:
                prepared.append((suggestion, self._fallback_suggestion_section(suggestion, reason)))
            except (KeyError, TypeError) as e:
                get_logger().warning(f"Could not format Azure code suggestion fallback, error: {e}")
        if not prepared:
            return []
        header = add_comment_identity(
            format_pr_code_suggestions_header(),
            PRCodeSuggestionsIdentity.UNANCHORED.value,
        )
        try:
            self.publish_comment(
                f"{header}\n\n" + "\n\n---\n\n".join(
                    section for _, section in prepared
                )
            )
        except Exception as e:
            get_logger().exception(f"Azure failed to publish code suggestion fallback, error: {e}")
            published = []
            for suggestion, section in prepared:
                try:
                    self.publish_comment(f"{header}\n\n{section}")
                except Exception as fallback_error:
                    get_logger().exception(
                        f"Azure failed to publish code suggestion fallback, error: {fallback_error}")
                else:
                    published.append(suggestion)
            return published
        return [suggestion for suggestion, _ in prepared]

    def publish_code_suggestions(self, code_suggestions: list) -> bool:
        """
        Publishes code suggestions as comments on the PR.
        """
        publishable_count = 0
        published_count = 0
        skipped_duplicate_count = 0
        fallback_suggestions = []
        dedup_enabled = get_settings().get("config.persistent_inline_comments", False)
        store = get_inline_comment_store(self) if dedup_enabled else None
        local_fingerprints = set()
        status = get_settings().azure_devops.get("default_comment_status", "closed")
        for suggestion in code_suggestions:
            try:
                body = suggestion["body"]
                relevant_file = suggestion["relevant_file"]
                relevant_lines_start = suggestion["relevant_lines_start"]
                relevant_lines_end = suggestion["relevant_lines_end"]
            except (KeyError, TypeError) as e:
                get_logger().warning(f"Could not parse Azure code suggestion, error: {e}")
                continue

            if (not isinstance(body, str) or not isinstance(relevant_file, str)
                    or not isinstance(relevant_lines_start, int) or isinstance(relevant_lines_start, bool)
                    or not isinstance(relevant_lines_end, int) or isinstance(relevant_lines_end, bool)):
                get_logger().warning("Could not parse Azure code suggestion, invalid value types")
                continue

            if not relevant_file.strip().strip("`").strip():
                get_logger().warning("Could not parse Azure code suggestion, relevant_file is empty")
                continue

            if relevant_lines_start < 1:
                get_logger().warning(
                    f"Failed to publish code suggestion, relevant_lines_start is {relevant_lines_start}")
                continue

            if relevant_lines_end < relevant_lines_start:
                get_logger().warning(f"Failed to publish code suggestion, "
                                       f"relevant_lines_end is {relevant_lines_end} and "
                                       f"relevant_lines_start is {relevant_lines_start}")
                continue

            has_suggestion_fence = "```suggestion" in body
            raw_body = body
            body = self._render_suggestion_as_diff(body, suggestion.get("original_suggestion"))
            suggestion = {**suggestion, "body": body}

            publishable_count += 1
            fallback_to_pr_comment = suggestion.get("fallback_to_pr_comment", True)
            fingerprint_file = relevant_file.strip().strip("`").strip().lstrip("/")
            fingerprint_anchor = f"{relevant_lines_start}-{relevant_lines_end}"
            body_fp = None
            code_fp = None
            published_body = body
            should_mark = store is not None and not has_marker(body)
            fingerprints = set()
            if should_mark:
                body_fp = full_body_fingerprint(fingerprint_file, fingerprint_anchor, raw_body)
                code_fp = code_fingerprint(fingerprint_file, fingerprint_anchor, raw_body)
                fingerprints.add(body_fp)
                if code_fp is not None:
                    fingerprints.add(code_fp)
                if any(store.seen(fingerprint) or fingerprint in local_fingerprints
                       for fingerprint in fingerprints):
                    skipped_duplicate_count += 1
                    continue

            resolved_file = self._resolve_diff_file_path(relevant_file)
            if not resolved_file:
                if should_mark:
                    published_body = body_with_markers(body, body_fp, code_fp)
                if fallback_to_pr_comment:
                    local_fingerprints.update(fingerprints)
                    get_logger().warning(f"Could not match '{relevant_file}' to a file in the PR diff, "
                                         f"publishing the suggestion as a PR-level comment")
                    fallback_suggestion = dict(suggestion)
                    fallback_suggestion["body"] = published_body
                    fallback_suggestions.append(
                        (fallback_suggestion, "could not be anchored to a file in the PR diff")
                    )
                else:
                    get_logger().warning(f"Could not match '{relevant_file}' to a file in the PR diff")
                continue

            end_offset = 1
            if has_suggestion_fence:
                end_offset = self._get_suggestion_end_offset(resolved_file, relevant_lines_end)
                if end_offset is None:
                    if fallback_to_pr_comment:
                        if should_mark:
                            published_body = body_with_markers(body, body_fp, code_fp)
                            local_fingerprints.update(fingerprints)
                        get_logger().warning(
                            f"Could not resolve the full suggestion range in '{resolved_file}', "
                            f"publishing the suggestion as a PR-level comment")
                        fallback_suggestion = dict(suggestion)
                        fallback_suggestion["body"] = published_body
                        fallback_suggestions.append(
                            (fallback_suggestion, "could not resolve the complete line range in the PR diff"))
                    else:
                        get_logger().warning(
                            f"Could not resolve the full suggestion range in '{resolved_file}'")
                    continue

            if should_mark:
                published_body = body_with_markers(body, body_fp, code_fp)
                local_fingerprints.update(fingerprints)

            thread_context = CommentThreadContext(
                file_path=resolved_file,
                right_file_start=CommentPosition(offset=1, line=relevant_lines_start),
                right_file_end=CommentPosition(offset=end_offset, line=relevant_lines_end))
            comment = Comment(content=published_body, comment_type=1)
            thread = CommentThread(comments=[comment], thread_context=thread_context, status=status)
            try:
                self.azure_devops_client.create_thread(
                    comment_thread=thread,
                    project=self.workspace_slug,
                    repository_id=self.repo_slug,
                    pull_request_id=self.pr_num
                )
            except Exception as e:
                get_logger().exception(
                    "Azure failed to publish code suggestion, error: {error}",
                    error=e,
                    suggestion=suggestion,
                )
                if fallback_to_pr_comment:
                    fallback_suggestion = dict(suggestion)
                    fallback_suggestion["body"] = published_body
                    fallback_suggestions.append(
                        (fallback_suggestion, "could not be published as an inline comment")
                    )
            else:
                published_count += 1
                self._threads_cache = None
                if store is not None:
                    store.add(body_fp)
                    store.add(code_fp)
                    store.add_body(published_body)
                recent_bodies = getattr(self, "_published_inline_comment_bodies", None)
                if recent_bodies is None:
                    recent_bodies = []
                    self._published_inline_comment_bodies = recent_bodies
                if published_body not in recent_bodies:
                    recent_bodies.append(published_body)
        if fallback_suggestions:
            published_fallbacks = self._publish_fallback_suggestions(fallback_suggestions)
            published_count += len(published_fallbacks)
            if store is not None:
                for suggestion in published_fallbacks:
                    store.add_body(suggestion["body"])
        return published_count > 0 or publishable_count == skipped_duplicate_count

    def get_files(self):
        if (isinstance(getattr(self, "incremental", None), IncrementalPR)
                and self.incremental.is_incremental
                and self.unreviewed_files_map):
            return list(self.unreviewed_files_map.keys())
        return [
            path
            for change in self._get_pr_iteration_changes()
            if (path := _get_azure_change_path(change))
        ]

    def _get_pr_iteration_changes(self):
        cached_changes = getattr(self, "_pr_iteration_changes_cache", None)
        if cached_changes is not None:
            return cached_changes

        iterations = self.azure_devops_client.get_pull_request_iterations(
            repository_id=self.repo_slug,
            pull_request_id=self.pr_num,
            project=self.workspace_slug,
        )
        if not iterations:
            self._pr_iteration_changes_cache = []
            return self._pr_iteration_changes_cache

        iteration_id = iterations[-1].id
        all_changes = []
        skip = 0
        top = 2000
        seen_continuations = set()
        while True:
            page = self.azure_devops_client.get_pull_request_iteration_changes(
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
                iteration_id=iteration_id,
                project=self.workspace_slug,
                top=top,
                skip=skip,
                compare_to=0,
            )
            all_changes.extend(getattr(page, "change_entries", None) or [])

            next_skip = getattr(page, "next_skip", None) or 0
            next_top = getattr(page, "next_top", None) or 0
            if next_skip == 0 and next_top == 0:
                break

            continuation = (next_skip, next_top)
            valid_continuation = (
                all(isinstance(value, int) and not isinstance(value, bool) and value > 0
                    for value in continuation)
                and next_skip > skip
                and continuation not in seen_continuations
            )
            if not valid_continuation:
                raise RuntimeError(
                    f"Invalid Azure iteration changes continuation: skip={next_skip}, top={next_top}"
                )
            seen_continuations.add(continuation)
            skip, top = continuation

        self._pr_iteration_changes_cache = all_changes
        return self._pr_iteration_changes_cache

    def get_diff_files(self) -> list[FilePatchInfo]:
        try:

            if self.diff_files is not None:
                return self.diff_files
            self._diff_path_map = None

            if self.pr.last_merge_commit is None or self.pr.last_merge_target_commit is None:
                get_logger().info(
                    f"PR {self.pr_num} has no last_merge_commit/last_merge_target_commit; "
                    f"cannot compute diff files."
                )
                self.diff_files = []
                return []

            base_sha = self.pr.last_merge_target_commit
            head_sha = self.pr.last_merge_commit

            diff_files = []
            diffs = []
            diff_types = {}
            old_paths = {}
            for change in self._get_pr_iteration_changes():
                path = _get_azure_change_path(change)
                if path:
                    diffs.append(path)
                    change_type = _get_azure_change_type(change)
                    diff_types[path] = change_type
                    if "rename" in change_type:
                        old_paths[path] = _get_azure_change_old_path(change)

            # wrong implementation - gets all the files that were changed in any commit in the PR
            # commits = self.azure_devops_client.get_pull_request_commits(
            #     project=self.workspace_slug,
            #     repository_id=self.repo_slug,
            #     pull_request_id=self.pr_num,
            # )
            #
            # diff_files = []
            # diffs = []
            # diff_types = {}

            # for c in commits:
            #     changes_obj = self.azure_devops_client.get_changes(
            #         project=self.workspace_slug,
            #         repository_id=self.repo_slug,
            #         commit_id=c.commit_id,
            #     )
            #     for i in changes_obj.changes:
            #         if i["item"]["gitObjectType"] == "tree":
            #             continue
            #         diffs.append(i["item"]["path"])
            #         diff_types[i["item"]["path"]] = i["changeType"]
            #
            # diffs = list(set(diffs))

            diffs_original = diffs
            diffs = filter_ignored(diffs_original, "azure")
            if diffs_original != diffs:
                try:
                    get_logger().info("Filtered out [ignore] files for pull request:", extra=
                    {"files": diffs_original,  # diffs is just a list of names
                     "filtered_files": diffs})
                except Exception:
                    pass

            incremental_active = (
                isinstance(getattr(self, "incremental", None), IncrementalPR)
                and self.incremental.is_incremental
                and bool(self.unreviewed_files_map)
                and self.incremental.last_seen_commit_sha
            )
            if incremental_active:
                # Both sides of an incremental diff have to come from the source branch. head_sha
                # is the merge commit, i.e. the source branch already merged with the target, while
                # the old side below is read from the source-side last_seen_commit_sha. Diffing
                # those two mixes histories: any target-branch commit that touched a file the new
                # commits also touch is reported as the PR author's work. github_provider reads the
                # new side from pr.head.sha and gitlab_provider from diff_refs head_sha, so both
                # stay on the source branch here too.
                source_head = getattr(self.pr, "last_merge_source_commit", None)
                if source_head is not None:
                    head_sha = source_head
                else:
                    get_logger().warning(
                        f"PR {self.pr_num} has no last_merge_source_commit; the incremental diff keeps "
                        f"the merge commit and may report target-branch changes as the author's"
                    )
                diffs = [f for f in diffs if f in self.unreviewed_files_map]

            invalid_files_names = []
            for file in diffs:
                if not is_valid_file(file):
                    invalid_files_names.append(file)
                    continue

                version = GitVersionDescriptor(
                    version=head_sha.commit_id, version_type="commit"
                )
                new_fetch_failed = False
                original_fetch_failed = False
                try:
                    new_file_content_str = self.azure_devops_client.get_item(
                        repository_id=self.repo_slug,
                        path=file,
                        project=self.workspace_slug,
                        version_descriptor=version,
                        download=False,
                        include_content=True,
                    )

                    new_file_content_str = new_file_content_str.content
                except Exception as error:
                    get_logger().error(
                        "Failed to retrieve new file content of {file} at version {version}",
                        file=file,
                        version=str(version),
                        error=error,
                    )
                    new_file_content_str = ""
                    new_fetch_failed = True

                edit_type = EDIT_TYPE.MODIFIED
                if diff_types[file] == "add":
                    edit_type = EDIT_TYPE.ADDED
                elif diff_types[file] == "delete":
                    edit_type = EDIT_TYPE.DELETED
                elif "rename" in diff_types[file]: # diff_type can be `rename` | `edit, rename`
                    edit_type = EDIT_TYPE.RENAMED

                old_filename = old_paths.get(file) if edit_type == EDIT_TYPE.RENAMED else None
                if edit_type == EDIT_TYPE.RENAMED and old_filename is None:
                    get_logger().warning(
                        f"Azure rename entry for {file} has no usable old path; using empty base content"
                    )

                if edit_type == EDIT_TYPE.ADDED or (edit_type == EDIT_TYPE.RENAMED and old_filename is None):
                    original_file_content_str = ""
                elif incremental_active:
                    inc_version = GitVersionDescriptor(
                        version=self.incremental.last_seen_commit_sha, version_type="commit"
                    )
                    try:
                        inc_original = self.azure_devops_client.get_item(
                            repository_id=self.repo_slug,
                            path=old_filename or file,
                            project=self.workspace_slug,
                            version_descriptor=inc_version,
                            download=False,
                            include_content=True,
                        )
                        original_file_content_str = inc_original.content or ""
                    except Exception as error:
                        if (
                            edit_type == EDIT_TYPE.RENAMED
                            and old_filename != file
                            and _is_not_found_error(error)
                        ):
                            try:
                                inc_original = self.azure_devops_client.get_item(
                                    repository_id=self.repo_slug,
                                    path=file,
                                    project=self.workspace_slug,
                                    version_descriptor=inc_version,
                                    download=False,
                                    include_content=True,
                                )
                                original_file_content_str = inc_original.content or ""
                            except Exception as retry_error:
                                get_logger().warning(
                                    f"Failed to retrieve original of {old_filename} "
                                    f"at {self.incremental.last_seen_commit_sha}; "
                                    f"retry at {file} also failed: {retry_error}"
                                )
                                original_file_content_str = ""
                                original_fetch_failed = True
                        else:
                            get_logger().warning(
                                f"Failed to retrieve original of {old_filename or file} "
                                f"at {self.incremental.last_seen_commit_sha}: {error}"
                            )
                            original_file_content_str = ""
                            original_fetch_failed = True
                else:
                    base_version = GitVersionDescriptor(
                        version=base_sha.commit_id, version_type="commit"
                    )
                    try:
                        base_original = self.azure_devops_client.get_item(
                            repository_id=self.repo_slug,
                            path=old_filename or file,
                            project=self.workspace_slug,
                            version_descriptor=base_version,
                            download=False,
                            include_content=True,
                        )
                        original_file_content_str = base_original.content
                    except Exception as error:
                        get_logger().error(
                            "Failed to retrieve original file content of {file} at version {version}",
                            file=old_filename or file,
                            version=str(base_version),
                            error=error,
                        )
                        original_file_content_str = ""
                        original_fetch_failed = True

                # An empty side only renders as a whole-file add or delete when the edit type
                # does not already imply it, so a deletion keeps its legitimately empty head
                # side and an addition keeps its legitimately empty base side.
                content_fetch_failed = (
                    (new_fetch_failed and edit_type != EDIT_TYPE.DELETED)
                    or original_fetch_failed
                )
                if content_fetch_failed:
                    # A fetch failure leaves one side empty, and load_large_diff turns an empty
                    # side into a whole-file addition or deletion. Keep the file in the diff (a
                    # missing file is also a blind spot) but publish no patch, so the model is
                    # never handed invented changes.
                    patch = ""
                    get_logger().error(
                        f"Not emitting a patch for {file}: one side of the content could not be "
                        f"read, and the partial read would render as a whole-file change")
                else:
                    patch = load_large_diff(
                        file, new_file_content_str, original_file_content_str, show_warning=False
                    ).rstrip("\r\n")
                if incremental_active:
                    self.unreviewed_files_map[file] = patch

                # count number of lines added and removed
                patch_lines = patch.splitlines(keepends=True)
                num_plus_lines = len([line for line in patch_lines if line.startswith('+')])
                num_minus_lines = len([line for line in patch_lines if line.startswith('-')])

                diff_files.append(
                    FilePatchInfo(
                        original_file_content_str,
                        new_file_content_str,
                        patch=patch,
                        filename=file,
                        edit_type=edit_type,
                        old_filename=old_filename,
                        num_plus_lines=num_plus_lines,
                        num_minus_lines=num_minus_lines,
                        content_fetch_failed=content_fetch_failed,
                    )
                )
            get_logger().info(f"Invalid files: {invalid_files_names}")

            self.filtered_diff_file_names = invalid_files_names
            self.diff_files = diff_files
            return diff_files
        except Exception as e:
            get_logger().exception(f"Failed to get diff files, error: {e}")
            raise
