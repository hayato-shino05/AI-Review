"""Qodo-parity v2 ranking/capping helpers: severity ranks, summary caps,
merge-risk and review-effort labels, context-sources footer. Pure."""

from pr_agent.algo.severity import classify_issue_severity

from pr_agent.tools.review.commit_suggestions import _is_fence_only_line


# --- Qodo-parity v2: comment routing, context footer, risk hints ------------
# Severity rank for commentRouting.inlineMinSeverity and the summary cap:
# lower is more severe; unclassifiable findings count as P2.
_SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
# Summary findings list cap when a repo opts into commentRouting without an
# explicit maxSummaryFindings (0 in the config disables the cap entirely).
_DEFAULT_SUMMARY_FINDINGS_CAP = 10
# "large diff" factor thresholds for the merge-readiness hint; chunked
# reviews count as large regardless of the file/hunk counts.
_LARGE_DIFF_MIN_FILES = 20
_LARGE_DIFF_MIN_HUNKS = 100
_MERGE_RISK_FACTOR_LIMIT = 3
# mergeRiskLabels (Qodo pr_risk publish_labels): exactly one "merge-risk:*"
# label is kept on the PR, banded by the merge-readiness score.
MERGE_RISK_LABEL_PREFIX = "merge-risk:"
# reviewEffortLabels: exactly one "review-effort:*" label is kept on the PR,
# banded by the autoEffort PR-size preset (fast->lite, deep->comprehensive,
# standard/unknown->moderate).
REVIEW_EFFORT_LABEL_PREFIX = "review-effort:"
_EFFORT_BAND_BY_PRESET = {"fast": "lite", "deep": "comprehensive"}
# Command tokens whose successful runs count as review history for
# notifyOnReReview / showPreviousReviews ("answer" reuses the reviewer but
# does not re-review the diff).
_REVIEW_HISTORY_COMMANDS = frozenset({"review", "review_pr", "auto_review"})
# Canonical display order for the context-sources footer line.
_CONTEXT_SOURCE_ORDER = (
    "repo knowledge", "repo instructions", "team learnings",
    "static triage", "repo rules", "cross-file context", "delta review",
)


def _issue_severity_rank(issue) -> int:
    """P0-P3 rank (0 = highest) for routing decisions; P2 when unclassifiable."""
    if not isinstance(issue, dict):
        return _SEVERITY_RANK["P2"]
    try:
        header = str(issue.get("issue_header") or "")
        content = str(issue.get("issue_content") or issue.get("body") or "")
        return _SEVERITY_RANK.get(classify_issue_severity(header, content).p_code,
                                  _SEVERITY_RANK["P2"])
    except Exception:
        return _SEVERITY_RANK["P2"]


def _issue_meets_inline_floor(issue, floor) -> bool:
    """True when the finding is at or above the inlineMinSeverity floor.

    An absent/invalid floor admits everything (current all-or-nothing
    behaviour); a valid P0-P3 floor admits ranks <= the floor's rank.
    """
    floor_rank = _SEVERITY_RANK.get(str(floor or "").strip().upper())
    if floor_rank is None:
        return True
    return _issue_severity_rank(issue) <= floor_rank


def _summary_findings_cap(repo_cfg) -> int | None:
    """Display cap for the summary findings list; None = render all.

    Applies only when the repo opted into ``commentRouting``; an explicit
    ``maxSummaryFindings: 0`` disables the cap, an absent key defaults to
    ``_DEFAULT_SUMMARY_FINDINGS_CAP``.
    """
    routing = (repo_cfg or {}).get("commentRouting")
    if not isinstance(routing, dict):
        return None
    value = routing.get("maxSummaryFindings")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    return _DEFAULT_SUMMARY_FINDINGS_CAP


def _top_findings_by_severity(issues: list, cap: int) -> tuple[list, int]:
    """Split ``issues`` into (top-``cap`` by severity, dropped count).

    Selection is severity-first but the kept list preserves the original
    ordering, so the summary reads exactly like an untruncated one.
    """
    if cap <= 0 or len(issues) <= cap:
        return list(issues), 0
    ranked = sorted(enumerate(issues),
                    key=lambda item: (_issue_severity_rank(item[1]), item[0]))
    keep = {index for index, _issue in ranked[:cap]}
    kept = [issue for index, issue in enumerate(issues) if index in keep]
    return kept, len(issues) - cap


