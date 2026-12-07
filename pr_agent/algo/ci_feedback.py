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


# ---------------------------------------------------------------------------
# preMergeChecks (.shino-review.json) — deterministic post-review check gate
# ---------------------------------------------------------------------------

PRE_MERGE_BLOCK_HEADER = "### ⚠️ Pre-merge checks"
# Configured check names are repo-trusted but still clipped before rendering.
PRE_MERGE_CHECK_NAME_MAX = 100
# Whole warning block stays under ~1.5KB so it cannot flood the summary.
PRE_MERGE_BLOCK_MAX_CHARS = 1536
# Detail suffix (details_url / conclusion / target_url) is clipped too.
_PRE_MERGE_DETAIL_MAX = 200


def match_pre_merge_checks(names, check_runs=None, statuses=None) -> list[dict]:
    """Classify each configured check name against the PR's CI payload.

    ``names`` are the repo-config ``preMergeChecks`` entries; ``check_runs``
    and ``statuses`` are the raw payloads from ``provider.get_pr_check_runs()``.
    Matching is exact and case-insensitive against ``check_runs[].name`` first,
    then commit-status ``context``. Each result is
    ``{"name", "state", "detail"}`` with state one of ``"passing"``,
    ``"failing"`` or ``"not reported"``: a missing check is "not reported", a
    failure conclusion/state is "failing", everything else "passing".
    """
    runs_by_name: dict[str, dict] = {}
    for run in check_runs or []:
        if not isinstance(run, dict):
            continue
        key = str(run.get("name") or "").strip().lower()
        if key and key not in runs_by_name:
            runs_by_name[key] = run
    statuses_by_name: dict[str, dict] = {}
    for status in statuses or []:
        if not isinstance(status, dict):
            continue
        key = str(status.get("context") or "").strip().lower()
        if key and key not in statuses_by_name:
            statuses_by_name[key] = status

    results = []
    for raw in names or []:
        name = str(raw or "").strip()
        if not name:
            continue
        key = name.lower()
        run = runs_by_name.get(key)
        status = statuses_by_name.get(key)
        if run is not None:
            conclusion = str(run.get("conclusion") or "")
            detail = str(run.get("details_url") or conclusion or "")
            if conclusion.lower() in FAILURE_CONCLUSIONS:
                results.append({"name": name, "state": "failing",
                                "detail": _clip(detail, _PRE_MERGE_DETAIL_MAX)})
            else:
                results.append({"name": name, "state": "passing", "detail": ""})
        elif status is not None:
            state = str(status.get("state") or "").lower()
            detail = str(status.get("target_url")
                          or status.get("description") or "")
            if state in FAILURE_STATES:
                results.append({"name": name, "state": "failing",
                                "detail": _clip(detail, _PRE_MERGE_DETAIL_MAX)})
            else:
                results.append({"name": name, "state": "passing", "detail": ""})
        else:
            results.append({"name": name, "state": "not reported", "detail": ""})
    return results


def format_pre_merge_block(results, max_chars: int = PRE_MERGE_BLOCK_MAX_CHARS) -> str:
    """Render the ``### ⚠️ Pre-merge checks`` summary block, or "".

    Only non-passing checks produce bullets; when every configured check
    passes (or none were configured) the block is empty so the caller can
    append unconditionally. The block is capped at ``max_chars`` by dropping
    trailing bullets.
    """
    problems = [r for r in (results or [])
                if isinstance(r, dict) and r.get("state") != "passing"]
    if not problems:
        return ""
    bullets = []
    for r in problems:
        name = str(r.get("name") or "")[:PRE_MERGE_CHECK_NAME_MAX]
        if r.get("state") == "failing":
            detail = str(r.get("detail") or "").strip()
            bullets.append(f"- {name}: failing — {detail}" if detail
                           else f"- {name}: failing")
        else:
            bullets.append(f"- {name}: not reported")
    lines = [PRE_MERGE_BLOCK_HEADER]
    for bullet in bullets:
        if len("\n".join(lines + [bullet])) > max_chars:
            break
        lines.append(bullet)
    if len(lines) == 1:
        # Even the header plus one clipped bullet can exceed a tiny budget;
        # emit a minimal block rather than nothing at all.
        lines.append("- …")
    return "\n".join(lines)
