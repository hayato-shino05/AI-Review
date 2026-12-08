"""Unit tests for review finding state reconciliation and addressed detection.

Covers ``reconcile_review_findings`` (ACTIVE/RESOLVED/ADDRESSSED lifecycle,
changed_lines intersection, fail-open behaviour), ``parse_review_state``
backward compatibility with pre-ADDRESSSED markers, and
``parse_patch_new_line_ranges`` hunk parsing.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/review_finding_state_test.py -v

Pure functions only — no network, no LLM, no mocks.
"""
import json
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.review_fingerprint import parse_patch_new_line_ranges  # noqa: E402
from pr_agent.algo.review_finding_state import (  # noqa: E402
    _render_resolved_section,
    parse_review_state,
    reconcile_review_findings,
    serialize_review_state,
)

PREV_HEAD = "a" * 40
HEAD = "b" * 40
TS = "2024-06-01T00:00:00Z"


def _issue(path="src/a.py", header="Null deref", content="crash when user is None",
           start=10, end=12):
    return {
        "issue_header": header,
        "issue_content": content,
        "relevant_file": path,
        "start_line": start,
        "end_line": end,
    }


def _previous_state(findings, head_sha=PREV_HEAD):
    """A state dict as reconcile would have stored it after a complete run."""
    result = reconcile_review_findings(
        None, findings, allow_resolution=True, head_sha=head_sha,
        run_id="run-0", timestamp=TS)
    return result.state


def _stored_finding(result_state, index=0):
    return result_state["findings"][index]


def _reconcile_absent(previous, changed_lines=None, **kwargs):
    """Reconcile a review that reports nothing against ``previous``."""
    return reconcile_review_findings(
        previous, [], allow_resolution=True, head_sha=HEAD, run_id="run-1",
        timestamp="2024-06-02T00:00:00Z", changed_lines=changed_lines, **kwargs)


# ---------------------------------------------------------------------------
# parse_patch_new_line_ranges
# ---------------------------------------------------------------------------

def test_parse_patch_ranges_basic_hunks():
    patch = (
        "@@ -10,3 +10,4 @@ def f\n"
        " ctx\n-old\n+new\n ctx\n"
        "@@ -40 +42,2 @@\n"
        "-gone\n+kept\n+more\n"
    )
    assert parse_patch_new_line_ranges(patch) == [(10, 13), (42, 43)]


def test_parse_patch_ranges_deletion_anchor_and_empty():
    # ``+30,0`` is a deletion sitting after head line 30 -> single-line anchor.
    assert parse_patch_new_line_ranges("@@ -5,2 +30,0 @@\n-x\n") == [(30, 30)]
    # No hunks -> no line data, never "nothing changed" confusion for callers.
    assert parse_patch_new_line_ranges("") == []
    assert parse_patch_new_line_ranges("diff --git a/x b/x\n") == []
    assert parse_patch_new_line_ranges(None) == []


# ---------------------------------------------------------------------------
# reconcile: addressed vs resolved
# ---------------------------------------------------------------------------

def test_touched_lines_mark_finding_addressed():
    previous = _previous_state([_issue(start=10, end=12)])
    finding = _stored_finding(previous)
    result = _reconcile_absent(
        previous,
        changed_lines={"src/a.py": [(10, 20)]},
    )
    stored = result.state["findings"][0]
    assert stored["state"] == "ADDRESSSED"
    assert stored["addressed_at"]
    assert result.addressed_ids == (finding["finding_id"],)
    assert result.resolved_ids == ()


def test_untouched_lines_resolve_normally():
    previous = _previous_state([_issue(start=10, end=12)])
    finding = _stored_finding(previous)
    result = _reconcile_absent(
        previous,
        changed_lines={"src/a.py": [(100, 120)], "src/b.py": [(1, 5)]},
    )
    stored = result.state["findings"][0]
    assert stored["state"] == "RESOLVED"
    assert stored["resolved_at"]
    assert result.resolved_ids == (finding["finding_id"],)
    assert result.addressed_ids == ()


def test_file_level_touch_without_ranges_is_addressed():
    previous = _previous_state([_issue(start=10, end=12)])
    result = _reconcile_absent(previous, changed_lines={"src/a.py": []})
    assert result.state["findings"][0]["state"] == "ADDRESSSED"


