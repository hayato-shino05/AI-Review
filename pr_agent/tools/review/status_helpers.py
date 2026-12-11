"""Review status/failure helpers: failure comment allowlist, commit-status
descriptions and the outdated-rate metric. Symbols patched on the
``pr_reviewer`` namespace resolve at call time via ``_pr()``."""

import os

from pr_agent.algo.diff_redaction import redact_secrets
from pr_agent.algo.severity import classify_issue_severity


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


REVIEW_PROGRESS_COMMENT = "Preparing review..."
# publishInProgressComment (Qodo publish_in_progress_comment): the temporary
# comment auto-triggered reviews post when the repo opts in; removed in run()'s
# finally like the manual-command progress comment above.
IN_PROGRESS_REVIEW_COMMENT = "🔍 shino-review is reviewing this PR…"

_REVIEW_FAILURE_REASONS = (
    (
        ("credit balance is too low", "insufficient credits", "insufficient balance", "insufficient_quota"),
        "The model provider rejected the request because the API account has insufficient credits. "
        "Add credits, then retry the command.",
    ),
    (
        ("authenticationerror", "authentication error", "invalid api key", "invalid x-api-key"),
        "PR-Agent could not authenticate with the model provider. Check the configured API credentials, then retry.",
    ),
    (
        ("ratelimiterror", "rate limit", "too many requests"),
        "The model provider rate-limited the request. Wait for the limit to reset, then retry.",
    ),
    (
        ("apitimeouterror", "timeout error", "timed out"),
        "The model provider timed out before completing the review. Retry the command or adjust the provider timeout.",
    ),
    (
        ("context_length_exceeded", "maximum context length", "input is too long", "too many tokens"),
        "The pull request exceeded the selected model's context limit. Retry with a larger-context model or an "
        "incremental review.",
    ),
    (
        ("apiconnectionerror", "connection error"),
        "PR-Agent could not reach the model provider. Check provider availability and network access, then retry.",
    ),
    (
        ("failed to generate prediction with any model",),
        "Every configured model attempt failed. Check the PR-Agent service logs for the provider error, then retry.",
    ),
)
_UNKNOWN_REVIEW_FAILURE_REASON = (
    "PR-Agent encountered an unexpected internal error. Check the PR-Agent service logs for details."
)


def _review_ensemble_passes() -> int:
    """Opt-in ensemble size from ``SHINO_REVIEW_PASSES`` (default 1 = unchanged)."""
    try:
        return max(1, int(os.environ.get("SHINO_REVIEW_PASSES", "1")))
    except (TypeError, ValueError):
        return 1


def _exception_chain_text(error: Exception) -> str:
    """Return exception types and messages for classification without publishing them."""
    parts = []
    current = error
    seen = set()
    while current is not None and id(current) not in seen and len(parts) < 8:
        seen.add(id(current))
        try:
            message = str(current)
        except Exception:
            message = ""
        parts.append(f"{type(current).__name__}: {message}")
        current = current.__cause__ or current.__context__
    return "\n".join(parts).casefold()


def _as_bool(value) -> bool:
    """Interpret configured boolean values without treating non-empty strings as true."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().casefold() in ("1", "true", "yes", "on")
    return False


def _review_include_line_numbers() -> bool:
    """``pr_reviewer.include_line_numbers`` (default on): line numbers in the
    review prompt's diff-hunk format. Accepts string booleans from env overrides."""
    value = _pr().get_settings().pr_reviewer.get("include_line_numbers", True)
    if isinstance(value, str):
        return _as_bool(value)
    return bool(value)


def _redact_prompt_text(value):
    """Redact secret-shaped content in untrusted prompt variables.

    PR titles, descriptions, commit messages and prior findings are all
    attacker-influenceable text bound for an external model; non-string values
    (None, lists) pass through untouched.
    """
    return redact_secrets(value) if isinstance(value, str) else value


def _review_failure_comment(error: Exception) -> str:
    """Build an optional deterministic failure explanation from an allowlist of safe messages."""
    if not _as_bool(_pr().get_settings().pr_reviewer.get("publish_error_details", False)):
        return "Failed to review PR"

    error_text = _exception_chain_text(error)
    reason = _UNKNOWN_REVIEW_FAILURE_REASON
    for patterns, candidate in _REVIEW_FAILURE_REASONS:
        if any(pattern in error_text for pattern in patterns):
            reason = candidate
            break
    return f"Failed to review PR\n\n**Reason:** {reason}"


# Commit-status context for the review outcome (P1-4); posted on the PR head
# SHA through the provider's Statuses API when pr_reviewer.review_status_check_enabled.
_REVIEW_STATUS_CONTEXT = "ai-review/shino"


def _review_status_findings_summary(issues) -> tuple[int, int]:
    """Return ``(total, p0_or_p1)`` counts for the status description."""
    if not isinstance(issues, list):
        return 0, 0
    total = 0
    blocking = 0
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        total += 1
        severity = classify_issue_severity(
            str(issue.get("issue_header") or ""),
            str(issue.get("issue_content") or issue.get("issue_body") or ""),
        )
        if severity.p_code in ("P0", "P1"):
            blocking += 1
    return total, blocking


def _review_status_description(total: int, blocking: int) -> str:
    if total == 0:
        return "No findings"
    if blocking:
        return f"{total} findings ({blocking} P0/P1)"
    return f"{total} findings"


def compute_outdated_rate(state) -> tuple[float, int, int] | None:
    """Fraction of tracked findings currently RESOLVED in the review state (P1-7).

    Returns ``(rate, resolved, total)`` or None when there is no usable state.
    """
    findings = state.get("findings") if isinstance(state, dict) else None
    if not isinstance(findings, list) or not findings:
        return None
    resolved = sum(
        1 for finding in findings
        if isinstance(finding, dict) and finding.get("state") == "RESOLVED"
    )
    return resolved / len(findings), resolved, len(findings)
