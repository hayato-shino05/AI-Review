"""Pure helpers for the ``/checks`` slash command (Qodo-parity CI feedback).

Summarizes GitHub check runs (and commit statuses as fallback) into a compact
failure list and renders the PR comment. No I/O here — the server fetches the
raw payloads via the provider and passes them in.
"""

CHECKS_MARKER_PREFIX = "shino-checks"
CHECKS_ERROR_MARKER_PREFIX = "shino-checks-error"

MAX_CHECKS = 10
MAX_SUMMARY_CHARS = 200

# Conclusions that mean the check needs attention. success/skipped/neutral/
# stale-pass variants are treated as non-failures.
FAILURE_CONCLUSIONS = frozenset({
    "failure", "timed_out", "action_required", "cancelled", "startup_failure",
})
FAILURE_STATES = frozenset({"failure", "error"})
PENDING_STATES = frozenset({"pending", "expected"})


def checks_marker(head_sha: str) -> str:
    return f"<!-- {CHECKS_MARKER_PREFIX}:{head_sha} -->"


def checks_error_marker(head_sha: str) -> str:
    return f"<!-- {CHECKS_ERROR_MARKER_PREFIX}:{head_sha} -->"


def _clip(text, limit: int = MAX_SUMMARY_CHARS) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _check_run_entry(run: dict) -> dict:
    output = run.get("output") or {}
    summary = output.get("summary") or output.get("title") or output.get("text") or ""
    return {
        "name": str(run.get("name") or "check"),
        "conclusion": str(run.get("conclusion") or run.get("status") or ""),
        "url": str(run.get("details_url") or ""),
        "summary": _clip(summary),
    }


def _status_entry(status: dict) -> dict:
    return {
        "name": str(status.get("context") or "status"),
        "conclusion": str(status.get("state") or ""),
        "url": str(status.get("target_url") or ""),
        "summary": _clip(status.get("description") or ""),
    }


def summarize_check_runs(check_runs: list | None,
                         commit_statuses: list | None = None) -> dict:
    """Reduce raw check-run/status payloads to a failure summary.

    ``check_runs`` entries are GitHub check-run objects; ``commit_statuses``
    are the legacy commit-status objects used when no check runs exist.
    Returns ``{"failures": [...], "pending": [...], "passed": int,
    "total": int}`` with each entry capped for comment rendering.
    """
    failures: list[dict] = []
    pending: list[dict] = []
    passed = 0
    total = 0

    runs = [r for r in (check_runs or []) if isinstance(r, dict)]
    statuses = [s for s in (commit_statuses or []) if isinstance(s, dict)]

    if runs:
        for run in runs:
            total += 1
            status = str(run.get("status") or "")
            conclusion = str(run.get("conclusion") or "")
            if status != "completed":
                pending.append(_check_run_entry(run))
            elif conclusion.lower() in FAILURE_CONCLUSIONS:
                failures.append(_check_run_entry(run))
            else:
                passed += 1
    elif statuses:
        for status in statuses:
            total += 1
            state = str(status.get("state") or "").lower()
            if state in PENDING_STATES:
                pending.append(_status_entry(status))
            elif state in FAILURE_STATES:
                failures.append(_status_entry(status))
            else:
                passed += 1

    failures = failures[:MAX_CHECKS]
    pending = pending[:MAX_CHECKS]
    return {"failures": failures, "pending": pending,
            "passed": passed, "total": total}


def format_checks_comment(summary: dict, head_sha: str, repo: str = "") -> str:
    """Render the ``/checks`` PR comment for a summary dict."""
    lines = [checks_marker(head_sha), ""]
    repo_part = f" for `{repo}`" if repo else ""
    failures = summary.get("failures") or []
    pending = summary.get("pending") or []
    passed = summary.get("passed", 0)
    total = summary.get("total", 0)

    if not total:
        lines.append("No check runs or commit statuses found"
                     f"{repo_part} for the current head commit.")
    elif not failures and not pending:
        lines.append(f"All {total} check{'s' if total != 1 else ''} are passing"
                     f"{repo_part}.")
    else:
        if failures:
            lines.append(f"**{len(failures)} failed check{'s' if len(failures) != 1 else ''}**"
                         f"{repo_part} (head `{head_sha[:7]}`):")
            lines.append("")
            for entry in failures:
                line = f"- **{entry['name']}** — `{entry['conclusion']}`"
                if entry.get("url"):
                    line += f" — {entry['url']}"
                lines.append(line)
                if entry.get("summary"):
                    lines.append(f"  > {_clip(entry['summary'], 160)}")
            lines.append("")
        if pending:
            names = ", ".join(f"`{p['name']}`" for p in pending[:MAX_CHECKS])
            lines.append(f"Still running: {names}")
            lines.append("")
        if passed:
            lines.append(f"{passed} check{'s' if passed != 1 else ''} passing.")
            lines.append("")
    lines.append("Re-run with `/checks` after pushing fixes.")
    return "\n".join(lines)


def format_checks_error_comment(head_sha: str) -> str:
    return "\n".join([
        checks_error_marker(head_sha),
        "",
        "Could not fetch check runs for this PR "
        "(missing `checks:read` permission or the Checks API is unavailable).",
    ])