def test_partial_overlap_counts_as_addressed():
    previous = _previous_state([_issue(start=10, end=12)])
    result = _reconcile_absent(previous, changed_lines={"src/a.py": [(12, 30)]})
    assert result.state["findings"][0]["state"] == "ADDRESSSED"


def test_no_line_info_falls_back_to_file_level():
    # A finding stored without line numbers is addressed by any touch of its file.
    previous = _previous_state([_issue(start=None, end=None)])
    result = _reconcile_absent(
        previous, changed_lines={"src/a.py": [(999, 1000)]})
    assert result.state["findings"][0]["state"] == "ADDRESSSED"


def test_no_changed_lines_data_resolves_as_before():
    previous = _previous_state([_issue(start=10, end=12)])
    for changed_lines in (None, {}, "not-a-mapping", {"other.py": [(1, 9)]}):
        result = _reconcile_absent(previous, changed_lines=changed_lines)
        assert result.state["findings"][0]["state"] == "RESOLVED"
        assert result.addressed_ids == ()


def test_resolution_not_allowed_keeps_active():
    previous = _previous_state([_issue()])
    # Same head SHA -> resolution_allowed is False inside reconcile.
    result = reconcile_review_findings(
        previous, [], allow_resolution=True, head_sha=PREV_HEAD, run_id="run-1",
        timestamp="2024-06-02T00:00:00Z",
        changed_lines={"src/a.py": [(10, 12)]})
    assert result.state["findings"][0]["state"] == "ACTIVE"
    assert result.addressed_ids == ()


def test_changed_lines_ignored_when_resolution_disallowed():
    previous = _previous_state([_issue()])
    result = reconcile_review_findings(
        previous, [], allow_resolution=False, head_sha=HEAD, run_id="run-1",
        timestamp="2024-06-02T00:00:00Z",
        changed_lines={"src/a.py": [(10, 12)]})
    assert result.state["findings"][0]["state"] == "ACTIVE"
    assert result.addressed_ids == ()


def test_malformed_range_entries_never_raise():
    previous = _previous_state([_issue(start=10, end=12)])
    result = _reconcile_absent(
        previous,
        changed_lines={"src/a.py": ["junk", ("x", 1), None, (10, "y"), [10, 12]]})
    # [10, 12] intersects -> addressed; malformed siblings are skipped.
    assert result.state["findings"][0]["state"] == "ADDRESSSED"


def test_addressed_survives_roundtrip_through_marker():
    previous = _previous_state([_issue(start=10, end=12)])
    result = _reconcile_absent(previous, changed_lines={"src/a.py": [(10, 12)]})
    marker = serialize_review_state(result.state)
    parsed = parse_review_state(f"body\n{marker}")
    assert parsed.valid
    assert parsed.state["findings"][0]["state"] == "ADDRESSSED"


def test_old_marker_without_addressed_still_parses():
    # A marker written before ADDRESSSED existed carries only ACTIVE/RESOLVED.
    previous = _previous_state([_issue()])
    state = json.loads(json.dumps(previous))
    for finding in state["findings"]:
        finding["state"] = "RESOLVED" if finding["state"] != "ACTIVE" else "ACTIVE"
    parsed = parse_review_state(f"body\n{serialize_review_state(state)}")
    assert parsed.valid
    assert all(f["state"] in ("ACTIVE", "RESOLVED") for f in parsed.state["findings"])


def test_addressed_finding_not_reopened_silently():
    # An addressed finding that reappears in the next review becomes ACTIVE again.
    previous = _previous_state([_issue()])
    absent = _reconcile_absent(previous, changed_lines={"src/a.py": [(10, 12)]})
    assert absent.state["findings"][0]["state"] == "ADDRESSSED"
    back = reconcile_review_findings(
        absent.state, [_issue()], allow_resolution=True, head_sha="c" * 40,
        run_id="run-2", timestamp="2024-06-03T00:00:00Z")
    assert back.state["findings"][0]["state"] == "ACTIVE"


def test_resolved_section_marks_likely_addressed():
    finding = {
        "finding_id": "f1", "state": "ADDRESSSED", "path": "src/a.py",
        "body": "**Bug**\n\nbad", "line_start": 10, "line_end": 12,
        "addressed_at": TS,
    }
    section = _render_resolved_section({"findings": [finding]})
    assert "### src/a.py:10-12" in section
    assert "Likely addressed" in section
