"""P2-10 deterministic acceptance-criteria coverage matching (pure)."""

import re


# --- P2-10 ticket-aware validation: AC traceability -------------------------
# Deterministic keyword-overlap matching between each linked-issue acceptance
# criterion and the changed file paths + published finding texts. No model
# call; UNCOVERED is informational, never a defect.
_AC_TRACE_MAX_ITEMS = 10
_AC_TRACE_THRESHOLD = 0.3
_AC_TRACE_TOKEN_RE = re.compile(r"[a-z0-9]+")
_AC_TRACE_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "of", "to", "in", "for", "on", "with", "is",
    "are", "be", "been", "being", "by", "as", "at", "from", "that", "this",
    "it", "its", "when", "if", "not", "no", "should", "must", "can", "could",
    "will", "would", "has", "have", "had", "via", "per", "all", "any", "each",
    "into", "than", "then", "them", "they", "their", "there", "which", "who",
    "what", "how", "do", "does", "did", "done", "shall", "may", "might", "we",
    "you", "he", "she", "i", "also", "only", "just", "about", "after",
    "before", "during", "over", "under", "again", "once", "here", "where",
    "why", "because", "while", "until", "both", "more", "most", "other",
    "some", "such", "own", "same", "so", "too", "very", "user", "users",
})


def _ac_trace_tokens(text: str) -> set:
    return {
        t for t in _AC_TRACE_TOKEN_RE.findall((text or "").lower())
        if t not in _AC_TRACE_STOPWORDS and len(t) > 1
    }


def _ac_trace_score(ac_tokens: set, doc_tokens: set) -> float:
    """Token-containment score: fraction of AC tokens present in the document."""
    if not ac_tokens or not doc_tokens:
        return 0.0
    return len(ac_tokens & doc_tokens) / len(ac_tokens)


def _ac_trace_table_cell(text: str, limit: int = 160) -> str:
    cell = re.sub(r"\s+", " ", str(text or "")).strip().replace("|", "\\|")
    return cell[:limit]


def _ac_traceability_markdown(ac_items, file_paths, findings,
                              max_items: int = _AC_TRACE_MAX_ITEMS) -> str:
    """Render the deterministic AC-coverage table; "" when nothing to show."""
    items = [
        it for it in (ac_items or [])
        if isinstance(it, dict) and str(it.get("ac") or "").strip()
    ][:max_items]
    if not items:
        return ""

    docs: list[tuple[str, set]] = []
    for path in file_paths or []:
        path = str(path or "").strip()
        if path:
            docs.append((f"`{_ac_trace_table_cell(path, 120)}`", _ac_trace_tokens(path)))
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        label = str(
            finding.get("issue_header") or finding.get("relevant_file") or "finding"
        ).strip() or "finding"
        text = " ".join(str(finding.get(k) or "") for k in (
            "issue_header", "issue_content", "relevant_file"))
        docs.append((_ac_trace_table_cell(label, 80), _ac_trace_tokens(text)))

    rows = []
    for item in items:
        ac_text = _ac_trace_table_cell(item["ac"])
        issue_num = item.get("issue")
        prefix = f"Issue #{issue_num}: " if issue_num else ""
        ac_tokens = _ac_trace_tokens(str(item["ac"]))
        best_label, best_score = "", 0.0
        for label, doc_tokens in docs:
            score = _ac_trace_score(ac_tokens, doc_tokens)
            if score > best_score:
                best_label, best_score = label, score
        if best_score >= _AC_TRACE_THRESHOLD and best_label:
            rows.append(f"| {prefix}{ac_text} | COVERED | {best_label} |")
        else:
            rows.append(f"| {prefix}{ac_text} | UNCOVERED | — |")

    return (
        "\n\n<hr>\n\n## Acceptance Criteria Traceability\n\n"
        "| AC item | Status | Evidence |\n| --- | --- | --- |\n"
        + "\n".join(rows)
    )