def _merge_risk_factor_hints(issues, *, num_files=0, num_hunks=0,
                             chunked=False) -> list:
    """Up to ``_MERGE_RISK_FACTOR_LIMIT`` deterministic tokens explaining a
    sub-4.0 merge-readiness score: P0/P1 finding counts, large diff, security.
    """
    p0 = p1 = 0
    has_security = False
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        header = str(issue.get("issue_header") or "")
        content = str(issue.get("issue_content") or issue.get("body") or "")
        try:
            severity = classify_issue_severity(header, content)
        except Exception:
            continue
        if severity.p_code == "P0":
            p0 += 1
        elif severity.p_code == "P1":
            p1 += 1
        if severity.is_security:
            has_security = True
    factors = []
    if p0:
        factors.append(f"{p0}×P0")
    if p1:
        factors.append(f"{p1}×P1")
    if (chunked or (num_files or 0) >= _LARGE_DIFF_MIN_FILES
            or (num_hunks or 0) >= _LARGE_DIFF_MIN_HUNKS):
        factors.append("large diff")
    if has_security:
        factors.append("security")
    return factors[:_MERGE_RISK_FACTOR_LIMIT]


_SCORE_VERDICT_LABELS = {
    "approve": "Approve",
    "approve_comments": "Approve with comments",
    "changes_suggested": "Changes suggested",
    "request_changes": "Request changes",
}


def _p0_finding_count(issues) -> int:
    """Count P0 findings for the score-verdict band; 0 on any failure."""
    count = 0
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        try:
            severity = classify_issue_severity(
                str(issue.get("issue_header") or ""),
                str(issue.get("issue_content") or issue.get("body") or ""))
            if severity.p_code == "P0":
                count += 1
        except Exception:
            continue
    return count


def merge_risk_label_for_score(score) -> str:
    """``merge-risk:*`` label for a 0-5 merge-readiness score; "" when invalid.

    Bands (Qodo ``pr_risk.publish_labels``): >=4 low, >=3 medium, else high.
    """
    if isinstance(score, bool):
        return ""
    try:
        value = float(score)
    except (TypeError, ValueError):
        return ""
    if not 0.0 <= value <= 5.0:
        return ""
    if value >= 4.0:
        return f"{MERGE_RISK_LABEL_PREFIX} low"
    if value >= 3.0:
        return f"{MERGE_RISK_LABEL_PREFIX} medium"
    return f"{MERGE_RISK_LABEL_PREFIX} high"


def review_effort_label_for_preset(preset) -> str:
    """``review-effort:*`` label for an ``auto_effort_preset`` result.

    ``fast`` -> ``lite``, ``deep`` -> ``comprehensive``, anything else
    (``standard`` or unrecognized) -> ``moderate`` so an unclassifiable PR
    size never claims a lighter or heavier review than ran.
    """
    band = _EFFORT_BAND_BY_PRESET.get(
        str(preset or "").strip().lower(), "moderate")
    return f"{REVIEW_EFFORT_LABEL_PREFIX} {band}"


def _finding_section_enabled(repo_cfg, key: str) -> bool:
    """``findingSections`` toggle for one inline-finding section.

    Absent config or absent key renders the section (all defaults on); only
    an explicit ``false`` strips it.
    """
    sections = (repo_cfg or {}).get("findingSections")
    if not isinstance(sections, dict):
        return True
    return sections.get(key) is not False


def _strip_fenced_code_blocks(text: str) -> str:
    """Remove fenced code blocks (``` ... ```) from finding text.

    Backs the ``findingSections.code`` toggle: prose outside fences is kept
    verbatim; an unclosed fence drops through end of text, matching the
    committable-suggestion scanner's convention.
    """
    out = []
    in_fence = False
    fence_len = 0
    for line in str(text or "").splitlines(keepends=True):
        if not in_fence:
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = True
                fence_len = len(stripped) - len(stripped.lstrip("`"))
                continue
            out.append(line)
        elif _is_fence_only_line(line, fence_len):
            in_fence = False
    return "".join(out)


def _format_context_sources(sources) -> str:
    """One-line ``<sub>Context: ...</sub>`` footer for feeds that contributed.

    ``sources`` maps a feed label to an optional detail (e.g. a count);
    labels render as ``name`` or ``name (detail)``. "" when nothing beyond
    the diff was used.
    """
    if not isinstance(sources, dict) or not sources:
        return ""
    ordered = [label for label in _CONTEXT_SOURCE_ORDER if label in sources]
    ordered += [label for label in sources if label not in _CONTEXT_SOURCE_ORDER]
    parts = [
        f"{label} ({sources[label]})" if sources[label] else label
        for label in ordered
    ]
    return f"<sub>Context: {', '.join(parts)}</sub>" if parts else ""
