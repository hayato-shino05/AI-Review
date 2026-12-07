"""Unit tests for the Qodo-parity v2 helpers in pr_reviewer + the resolved
findings section in review_finding_state.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/qodo_parity_test.py -v

Pure functions only — no network, no LLM, no mocks.
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.review_finding_state import (  # noqa: E402
    _render_resolved_section,
    append_review_state,
)
from pr_agent.tools.pr_reviewer import (  # noqa: E402
    _format_context_sources,
    _issue_meets_inline_floor,
    _issue_severity_rank,
    _merge_risk_factor_hints,
    _summary_findings_cap,
    _top_findings_by_severity,
)


# ---------------------------------------------------------------------------
# severity rank / inlineMinSeverity floor
# ---------------------------------------------------------------------------

def _issue(header, content="details here", **kw):
    issue = {"issue_header": header, "issue_content": content,
             "relevant_file": "src/a.py", "start_line": 1, "end_line": 2}
    issue.update(kw)
    return issue


def test_issue_severity_rank_explicit_markers():
    assert _issue_severity_rank(_issue("[P0] Data loss")) == 0
    assert _issue_severity_rank(_issue("P1: race condition")) == 1
    assert _issue_severity_rank(_issue("P3: nit")) == 3
    # Keyword fallback and the P2 default.
    assert _issue_severity_rank(_issue("Crash on empty input")) == 1
    assert _issue_severity_rank(_issue("Possible Issue", "odd behaviour")) == 2
    assert _issue_severity_rank("not a dict") == 2
    assert _issue_severity_rank(None) == 2


def test_issue_meets_inline_floor():
    p0 = _issue("[P0] Data loss")
    p1 = _issue("P1: race condition")
    p2 = _issue("Possible Issue", "odd behaviour")
    p3 = _issue("P3: nit")
    # P1 floor admits P0+P1 only.
    assert _issue_meets_inline_floor(p0, "P1")
    assert _issue_meets_inline_floor(p1, "P1")
    assert not _issue_meets_inline_floor(p2, "P1")
    assert not _issue_meets_inline_floor(p3, "P1")
    # P3 floor admits everything.
    assert all(_issue_meets_inline_floor(i, "P3") for i in (p0, p1, p2, p3))
    # Floor is case-insensitive; absent/invalid floor admits everything.
    assert _issue_meets_inline_floor(p3, "p0") is False
    for floor in (None, "", "bogus", 3):
        assert all(_issue_meets_inline_floor(i, floor) for i in (p0, p1, p2, p3))


# ---------------------------------------------------------------------------
# merge-risk factor hints
# ---------------------------------------------------------------------------

def test_merge_risk_factor_hints_counts_and_size():
    issues = [
        _issue("P1: race condition"),
        _issue("P1: crash"),
        _issue("P3: nit"),
    ]
    factors = _merge_risk_factor_hints(issues, num_files=25)
    assert factors == ["2×P1", "large diff"]


def test_merge_risk_factor_hints_security_and_p0():
    issues = [
        _issue("[P0] Data loss"),
        _issue("Possible Issue", "sql injection in query"),
    ]
    factors = _merge_risk_factor_hints(issues, num_files=2, num_hunks=5)
    assert "1×P0" in factors
    assert "security" in factors
    assert "large diff" not in factors


def test_merge_risk_factor_hints_chunked_and_cap():
    issues = [_issue("P1: a"), _issue("P1: b"),
              _issue("Possible Issue", "sql injection")]
    factors = _merge_risk_factor_hints(issues, chunked=True)
    # p1 count + large diff + security = 3 tokens, cap respected.
    assert len(factors) <= 3
    assert "large diff" in factors
    assert "security" in factors


def test_merge_risk_factor_hints_empty():
    assert _merge_risk_factor_hints([], num_files=3) == []
    assert _merge_risk_factor_hints(None) == []
    assert _merge_risk_factor_hints(["junk", 42]) == []


# ---------------------------------------------------------------------------
# context-sources footer
# ---------------------------------------------------------------------------

def test_format_context_sources_empty():
    assert _format_context_sources({}) == ""
    assert _format_context_sources(None) == ""
    assert _format_context_sources("x") == ""


def test_format_context_sources_order_and_counts():
    line = _format_context_sources({
        "delta review": None,
        "static triage": 5,
        "repo knowledge": None,
        "team learnings": 3,
    })
    # Canonical order, not insertion order; counts render in parentheses.
    assert line == ("<sub>Context: repo knowledge, team learnings (3), "
                    "static triage (5), delta review</sub>")


# ---------------------------------------------------------------------------
# summary findings cap
# ---------------------------------------------------------------------------

def test_summary_findings_cap_gating():
    # No commentRouting -> no cap (unchanged behaviour).
    assert _summary_findings_cap({}) is None
    assert _summary_findings_cap({"commentRouting": "yes"}) is None
    # Routing present without the key -> default cap of 10.
    assert _summary_findings_cap({"commentRouting": {}}) == 10
    assert _summary_findings_cap({"commentRouting": {"maxInlineFindings": 3}}) == 10
    assert _summary_findings_cap({"commentRouting": {"maxSummaryFindings": 4}}) == 4
    # 0 disables the cap.
    assert _summary_findings_cap({"commentRouting": {"maxSummaryFindings": 0}}) is None


def test_top_findings_by_severity_keeps_severe_and_order():
    issues = (
        [_issue("P3: nit a"), _issue("Possible Issue", "odd"),
         _issue("P1: race"), _issue("P3: nit b"), _issue("[P0] Data loss")]
        + [_issue("P3: nit c")] * 7
    )
    kept, dropped = _top_findings_by_severity(issues, 5)
    assert dropped == 7
    assert len(kept) == 5
    # The five most severe findings survive, in their original order.
    assert kept == issues[:5]
    headers = [i["issue_header"] for i in kept]
    assert "[P0] Data loss" in headers and "P1: race" in headers
    # No truncation needed -> everything back, zero dropped.
    kept_all, dropped_all = _top_findings_by_severity(issues, 20)
    assert kept_all == issues and dropped_all == 0


# ---------------------------------------------------------------------------
# resolved-findings section (review_finding_state)
# ---------------------------------------------------------------------------

def _finding(fid, state="RESOLVED", path="src/a.py", body="**Bug**\n\nbad", **kw):
    finding = {"finding_id": fid, "state": state, "path": path,
               "body": body, "line_start": 3, "line_end": 5}
    finding.update(kw)
    return finding


def _state(findings):
    return {"schema_version": 1, "findings": findings, "last_run": {}}


def test_render_resolved_section_basic_and_location():
    section = _render_resolved_section(_state([_finding("r1")]))
    assert "<summary>✅ Resolved findings</summary>" in section
    assert "### src/a.py:3-5" in section
    assert "**Bug**" in section
    assert section.startswith("<details>") and section.endswith("</details>")


def test_render_resolved_section_empty_when_none():
    assert _render_resolved_section(_state([_finding("a1", state="ACTIVE")])) == ""
    assert _render_resolved_section(_state([])) == ""
    assert _render_resolved_section({}) == ""


def test_render_resolved_section_cap_and_overflow():
    findings = [_finding(f"r{i:02d}", resolved_at=f"2024-01-{i:02d}T00:00:00Z")
                for i in range(1, 13)]
    section = _render_resolved_section(_state(findings))
    assert section.count("### src/a.py") == 10
    assert "…and 2 more resolved findings" in section
    # max_items=None renders everything.
    assert "…and" not in _render_resolved_section(_state(findings), max_items=None)


def test_render_resolved_section_extra_findings_dedup():
    state = _state([_finding("r1"), _finding("a1", state="ACTIVE")])
    extras = [
        _finding("d1", state="DISMISSED", path="src/b.py", body="**Nit**\n\nx"),
        _finding("r1", state="DISMISSED"),  # duplicate id -> skipped
        {"finding_id": "bad", "state": "DISMISSED"},  # missing path/body -> skipped
    ]
    section = _render_resolved_section(state, extra_findings=extras)
    assert "### src/b.py" in section
    assert section.count("### src/a.py") == 1  # r1 once, a1 (ACTIVE) never


def test_append_review_state_include_resolved_gate():
    state = _state([_finding("r1")])
    body = "## Review\n\ntext"
    with_section = append_review_state(body, state)
    assert "✅ Resolved findings" in with_section
    assert "pr-agent-review-state:v1" in with_section
    without = append_review_state(body, state, include_resolved=False)
    assert "Resolved findings" not in without
    # The hidden state marker is still appended — only the visible section is gated.
    assert "pr-agent-review-state:v1" in without


def test_append_review_state_extra_resolved():
    state = _state([_finding("r1")])
    extra = _finding("d1", state="DISMISSED", path="src/b.py", body="**Q**\n\ny")
    out = append_review_state("body", state, extra_resolved=[extra])
    assert "### src/b.py" in out
