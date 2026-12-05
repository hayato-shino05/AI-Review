"""Unit tests for pr_agent.algo.finding_verifier.resolve_confidence_threshold
and its threshold-map parsing (P1-6 calibration).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/finding_confidence_thresholds_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.finding_verifier import (  # noqa: E402
    _parse_threshold_map,
    _severity_key,
    resolve_confidence_threshold,
)

MAP = {"P0": 0.5, "P1": 0.6, "P2": 0.7, "P3": 0.7}
FLAT = {"finding_confidence_threshold": 0.6}


# --- _severity_key ---

def test_severity_key_plain_and_marked():
    assert _severity_key("P1") == "P1"
    assert _severity_key("[p2]") == "P2"
    assert _severity_key("(P0): crash on empty input") == "P0"
    assert _severity_key(None) is None
    assert _severity_key("no severity here") is None


def test_severity_key_object_with_p_code():
    class Fake:
        p_code = "p3"
    assert _severity_key(Fake()) == "P3"


# --- _parse_threshold_map ---

def test_parse_map_dict():
    assert _parse_threshold_map(dict(MAP)) == MAP


def test_parse_map_toml_inline_table_string():
    assert _parse_threshold_map('{"P0"=0.5, "P1"=0.6, "P2"=0.7, "P3"=0.7}') == MAP
    # unquoted TOML keys also parse
    assert _parse_threshold_map("{P0=0.5}") == {"P0": 0.5}


def test_parse_map_json_string():
    assert _parse_threshold_map('{"P0": 0.5, "P1": 0.6}') == {"P0": 0.5, "P1": 0.6}


def test_parse_map_malformed_and_empty():
    for bad in (None, "", "   ", "not a map", "{P0=", '{"P0": "x"}', 42, ["P0"]):
        assert _parse_threshold_map(bad) == {}


def test_parse_map_skips_bad_entries():
    parsed = _parse_threshold_map({
        "P0": 0.5,
        "P9": 0.4,        # unknown severity token
        "P1": "abc",      # unparseable
        "P2": 1.5,        # out of range
        "P3": 0.0,        # zero is not a valid cutoff
        "P4": 0.9,        # unknown token
        "junk": 0.3,
    })
    assert parsed == {"P0": 0.5}


# --- resolve_confidence_threshold ---

def test_resolve_map_hit_wins():
    settings = dict(FLAT, finding_confidence_thresholds=dict(MAP))
    assert resolve_confidence_threshold("P0", settings) == 0.5
    assert resolve_confidence_threshold("P1", settings) == 0.6
    assert resolve_confidence_threshold("P2", settings) == 0.7
    assert resolve_confidence_threshold("P3", settings) == 0.7


def test_resolve_map_string_forms():
    for raw in ('{"P0"=0.5, "P1"=0.6}', '{"P0": 0.5, "P1": 0.6}'):
        settings = dict(FLAT, finding_confidence_thresholds=raw)
        assert resolve_confidence_threshold("P0", settings) == 0.5
        assert resolve_confidence_threshold("P1", settings) == 0.6


def test_resolve_missing_severity_falls_back_to_flat():
    settings = dict(FLAT, finding_confidence_thresholds={"P0": 0.5})
    assert resolve_confidence_threshold("P1", settings) == 0.6  # flat
    assert resolve_confidence_threshold(None, settings) == 0.6   # no severity
    assert resolve_confidence_threshold("unknown", settings) == 0.6


def test_resolve_unset_map_uses_flat():
    assert resolve_confidence_threshold("P0", dict(FLAT)) == 0.6
    assert resolve_confidence_threshold("P0", {}) == 0.4  # default
    # settings=None reads the live [pr_reviewer] section (flat threshold = 0.6)
    assert resolve_confidence_threshold("P0", None) == 0.6


def test_resolve_malformed_map_uses_flat():
    settings = dict(FLAT, finding_confidence_thresholds="{P0=")
    assert resolve_confidence_threshold("P0", settings) == 0.6


def test_resolve_bad_flat_falls_back_to_default():
    settings = {"finding_confidence_threshold": "not-a-number"}
    assert resolve_confidence_threshold("P0", settings) == 0.4


def test_resolve_accepts_dynconf_like_section():
    class Section:
        def get(self, name, default=None):
            return {"finding_confidence_threshold": 0.6,
                    "finding_confidence_thresholds": {"P1": 0.55}}.get(name, default)
    assert resolve_confidence_threshold("P1", Section()) == 0.55
    assert resolve_confidence_threshold("P0", Section()) == 0.6
