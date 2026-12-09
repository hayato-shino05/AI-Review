"""Defaults for the structured review assessment fields (risk_level,
merge_recommendation, failure_modes).

``risk_level`` and ``failure_modes`` ship enabled so reviews emit them by
default; ``merge_recommendation`` stays off because ``changes_required``
hard-fails the CI gate (``cli._ci_gate_review_signals``).

Reads ``configuration.toml`` directly: ``global_settings`` also merges
``.secrets.toml`` overrides, which are deployment-specific and must not
affect the shipped defaults this test guards.
"""

import tomllib
from pathlib import Path


def _pr_reviewer_defaults() -> dict:
    cfg = Path(__file__).resolve().parent.parent / "pr_agent" / "settings" / "configuration.toml"
    with cfg.open("rb") as f:
        return tomllib.load(f)["pr_reviewer"]


def test_risk_fields_defaults():
    pr_reviewer = _pr_reviewer_defaults()
    assert pr_reviewer.get("require_risk_assessment") is True
    assert pr_reviewer.get("require_failure_modes") is True
    assert pr_reviewer.get("require_merge_recommendation") is False
