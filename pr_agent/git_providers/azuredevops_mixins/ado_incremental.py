from __future__ import annotations

import datetime as _dt

from pr_agent.algo.comment_identity import (
    comment_matches_any_identity,
    get_pr_review_comment_identifiers,
)
from pr_agent.algo.file_filter import filter_ignored
from pr_agent.algo.language_handler import is_valid_file
from pr_agent.git_providers.git_provider import IncrementalPR
from pr_agent.log import get_logger

from .ado_shared import _AzureCommitAdapter, _get_azure_change_path, _to_naive_utc


class IncrementalMixin:
    def get_incremental_commits(self, incremental=None, kind: str = "review"):
        if incremental is None:
            incremental = IncrementalPR(False)
        self.incremental = incremental
        if self.incremental.is_incremental:
            # Recompute a diff cached for a different incremental scope.
            self.diff_files = None
            self._diff_path_map = None
            self.unreviewed_files_map = {}
            self._incremental_kind = kind
            self._get_incremental_commits()

    def _get_incremental_commits(self):
        if not self.pr_commits:
            raw = list(self.azure_devops_client.get_pull_request_commits(
                project=self.workspace_slug,
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
            ))
            # Azure returns newest-first; oldest-first matches GitHub iteration order.
            raw.reverse()
            self.pr_commits = [_AzureCommitAdapter(c) for c in raw]

        kind = getattr(self, "_incremental_kind", "review")
        prefixes = self._INCREMENTAL_ANCHOR_PREFIXES.get(kind, ())
        self.previous_review = self._find_incremental_anchor(prefixes)
        if not self.previous_review:
            get_logger().info(f"No previous {kind} comment found, will review the entire PR")
            self.incremental.is_incremental = False
            return

        self.incremental.commits_range = self._get_commit_range()
        if self.incremental.commits_range is None:
            return
        candidate_paths = []
        had_errors = False
        non_merge_seen = False
        for commit in self.incremental.commits_range:
            if len(commit.parents) > 1:
                get_logger().info(f"Skipping merge commit {commit.sha}")
                continue
            non_merge_seen = True
            try:
                changes_obj = self.azure_devops_client.get_changes(
                    project=self.workspace_slug,
                    repository_id=self.repo_slug,
                    commit_id=commit.commit_id,
                )
            except Exception as e:
                had_errors = True
                get_logger().warning(f"Failed to fetch changes for {commit.commit_id}: {e}")
                continue
            for change in (getattr(changes_obj, "changes", None) or []):
                path = _get_azure_change_path(change)
                if path:
                    candidate_paths.append(path)

        if had_errors:
            get_logger().warning(
                "Failed to fetch changes for incremental commits; falling back to full review."
            )
            self.incremental.is_incremental = False
            return

        if candidate_paths:
            deduped = list(dict.fromkeys(candidate_paths))
            filtered = filter_ignored(deduped, "azure")
            for path in filtered:
                if is_valid_file(path):
                    self.unreviewed_files_map[path] = path
        elif self.incremental.commits_range and not non_merge_seen:
            get_logger().info(
                "Incremental range only contains merge commits; falling back to full review."
            )
            self.incremental.is_incremental = False

    def _get_commit_range(self):
        last_review_time = _to_naive_utc(getattr(self.previous_review, "created_at", None))
        if last_review_time is None or not self.pr_commits:
            get_logger().info(
                "Cannot compute incremental commit range "
                "(missing previous review timestamp or PR commits); falling back to full review."
            )
            self.incremental.is_incremental = False
            return None
        # Walk newest -> oldest to find the newest commit that predates the previous review
        # (the "last seen" baseline). The new range is then everything positioned after that
        # baseline, sliced by index — not by re-testing each commit's date — so that commits
        # with a missing author date (the adapter allows author.date to be None) are still
        # included rather than silently dropped from the incremental scope.
        last_seen_index = None
        saw_reliable_date = False
        for index in range(len(self.pr_commits) - 1, -1, -1):
            cdate = self.pr_commits[index].commit.author.date
            if cdate is None:
                continue
            saw_reliable_date = True
            if cdate <= last_review_time:
                last_seen_index = index
                self.incremental.last_seen_commit = self.pr_commits[index]
                break
        if not saw_reliable_date:
            get_logger().info(
                "All PR commit author dates are missing; cannot compute incremental range. "
                "Falling back to full review."
            )
            self.incremental.is_incremental = False
            return None
        # No commit predates the previous review, so there is no baseline to diff against.
        # Without it get_diff_files() cannot rebuild the incremental diff and would silently
        # fall back to the full PR diff while still claiming to be incremental — so degrade
        # explicitly to a full review instead.
        if last_seen_index is None:
            get_logger().info(
                "No PR commit predates the previous review (no last-seen baseline commit); "
                "falling back to full review."
            )
            self.incremental.is_incremental = False
            return None
        commits_range = self.pr_commits[last_seen_index + 1:]
        if commits_range:
            self.incremental.first_new_commit = commits_range[0]
        return commits_range

    def get_previous_review(self, *, full: bool, incremental: bool):
        if not (full or incremental):
            raise ValueError("At least one of full or incremental must be True")
        identifiers = get_pr_review_comment_identifiers(full=full, incremental=incremental)
        return self._find_incremental_anchor(identifiers)

    def _find_incremental_anchor(self, identifiers):
        if not identifiers:
            return None
        matches = []
        for comment in self.get_issue_comments():
            body = getattr(comment, "body", None)
            if not body or not comment_matches_any_identity(body, identifiers):
                continue
            try:
                if self.is_comment_authored_by_pr_agent(comment):
                    matches.append(comment)
            except RuntimeError:
                get_logger().debug("Could not verify the author of an Azure DevOps review anchor")
        if not matches:
            return None

        def anchor_time(comment):
            published = _to_naive_utc(getattr(comment, "published_date", None))
            updated = _to_naive_utc(getattr(comment, "last_updated_date", None))
            return max((value for value in (published, updated) if value is not None),
                       default=_dt.datetime.min)

        latest = max(
            matches,
            key=anchor_time,
        )
        latest.html_url = self.get_comment_url(latest)
        latest.created_at = anchor_time(latest)
        return latest
