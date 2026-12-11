"""Shared module-level helpers, exceptions, and adapters for the GitLab provider mixins."""

import re
import time
from datetime import UTC, datetime
from types import SimpleNamespace

from gitlab import GitlabUpdateError

from pr_agent.algo.git_patch_processing import split_diff_lines
from pr_agent.algo.inline_comment_dedup import is_agent_inline_comment

from ..git_provider import IncompleteProviderPullRequestFilesError


class DiffNotFoundError(Exception):
    """Raised when the diff for a merge request cannot be found."""
    pass

class IncompleteGitLabDiffError(DiffNotFoundError, IncompleteProviderPullRequestFilesError):
    """Represent an incomplete GitLab merge-request diff response."""

    notice = (
        "## PR-Agent command was not run\n\n"
        "GitLab returned an incomplete or inconsistent merge-request diff, so PR-Agent stopped "
        "instead of analyzing only part of it.\n\n"
        "Retry the command in a few minutes. If the problem persists, check the merge request diff in GitLab or "
        "split an unusually large merge request into smaller ones."
    )
    notice_marker = "<!-- pr-agent:gitlab-incomplete-diff -->"

class GitLabDiffNotReadyError(IncompleteGitLabDiffError):
    """GitLab is still generating the diff; a later attempt may succeed."""

# A large merge request can still be generating its diff when PR-Agent first asks for it:
# changes_count is empty, or diff refs lag behind the pages. Those transient states are
# retried with this bounded backoff before giving up; a capped "1000+" count, inconsistent
# counts and mid-collection metadata movement fail immediately.
_DIFF_READY_RETRY_DELAYS = (2, 5, 10)
_diff_ready_sleep = time.sleep

def _is_stale_file_update_error(error: GitlabUpdateError) -> bool:
    message = str(getattr(error, "error_message", error)).lower()
    return getattr(error, "response_code", None) == 400 and "changed since you started editing" in message

