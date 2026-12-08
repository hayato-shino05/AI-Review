"""Defaults for the structured review assessment fields (risk_level,
merge_recommendation, failure_modes).

``risk_level`` and ``failure_modes`` ship enabled so reviews emit them by
default; ``merge_recommendation`` stays off because ``changes_required``
hard-fails the CI gate (``cli._ci_gate_review_signals``).
"""

from pr_agent.config_loader import global_settings


def test_risk_fields_defaults():
    pr_reviewer = global_settings.get("pr_reviewer")
    assert pr_reviewer.get("require_risk_assessment") is True
    assert pr_reviewer.get("require_failure_modes") is True
    assert pr_reviewer.get("require_merge_recommendation") is False
