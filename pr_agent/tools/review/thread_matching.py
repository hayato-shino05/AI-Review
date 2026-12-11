"""Best-effort matching between review threads and resolved findings."""

import re


# Inline key-issue comments embed this marker (see _publish_key_issues_as_inline_comments)
# so a later run can resolve the exact thread a RESOLVED finding was posted in.
_FINDING_THREAD_MARKER_RE = re.compile(r"pr-agent-finding:\s*([0-9a-fA-F]{12})")


def _finding_header_text(body: str) -> str:
    match = re.match(r"\*\*(?P<header>[^*\n]+)\*\*", body or "")
    return match.group("header").strip() if match else ""


def _thread_matches_finding(thread, finding) -> bool:
    """Best-effort match between a review-thread root comment and a resolved finding.

    Exact ``pr-agent-finding`` marker first; a marker for a *different* id
    disqualifies the thread outright. Threads without any marker fall back to
    requiring the same file, the same ``**header**`` line, and overlapping
    line ranges (small drift tolerated). A finding without line info falls
    back to file+header.
    """
    body = thread.get("body") or ""
    finding_id = finding.get("finding_id")
    marker_ids = [m.lower() for m in _FINDING_THREAD_MARKER_RE.findall(body)]
    if finding_id and str(finding_id).lower() in marker_ids:
        return True
    if marker_ids:
        # The thread is stamped for a different finding; falling through to
        # the path+header heuristic could resolve it against the wrong
        # still-open finding when headers are generic.
        return False
    path = str(finding.get("path") or "").strip().lstrip("/")
    thread_path = str(thread.get("path") or "").strip().lstrip("/")
    if not path or path != thread_path:
        return False
    header = _finding_header_text(finding.get("body") or "")
    if not header or f"**{header}**" not in body:
        return False
    start, end = finding.get("line_start"), finding.get("line_end")
    t_start, t_end = thread.get("start_line"), thread.get("end_line")
    if all(isinstance(v, int) for v in (start, end, t_start, t_end)):
        return not (end < t_start - 3 or start > t_end + 3)
    return True
