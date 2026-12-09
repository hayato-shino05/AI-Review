"""Tests for pr_agent.algo.quality_gate (SonarQube-style quality gate).

Covers condition sanitization, finding metrics, A-E ratings, gate
evaluation semantics, enable/skip resolution, failure descriptions, and
the qualityGate block in repo_review_config._sanitize.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/quality_gate_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo import quality_gate as qg  # noqa: E402
from pr_agent.algo import repo_review_config as rrc  # noqa: E402


def _issue(header, content="", category="bug"):
    return {"issue_header": header, "issue_content": content,
            "category": category}


# ---------------------------------------------------------------------------
# sanitize_conditions
# ---------------------------------------------------------------------------

def test_sanitize_conditions_keeps_valid():
    out = qg.sanitize_conditions([
        {"metric": "p0_count", "op": ">", "value": 0},
        {"metric": "SCORE", "op": "lt", "value": 3.0},
        {"metric": "total_findings", "op": ">=", "value": 10},
    ])
    assert out == [
        {"metric": "p0_count", "op": ">", "value": 0.0},
        {"metric": "score", "op": "lt", "value": 3.0},
        {"metric": "total_findings", "op": ">=", "value": 10.0},
    ]


def test_sanitize_conditions_drops_malformed():
    out = qg.sanitize_conditions([
        "not-a-dict",
        {"metric": "bogus", "op": ">", "value": 1},
        {"metric": "p0_count", "op": "~~", "value": 1},
        {"metric": "p0_count", "op": ">", "value": "abc"},
        {"metric": "p0_count", "op": ">", "value": None},
        {"metric": "p0_count", "op": ">", "value": 10 ** 9},
        {"metric": "p1_count", "op": "<=", "value": 2},
    ])
    assert out == [{"metric": "p1_count", "op": "<=", "value": 2.0}]


def test_sanitize_conditions_non_list():
    assert qg.sanitize_conditions(None) == []
    assert qg.sanitize_conditions({"metric": "p0_count"}) == []


# ---------------------------------------------------------------------------
# finding_metrics / compute_ratings
# ---------------------------------------------------------------------------

def test_finding_metrics_counts_severities_and_security():
    issues = [
        _issue("[P0] Drops the table on startup", "deletes user data"),
        _issue("[P1] Security: hardcoded api key", "exposes credential"),
        _issue("Minor typo in log message", "nit: fix spelling", category="style"),
        _issue("Unhandled edge case in parser", "returns empty result"),
        "malformed",  # skipped
        {"no_header_no_content": True},  # skipped
    ]
    metrics = qg.finding_metrics(issues)["metrics"]
    assert metrics["p0_count"] == 1
    assert metrics["p1_count"] == 1
    assert metrics["total_findings"] == 4
    assert metrics["security_count"] == 1


def test_finding_metrics_issue_types_and_hotspots():
    issues = [
        # Confirmed security -> vulnerability, not hotspot.
        _issue("[P1] security: hardcoded api key", "exposes credential",
               category="security") | {"verification": {"verdict": "CONFIRMED"}},
        # Unconfirmed-by-verifier security -> vulnerability + hotspot.
        _issue("[P2] possible token leak in log", "security concern",
               category="security") | {"verification": {"verdict": "UNCERTAIN"}},
        # Security finding never verified -> vulnerability, not hotspot.
        _issue("[P1] security: sql injection", "taint reaches query",
               category="security"),
        _issue("[P1] crash on null input", "panic in handler", category="bug"),
        _issue("nit: rename variable", "minor style", category="style"),
    ]
    metrics = qg.finding_metrics(issues)["metrics"]
    assert metrics["vulnerability_count"] == 3
    assert metrics["bug_count"] == 1
    assert metrics["code_smell_count"] == 1
    assert metrics["hotspot_count"] == 1
    assert metrics["total_findings"] == 5


def test_issue_type_mapping():
    assert qg.issue_type({"category": "bug"}, is_security=True) == "vulnerability"
    assert qg.issue_type({"category": "security"}, is_security=False) == "vulnerability"
    assert qg.issue_type({"category": "bug"}, is_security=False) == "bug"
    assert qg.issue_type({"category": "edge_case"}, is_security=False) == "bug"
    assert qg.issue_type({"category": "performance"}, is_security=False) == "code_smell"
    assert qg.issue_type({"category": "style"}, is_security=False) == "code_smell"
    assert qg.issue_type({}, is_security=False) == "code_smell"


def test_is_security_hotspot():
    hotspot = _issue("[P2] possible token leak", "security concern",
                     category="security") | {"verification": {"verdict": "UNCERTAIN"}}
    confirmed = _issue("[P1] security: hardcoded key", "exposes credential",
                       category="security") | {"verification": {"verdict": "CONFIRMED"}}
    unverified = _issue("[P1] security: sql injection", "taint",
                        category="security")
    non_security = _issue("[P1] crash on null", "panic", category="bug") | \
        {"verification": {"verdict": "UNCERTAIN"}}
    assert qg.is_security_hotspot(hotspot) is True
    assert qg.is_security_hotspot(confirmed) is False
    assert qg.is_security_hotspot(unverified) is False
    assert qg.is_security_hotspot(non_security) is False
    assert qg.is_security_hotspot("junk") is False
    assert qg.is_security_hotspot(None) is False


def test_gate_condition_on_hotspot_count():
    issues = [
        _issue("[P2] possible token leak", "security concern",
               category="security") | {"verification": {"verdict": "UNCERTAIN"}},
    ]
    conditions = [{"metric": "hotspot_count", "op": ">", "value": 0}]
    result = qg.evaluate_gate(issues, score=None, conditions=conditions)
    assert result["status"] == "failed"
    assert result["failed"][0]["metric"] == "hotspot_count"
    assert result["metrics"]["hotspot_count"] == 1


def test_compute_ratings_maps_worst_severity_per_quality():
    issues = [
        _issue("[P1] security vulnerability: token leak", category="security"),
        _issue("[P2] logic bug in retry loop", category="bug"),
        _issue("nit: rename variable", category="style"),
    ]
    ratings = qg.compute_ratings(issues)
    # P1 worst on security -> D; P2 worst on reliability -> C; P3 style -> B.
    assert ratings == {"security": "D", "reliability": "C",
                       "maintainability": "B"}


def test_compute_ratings_clean_diff_is_all_a():
    assert qg.compute_ratings([]) == {
        "security": "A", "reliability": "A", "maintainability": "A"}
    assert qg.compute_ratings(None)["security"] == "A"


# ---------------------------------------------------------------------------
# evaluate_gate — error-predicate semantics
# ---------------------------------------------------------------------------

def test_evaluate_gate_fails_on_any_true_condition():
    issues = [_issue("[P0] Drops table", "unrecoverable data loss")]
    conditions = [{"metric": "p0_count", "op": ">", "value": 0},
                  {"metric": "p1_count", "op": ">", "value": 0}]
    result = qg.evaluate_gate(issues, score=4.5, conditions=conditions)
    assert result["status"] == "failed"
    assert len(result["failed"]) == 1
    assert result["failed"][0]["metric"] == "p0_count"
    assert result["failed"][0]["actual"] == 1
    assert result["metrics"]["score"] == 4.5


def test_evaluate_gate_passes_when_no_condition_true():
    issues = [_issue("nit: typo", "minor style fix", category="style")]
    conditions = [{"metric": "p0_count", "op": ">", "value": 0},
                  {"metric": "score", "op": "<", "value": 3.0}]
    result = qg.evaluate_gate(issues, score=4.0, conditions=conditions)
    assert result["status"] == "passed"
    assert result["failed"] == []


def test_evaluate_gate_skips_score_condition_when_score_missing():
    conditions = [{"metric": "score", "op": "<", "value": 3.0}]
    result = qg.evaluate_gate([], score=None, conditions=conditions)
    assert result["status"] == "passed"
    assert "score" not in result["metrics"]


def test_evaluate_gate_word_operators():
    issues = [_issue("[P1] crash on null input", "panic in handler")]
    conditions = [{"metric": "p1_count", "op": "gte", "value": 1}]
    assert qg.evaluate_gate(issues, score=None,
                            conditions=conditions)["status"] == "failed"


# ---------------------------------------------------------------------------
# resolve_conditions / defaults
# ---------------------------------------------------------------------------

def test_resolve_conditions_repo_wins_then_default():
    custom = [{"metric": "security_count", "op": ">", "value": 0}]
    assert qg.resolve_conditions({"conditions": custom}) == [
        {"metric": "security_count", "op": ">", "value": 0.0}]
    # No conditions configured -> built-in preset.
    defaults = qg.resolve_conditions({})
    assert {c["metric"] for c in defaults} == {"p0_count", "score"}
    assert qg.resolve_conditions(None) == defaults


# ---------------------------------------------------------------------------
# gate_enabled / should_skip_small
# ---------------------------------------------------------------------------

def test_gate_enabled_repo_overrides_global_both_ways():
    assert qg.gate_enabled({"qualityGate": {"enabled": True}}, {})
    assert not qg.gate_enabled({"qualityGate": {"enabled": False}},
                               {"quality_gate_enabled": True})
    assert qg.gate_enabled({}, {"quality_gate_enabled": True})
    assert not qg.gate_enabled({}, {})
    # enabled non-bool falls through to global
    assert qg.gate_enabled({"qualityGate": {"enabled": "yes"}},
                           {"quality_gate_enabled": True})


def test_should_skip_small_repo_and_global():
    assert qg.should_skip_small(
        {"qualityGate": {"ignoreSmallPrs": {"maxHunks": 5}}}, {}, 3)
    assert not qg.should_skip_small(
        {"qualityGate": {"ignoreSmallPrs": {"maxHunks": 5}}}, {}, 8)
    assert qg.should_skip_small({}, {"quality_gate_ignore_small_max_hunks": 4}, 4)
    assert not qg.should_skip_small({}, {}, 1)  # global default 0 = off
    assert not qg.should_skip_small(
        {"qualityGate": {"ignoreSmallPrs": {"maxHunks": 5}}}, {}, None)


# ---------------------------------------------------------------------------
# describe_failure
# ---------------------------------------------------------------------------

def test_describe_failure_formats_failed_conditions():
    gate = {"status": "failed", "failed": [
        {"metric": "p0_count", "op": ">", "value": 0, "actual": 2},
        {"metric": "score", "op": "<", "value": 3.0, "actual": 1.5},
    ]}
    text = qg.describe_failure(gate)
    assert "p0_count > 0" in text
    assert "score < 3.0" in text
    assert "actual 2" in text
    assert qg.describe_failure({"status": "passed", "failed": []}) == ""


# ---------------------------------------------------------------------------
# repo_review_config._sanitize qualityGate block
# ---------------------------------------------------------------------------

def test_sanitize_quality_gate_block():
    cfg = rrc._sanitize({
        "qualityGate": {
            "enabled": True,
            "conditions": [
                {"metric": "p0_count", "op": ">", "value": 0},
                {"metric": "bogus", "op": ">", "value": 1},
            ],
            "ignoreSmallPrs": {"maxHunks": 5},
            "unknownKey": "dropped",
        }
    })
    gate = cfg["qualityGate"]
    assert gate["enabled"] is True
    assert gate["conditions"] == [{"metric": "p0_count", "op": ">",
                                   "value": 0.0}]
    assert gate["ignoreSmallPrs"] == {"maxHunks": 5}
    assert "unknownKey" not in gate


def test_sanitize_quality_gate_drops_empty_and_bad_shapes():
    # Non-dict / empty block -> key absent.
    assert "qualityGate" not in rrc._sanitize({"qualityGate": "yes"})
    assert "qualityGate" not in rrc._sanitize({"qualityGate": {}})
    # maxHunks out of range or wrong type -> ignoreSmallPrs dropped.
    cfg = rrc._sanitize({"qualityGate": {
        "enabled": False,
        "ignoreSmallPrs": {"maxHunks": -3}}})
    assert cfg["qualityGate"] == {"enabled": False}


def test_hotspot_findings_rows_and_limit():
    hotspot = (_issue("[P2] possible token leak", "security concern",
                      category="security")
               | {"verification": {"verdict": "UNCERTAIN"},
                  "relevant_file": "app/auth.py", "start_line": 42})
    confirmed = (_issue("[P1] security: hardcoded key", "exposes credential",
                        category="security")
                 | {"verification": {"verdict": "CONFIRMED"},
                    "relevant_file": "app/config.py", "start_line": 7})
    bug = _issue("[P1] crash on null", "panic", category="bug")
    rows = qg.hotspot_findings([hotspot, confirmed, bug, "junk", None])
    assert rows == [{"file": "app/auth.py", "line": 42,
                     "header": "[P2] possible token leak"}]

    many = [dict(hotspot, relevant_file=f"f{i}.py") for i in range(15)]
    assert len(qg.hotspot_findings(many)) == 10
    assert len(qg.hotspot_findings(many, limit=3)) == 3
    assert qg.hotspot_findings([]) == []
    assert qg.hotspot_findings(None) == []
