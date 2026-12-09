"""Unit tests for the optional ``reproduction``/``fix_prompt`` finding fields.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/verified_finding_fields_test.py -v
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.output_models import KeyIssuesComponentLink, PRReview  # noqa: E402
from pr_agent.algo.utils import convert_to_markdown_v2  # noqa: E402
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


def test_key_issue_accepts_reproduction_and_fix_prompt():
    issue = KeyIssuesComponentLink.model_validate(_issue(
        reproduction="POST /pay with amount=-1",
        fix_prompt="In a.py around line 1, guard amount < 0. Suggested fix: reject negative amounts."))
    assert issue.reproduction == "POST /pay with amount=-1"
    assert issue.fix_prompt.startswith("In a.py")


def test_key_issue_new_fields_optional_for_old_payloads():
    issue = KeyIssuesComponentLink.model_validate(_issue())
    assert issue.reproduction is None
    assert issue.fix_prompt is None


def test_key_issue_new_fields_coerce_non_strings():
    issue = KeyIssuesComponentLink.model_validate(_issue(reproduction=123, fix_prompt=None))
    assert issue.reproduction == "123"
    assert issue.fix_prompt is None


def test_pr_review_validates_payload_with_new_fields():
    data = {"review": {"key_issues_to_review": [
        _issue(reproduction="empty list", fix_prompt="fix it")
    ]}}
    review = PRReview.model_validate(data)
    finding = review.review.key_issues_to_review[0]
    assert finding.reproduction == "empty list"
    assert finding.fix_prompt == "fix it"


def _comment(**overrides):
    file = types.SimpleNamespace(filename="a.py", head_file="x=1\ny=2\nz=3\n")
    return PRReviewer._build_key_issue_comment(
        object(), _issue(**overrides), {"a.py": file})


def test_inline_comment_includes_reproduction_and_fix_prompt():
    comment = _comment(
        reproduction="call f(None)",
        fix_prompt="In a.py around line 1, add a None guard.")
    body = comment["body"]
    assert "**Reproduction:** call f(None)" in body
    assert "<summary>Fix prompt</summary>" in body
    assert "In a.py around line 1, add a None guard." in body


def test_inline_comment_omits_new_blocks_when_absent():
    body = _comment()["body"]
    assert "**Reproduction:**" not in body
    assert "Fix prompt" not in body


def test_summary_markdown_includes_new_fields():
    data = {"review": {"key_issues_to_review": [_issue(
        reproduction="step 1 then step 2",
        fix_prompt="In a.py around line 1, fix the off-by-one.")]}}
    markdown = convert_to_markdown_v2(data, gfm_supported=True)
    assert "**Reproduction:** step 1 then step 2" in markdown
    assert "<sub>Fix prompt: In a.py around line 1, fix the off-by-one.</sub>" in markdown


def test_summary_markdown_omits_new_fields_when_absent():
    data = {"review": {"key_issues_to_review": [_issue()]}}
    markdown = convert_to_markdown_v2(data, gfm_supported=True)
    assert "**Reproduction:**" not in markdown
    assert "Fix prompt:" not in markdown


def test_prompt_schema_declares_new_fields():
    import tomllib
    prompts = tomllib.loads(
        (Path(REPO) / "pr_agent/settings/pr_reviewer_prompts.toml").read_text(encoding="utf-8"))
    system = prompts["pr_review_prompt"]["system"]
    assert "reproduction: str = Field" in system
    assert "fix_prompt: str = Field" in system
    assert "category: Literal" in system


def test_key_issue_accepts_category():
    issue = KeyIssuesComponentLink.model_validate(_issue(category="security"))
    assert issue.category == "security"
    assert KeyIssuesComponentLink.model_validate(_issue()).category is None


def test_inline_comment_shows_category_tag():
    body = _comment(category="performance")["body"]
    assert "· performance" in body
    assert "· " not in _comment()["body"].split("**", 2)[1]


def test_summary_markdown_shows_category():
    data = {"review": {"key_issues_to_review": [_issue(category="edge_case")]}}
    markdown = convert_to_markdown_v2(data, gfm_supported=True)
    assert "<sub>Category: edge_case</sub>" in markdown
    data = {"review": {"key_issues_to_review": [_issue()]}}
    assert "Category:" not in convert_to_markdown_v2(data, gfm_supported=True)