def _parse_gitlab_iso_datetime(value) -> datetime | None:
    """Parse a GitLab ISO 8601 datetime string into a naive UTC datetime.

    GitLab returns timestamps with timezone info (e.g. "2024-01-15T14:30:00.000+02:00").
    We normalise to naive UTC so they can be compared with PyGithub-style naive datetimes
    used in the shared incremental-review code path.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(UTC).replace(tzinfo=None)
        return value
    if not isinstance(value, str):
        return None
    try:
        s = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(UTC).replace(tzinfo=None)
        return dt
    except (ValueError, AttributeError):
        return None

def _removed_lines_from_patch(patch: str) -> set:
    """Line numbers in the base file that a unified-diff patch removes."""
    removed = set()
    base_line = None
    for raw in split_diff_lines(patch or ""):
        match = re.match(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", raw)
        if match:
            base_line = int(match.group(1))
            continue
        if base_line is None:
            continue  # ---/+++ file headers arrive before the first hunk
        if raw.startswith("\\"):
            continue  # "\ No newline at end of file" metadata is not a file line
        if raw.startswith("-"):
            removed.add(base_line)
            base_line += 1
        elif not raw.startswith("+"):
            base_line += 1
    return removed

def _eligible_own_inline_thread(discussion, own_user_id: int):
    """Position dict of a bot-owned, open, resolvable text thread, else None."""
    notes = discussion.attributes.get('notes') or []
    if not notes or not isinstance(notes[0], dict):
        return None
    opener = notes[0]
    if opener.get('resolved') or opener.get('resolvable') is False:
        return None
    position = opener.get('position')
    if not isinstance(position, dict) or position.get('position_type') != 'text':
        return None
    if not is_agent_inline_comment(opener.get('body')):
        return None
    for note in notes:
        if not isinstance(note, dict):
            return None
        if note.get('system'):
            continue
        author = note.get('author')
        author_id = author.get('id') if isinstance(author, dict) else None
        if author_id != own_user_id:
            return None
    return position

def _suggestion_thread_location(position: dict) -> tuple:
    """Return (path, start, end) of an inline note, or (None, None, None) when it is not anchored to a line.

    Use the multi-line `line_range` when GitLab reports one, else the single anchored line. Prefer new-file
    coordinates over old-file ones and pick the path from the same side, so renamed files map correctly.
    """
    line_range = position.get('line_range') if isinstance(position.get('line_range'), dict) else {}
    for side, path_key in (('new_line', 'new_path'), ('old_line', 'old_path')):
        edges = []
        for key in ('start', 'end'):
            edge = line_range.get(key) if isinstance(line_range.get(key), dict) else {}
            edges.append(edge.get(side))
        start, end = edges
        if isinstance(start, int) and isinstance(end, int):
            return position.get(path_key), min(start, end), max(start, end)
    for side, path_key in (('new_line', 'new_path'), ('old_line', 'old_path')):
        line = position.get(side)
        if isinstance(line, int):
            return position.get(path_key), line, line
    return None, None, None

def _flagged_line_removed(position: dict, removed_lines: dict) -> bool:
    # The compare base is the comment's head sha, so base coordinates are the
    # comment-time coordinates: a flagged line resolves only when that exact
    # line was removed/replaced. Lines merely shifted by insertions stay open.
    # Deletion-anchored comments carry only old_line - a coordinate in the MR
    # base, not the comment's head - so they cannot be checked and stay open.
    if position.get('new_line') is None:
        return False
    path = position.get('new_path')
    if not path:
        return False
    return position['new_line'] in (removed_lines.get(path) or set())

def _is_outdated_own_inline_thread(discussion, own_user_id: int, current_head_sha: str) -> bool:
    notes = discussion.attributes.get('notes') or []
    if not notes or not isinstance(notes[0], dict):
        return False
    opener = notes[0]
    if opener.get('resolved') or opener.get('resolvable') is False:
        return False
    position = opener.get('position')
    if not isinstance(position, dict) or position.get('position_type') != 'text':
        return False
    if position.get('new_line') is None and position.get('old_line') is None:
        return False
    recorded_head_sha = position.get('head_sha')
    if not recorded_head_sha or recorded_head_sha == current_head_sha:
        return False
    if not is_agent_inline_comment(opener.get('body')):
        return False
    for note in notes:
        if not isinstance(note, dict):
            return False
        if note.get('system'):
            continue
        author = note.get('author')
        author_id = author.get('id') if isinstance(author, dict) else None
        if author_id != own_user_id:
            return False
    return True

class _GitLabIncrementalCommit:
    """Adapter exposing a GitLab ProjectCommit with the attribute shape PyGithub Commit objects use.

    Shared incremental-review code reads `.sha` and `.commit.author.date`; we mimic that surface
    so the provider can plug into `IncrementalPR.first_new_commit_sha` and the threshold checks
    in `_can_run_incremental_review` without further branching.
    """

    def __init__(self, gl_commit):
        self._gl_commit = gl_commit
        self.sha = getattr(gl_commit, 'id', None)
        date = _parse_gitlab_iso_datetime(
            getattr(gl_commit, 'committed_date', None)
            or getattr(gl_commit, 'authored_date', None)
            or getattr(gl_commit, 'created_at', None)
        )
        self.commit = SimpleNamespace(author=SimpleNamespace(date=date))

class _GitLabIncrementalNote:
    """Adapter exposing a GitLab note (issue comment) with attributes the reviewer expects.

    The reviewer reads `.created_at` (datetime) and `.html_url` from `previous_review`;
    the incremental timeline anchors on `.anchor_time`.

    `anchor_time` is the max of `created_at`/`updated_at`: persistent comments (the
    `## PR Code Suggestions ✨` summary in the default `/improve` config, or the
    `## PR Reviewer Guide` note for full `/review`) are edited in place on re-runs, so
    their `created_at` stays frozen at the first run and only `updated_at` tracks the
    latest pass. Anchoring on `created_at` alone would make the "since last run" window
    grow from the very first run instead.
    """

    def __init__(self, note, mr_web_url: str | None = None):
        self._note = note
        self.id = getattr(note, 'id', None)
        self.body = getattr(note, 'body', '') or ''
        self.created_at = _parse_gitlab_iso_datetime(getattr(note, 'created_at', None))
        self.updated_at = _parse_gitlab_iso_datetime(getattr(note, 'updated_at', None))
        candidates = [t for t in (self.created_at, self.updated_at) if t is not None]
        self.anchor_time = max(candidates) if candidates else None
        self.html_url = f"{mr_web_url}#note_{self.id}" if mr_web_url else ""

# GitLab project access levels: No access = 0, Minimal Access = 5, Guest = 10,
# Reporter = 20, Developer = 30, Maintainer = 40, Owner = 50. Reading a private or
# internal project's repository source requires at least Reporter-level access.
_GITLAB_ACCESS_LEVEL_REPORTER = 20
