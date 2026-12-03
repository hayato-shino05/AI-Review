"""Unit tests for the P3.12 finding `reasoning`/`confidence` schema fields.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/reasoning_field_test.py -v
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.output_models import KeyIssuesComponentLink, PRReview  # noqa: E402
from pr_agent.tools.pr_reviewer import PRReviewer  # noqa: E402


def _issue(**overrides):
    issue = {
        "relevant_file": "a.py",
        "issue_header": "Possible Bug",
        "issue_content": "bad code",
        "start_line": 1,
        "end_line": 2,
    }
    issue.update(overrides)
    return issue


def test_key_issue_accepts_reasoning_and_confidence():
    issue = KeyIssuesComponentLink.model_validate(
        _issue(reasoning="x is None when the list is empty", confidence=0.9))
    assert issue.reasoning == "x is None when the list is empty"
    assert issue.confidence == 0.9


def test_key_issue_reasoning_optional_for_old_payloads():
    issue = KeyIssuesComponentLink.model_validate(_issue())
    assert issue.reasoning is None
    assert issue.confidence is None


def test_key_issue_rejects_unknown_fields_still():
    import pytest
    with pytest.raises(Exception):
        KeyIssuesComponentLink.model_validate(_issue(bogus_field="x"))


def test_pr_review_validates_payload_with_reasoning():
    data = {"review": {"key_issues_to_review": [
        _issue(reasoning="why", confidence="75%")  # percent string coerces to 0.75
    ]}}
    review = PRReview.model_validate(data)
    finding = review.review.key_issues_to_review[0]
    assert finding.reasoning == "why"
    assert finding.confidence == 0.75


def test_inline_comment_body_includes_reasoning():
    file = types.SimpleNamespace(filename="a.py", head_file="x=1\ny=2\nz=3\n")
    comment = PRReviewer._build_key_issue_comment(
        object(), _issue(reasoning="x is None when y is empty"), {"a.py": file})
    assert comment is not None
    assert "**Why:** x is None when y is empty" in comment["body"]


def test_inline_comment_body_omits_reasoning_when_absent():
    file = types.SimpleNamespace(filename="a.py", head_file="x=1\ny=2\nz=3\n")
    comment = PRReviewer._build_key_issue_comment(object(), _issue(), {"a.py": file})
    assert comment is not None
    assert "**Why:**" not in comment["body"]


def test_prompt_schema_declares_reasoning_and_confidence():
    import tomllib
    prompts = tomllib.loads(
        (Path(REPO) / "pr_agent/settings/pr_reviewer_prompts.toml").read_text(encoding="utf-8"))
    system = prompts["pr_review_prompt"]["system"]
    assert "reasoning: str = Field" in system
    assert "confidence: float = Field" in system
