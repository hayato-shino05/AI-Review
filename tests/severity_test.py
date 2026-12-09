"""Tests for ``classify_issue_severity`` (pr_agent/algo/severity.py).

Covers the P0-P3 boundary rules, security-flag detection, vague-claim
demotion, the [pre-existing] P3 cap, and malformed/empty input fallback.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/severity_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.severity import (  # noqa: E402
    SeverityClassification,
    classify_issue_severity,
    is_vague_finding,
)


def _classify(header, content=""):
    return classify_issue_severity(header, content)


# ---------------------------------------------------------------------------
# Explicit markers win outright
# ---------------------------------------------------------------------------

def test_explicit_p0_marker_wins_over_keywords():
    # "typo" would normally land P3; the explicit marker must win.
    result = _classify("[P0] typo in migration", "drops the table on startup")
    assert result.p_code == "P0"
    assert result.was_demoted is False


def test_explicit_marker_formats():
    for header, expected in [
        ("[P1] crash on null input", "P1"),
        ("(p3) rename variable", "P3"),
        ("**P2** refactor helper", "P2"),
        ("P0: unrecoverable state", "P0"),
    ]:
        assert _classify(header, "plain content").p_code == expected, header


def test_explicit_marker_only_searched_in_header():
    # Severity markers in the body must not override header-derived severity.
    result = _classify("Missing bounds check", "see the priority-zero discussion in spec")
    assert result.p_code == "P2"


# ---------------------------------------------------------------------------
# Keyword tiers and priority order
# ---------------------------------------------------------------------------

def test_p0_keywords():
    for header, content in [
        ("Migration drops the table", "unrecoverable data loss"),
        ("Unrecoverable state on retry", ""),
        ("Truncation of audit log", ""),
    ]:
        assert _classify(header, content).p_code == "P0", header


def test_security_implies_at_least_p1():
    result = _classify("Hardcoded API key in config", "exposes credential")
    assert result.p_code == "P1"
    assert result.is_security is True


def test_p0_beats_security_tier():
    # P0 keyword + security keyword -> still P0, security flag stays set.
    result = _classify("SQL injection drops the table", "credential leak")
    assert result.p_code == "P0"
    assert result.is_security is True


def test_p1_keywords():
    for header in [
        "Race condition in counter update",
        "Crash on null input",
        "Deadlock between two locks",
        "Out-of-bounds read in parser",
    ]:
        assert _classify(header, "").p_code == "P1", header


def test_p3_keywords():
    for header in ["nit: rename variable", "Minor typo in log", "low priority cleanup"]:
        assert _classify(header, "").p_code == "P3", header


def test_default_is_p2():
    result = _classify("Missing null check in parser", "returns empty result")
    assert result.p_code == "P2"
    assert result.is_security is False
    assert result.is_vague is False
    assert result.was_demoted is False


# ---------------------------------------------------------------------------
# Security-flag precision (regression: bare leak/token must not promote)
# ---------------------------------------------------------------------------

def test_bare_leak_and_token_do_not_flag_security():
    # "Resource Leak" and LLM "token" counts previously false-promoted to
    # P1+Security; the word-boundary phrases must not match.
    result = _classify("Resource leak risk in pool", "connection may not be released")
    assert result.is_security is False
    result2 = _classify("High token usage in prompt", "LLM token count exceeds budget")
    assert result2.is_security is False


def test_security_phrases_flag():
    for header in [
        "SQL injection in query builder",
        "Authentication bypass via header",
        "XSS in rendered comment",
        "Hardcoded secret in source",
        "Path traversal in file loader",
        "Token leak in error message",
        "Leak of credentials to logs",
    ]:
        assert _classify(header, "").is_security is True, header


# ---------------------------------------------------------------------------
# Vague-claim demotion
# ---------------------------------------------------------------------------

def test_vague_hedge_demoted_one_tier():
    # No concrete anchor -> P2 default demoted to P3.
    result = _classify("Potential issue", "This may change behavior")
    assert result.is_vague is True
    assert result.p_code == "P3"
    assert result.was_demoted is True


def test_vague_p1_demoted_to_p2():
    result = _classify("Race condition", "It may affect output ordering")
    assert result.is_vague is True
    assert result.p_code == "P2"
    assert result.was_demoted is True


def test_vague_p0_demoted_to_p1():
    result = _classify("Data loss", "This might cause data loss")
    assert result.is_vague is True
    assert result.p_code == "P1"
    assert result.was_demoted is True


def test_concrete_anchor_prevents_vague():
    # Same hedge but with a line ref -> concrete, no demotion.
    result = _classify("Potential issue", "This may change behavior at line 42")
    assert result.is_vague is False
    assert result.p_code == "P2"
    assert result.was_demoted is False


def test_backtick_anchor_prevents_vague():
    result = _classify("Potential issue", "This may change `compute_total()` output")
    assert result.is_vague is False


def test_vague_never_demotes_p3():
    result = _classify("nit: style", "This may change minor formatting")
    assert result.p_code == "P3"
    assert result.was_demoted is False


def test_is_vague_finding_multilingual():
    assert is_vague_finding("Header", "Điều này có thể thay đổi hành vi") is True
    assert is_vague_finding("Header", "動作が変わる可能性があります") is True
    assert is_vague_finding("Header", "completely concrete statement") is False


# ---------------------------------------------------------------------------
# Pre-existing label caps at P3
# ---------------------------------------------------------------------------

def test_preexisting_label_caps_at_p3():
    result = _classify("[Pre-existing] crash on null input", "panic in handler")
    assert result.p_code == "P3"
    assert result.was_demoted is True


def test_preexisting_label_does_not_upgrade_p3():
    # Already P3 -> stays P3, no demotion flag (cap only applies above P3).
    result = _classify("[pre-existing] nit: typo", "minor style")
    assert result.p_code == "P3"
    assert result.was_demoted is False


def test_preexisting_label_in_body_ignored():
    # Only the header is scanned for the label.
    result = _classify("Crash on null input", "marked [pre-existing] elsewhere")
    assert result.p_code == "P1"


# ---------------------------------------------------------------------------
# Malformed / empty input fallback
# ---------------------------------------------------------------------------

def test_empty_input_defaults_p2():
    result = _classify("", "")
    assert result == SeverityClassification(
        p_code="P2", is_security=False, is_vague=False, was_demoted=False)


def test_none_like_empty_strings():
    # The signature promises str; verify whitespace-only input is benign.
    result = _classify("   ", "\n\t")
    assert result.p_code == "P2"
    assert result.is_security is False
