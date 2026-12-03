"""Unit tests for pr_agent.algo.business_logic_review (P4.1) and its wiring
in PRReviewer._run_business_logic_pass.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/business_logic_review_test.py -v

No network, no LLM: chat_fn is stubbed.
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import business_logic_review as blr  # noqa: E402
from pr_agent.tools import pr_reviewer  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(blr.ENV_ENABLED, raising=False)


DIFF = (
    "diff --git a/src/ReturnDialog.tsx b/src/ReturnDialog.tsx\n"
    "--- a/src/ReturnDialog.tsx\n"
    "+++ b/src/ReturnDialog.tsx\n"
    "@@ -10,3 +10,8 @@\n"
    " ctx\n"
    "+const payload = { ids: selectedIds };\n"
    "+await api.bulkReturn(payload);\n"
    " ctx2\n"
)

PASS_YAML = """\
review:
  key_issues_to_review:
    - relevant_file: |
        src/ReturnDialog.tsx
      issue_header: |
        Missing Optional Field
      issue_content: |
        The bulk return dialog never collects or sends the optional return_date
        field the workflow promises, so returned loans lose their date.
      start_line: 11
      end_line: 12
      reasoning: |
        The payload literal omits return_date entirely.
      confidence: 0.8
"""

EMPTY_YAML = "review:\n  key_issues_to_review: []\n"


def _enable_config():
    return {"business_logic_pass_enabled": True}


# --- module-level behavior -------------------------------------------------

def test_disabled_by_default():
    assert blr.is_enabled({}) is False
    result = blr.collect_business_logic_findings(
        DIFF, chat_fn=lambda s, u: (_ for _ in ()).throw(AssertionError("must not be called")))
    assert result.enabled is False
    assert result.findings == []


def test_enabled_via_config_and_env(monkeypatch):
    assert blr.is_enabled(_enable_config()) is True
    monkeypatch.setenv(blr.ENV_ENABLED, "1")
    assert blr.is_enabled({}) is True
    monkeypatch.setenv(blr.ENV_ENABLED, "0")
    assert blr.is_enabled(_enable_config()) is False  # env wins


def test_collect_returns_schema_valid_findings():
    calls = []

    def chat(system, user):
        calls.append((system, user))
        return PASS_YAML

    result = blr.collect_business_logic_findings(
        DIFF, repo_context="=== REPO KNOWLEDGE ===\nfoo\n=== END ===",
        chat_fn=chat, config=_enable_config())
    assert result.enabled and result.error is None
    assert len(result.findings) == 1
    finding = result.findings[0]
    assert finding["relevant_file"] == "src/ReturnDialog.tsx"
    assert finding["start_line"] == 11 and finding["end_line"] == 12
    assert finding["confidence"] == 0.8
    assert "return_date" in finding["issue_content"]
    # repo context and diff are passed through to the prompt
    _system, user = calls[0]
    assert "=== REPO KNOWLEDGE ===" in user
    assert "bulkReturn" in user


def test_prompt_carries_repo_context_and_existing_findings():
    existing = [{
        "relevant_file": "src/Other.tsx",
        "issue_header": "Possible Bug",
        "issue_content": "Already reported by the first pass.",
        "start_line": 3, "end_line": 4,
    }]
    seen = {}

    def chat(system, user):
        seen["system"] = system
        seen["user"] = user
        return EMPTY_YAML

    blr.collect_business_logic_findings(
        DIFF, repo_context="REPO BLOCK", existing_findings=existing,
        extra_instructions="LANG DIRECTIVE", chat_fn=chat, config=_enable_config())
    assert "REPO BLOCK" in seen["user"]
    assert "Already reported by the first pass." in seen["user"]
    assert "LANG DIRECTIVE" in seen["system"]


def test_dedup_exact_and_fuzzy():
    existing = [{
        "relevant_file": "src/ReturnDialog.tsx",
        "issue_header": "Missing Optional Field",
        "issue_content": "The bulk return dialog never collects or sends the optional return_date field the workflow promises, so returned loans lose their date.",
        "start_line": 11, "end_line": 12,
    }]
    new = blr.parse_business_logic_findings(PASS_YAML)
    assert new, "fixture should parse"
    kept = blr.dedup_business_logic_findings(new, existing)
    assert kept == [], "identical finding must be deduplicated"

    # a genuinely different finding (different file, distant lines, different
    # defect) survives
    other_yaml = """\
review:
  key_issues_to_review:
    - relevant_file: |
        src/Pagination.tsx
      issue_header: |
        Selection State Lost
      issue_content: |
        Page two refetch replaces the items array, so checkboxes selected on
        page one silently disappear from the batch payload.
      start_line: 77
      end_line: 80
      reasoning: |
        The refetch handler assigns a fresh array without merging prior picks.
      confidence: 0.7
"""
    other = blr.parse_business_logic_findings(other_yaml)
    kept = blr.dedup_business_logic_findings(other, existing)
    assert len(kept) == 1


def test_parse_lenient_per_item():
    raw = """\
review:
  key_issues_to_review:
    - relevant_file: |
        a.py
      issue_header: |
        Bug
      issue_content: |
        x
      start_line: 1
      end_line: 2
      confidence: 0.5
    - relevant_file: |
        b.py
      issue_header: |
        Bad
      # missing required fields -> dropped, not fatal
"""
    findings = blr.parse_business_logic_findings(raw)
    assert len(findings) == 1
    assert findings[0]["relevant_file"] == "a.py"


def test_parse_garbage_returns_empty():
    assert blr.parse_business_logic_findings("not yaml at all ::: [[[") == []
    assert blr.parse_business_logic_findings("") == []


def test_chat_failure_fails_open():
    def boom(system, user):
        raise RuntimeError("provider exploded")

    result = blr.collect_business_logic_findings(
        DIFF, chat_fn=boom, config=_enable_config())
    assert result.enabled and result.findings == []
    assert result.error and "RuntimeError" in result.error


def test_empty_diff_skips_call():
    called = []
    result = blr.collect_business_logic_findings(
        "   ", chat_fn=lambda s, u: called.append(1) or EMPTY_YAML,
        config=_enable_config())
    assert called == []
    assert result.stats.get("skipped") == "empty_diff"


def test_empty_findings_yaml():
    result = blr.collect_business_logic_findings(
        DIFF, chat_fn=lambda s, u: EMPTY_YAML, config=_enable_config())
    assert result.findings == []
    assert result.stats["raw_findings"] == 0


# --- PRReviewer wiring ------------------------------------------------------

def _reviewer():
    r = pr_reviewer.PRReviewer.__new__(pr_reviewer.PRReviewer)
    r.patches_diff = DIFF
    r.pr_description = "desc"
    r.vars = {"repo_context": "REPO BLOCK", "extra_instructions": "LANG"}
    r.git_provider = types.SimpleNamespace(pr=types.SimpleNamespace(title="t"))
    r.ai_handler = None
    return r


def _data():
    return {"review": {"key_issues_to_review": [{
        "relevant_file": "src/Existing.tsx",
        "issue_header": "Possible Bug",
        "issue_content": "existing",
        "start_line": 1, "end_line": 2,
    }]}}


def test_wiring_disabled_by_default(monkeypatch):
    from pr_agent.config_loader import get_settings
    get_settings().set("pr_reviewer.business_logic_pass_enabled", False)
    monkeypatch.delenv(blr.ENV_ENABLED, raising=False)
    called = []
    monkeypatch.setattr(blr, "collect_business_logic_findings",
                        lambda *a, **k: called.append(1) or blr.BusinessLogicPassResult())
    data = _data()
    _reviewer()._run_business_logic_pass(data)
    assert called == []
    assert len(data["review"]["key_issues_to_review"]) == 1


def test_wiring_merges_new_findings(monkeypatch):
    from pr_agent.config_loader import get_settings
    get_settings().set("pr_reviewer.business_logic_pass_enabled", True)
    try:
        new = blr.parse_business_logic_findings(PASS_YAML)
        captured = {}

        def fake_collect(diff_text, **kwargs):
            captured.update(kwargs)
            captured["diff_text"] = diff_text
            return blr.BusinessLogicPassResult(findings=new,
                                               stats={"kept": len(new)}, enabled=True)

        monkeypatch.setattr(blr, "collect_business_logic_findings", fake_collect)
        data = _data()
        _reviewer()._run_business_logic_pass(data)
        issues = data["review"]["key_issues_to_review"]
        assert len(issues) == 2
        assert issues[1]["relevant_file"] == "src/ReturnDialog.tsx"
        # repo_context passed through, not recomputed
        assert captured["repo_context"] == "REPO BLOCK"
        assert "bulkReturn" in captured["diff_text"]
        assert captured["extra_instructions"] == "LANG"
    finally:
        get_settings().set("pr_reviewer.business_logic_pass_enabled", False)


def test_wiring_fail_open_on_exception(monkeypatch):
    from pr_agent.config_loader import get_settings
    get_settings().set("pr_reviewer.business_logic_pass_enabled", True)
    try:
        def boom(*a, **k):
            raise RuntimeError("kaboom")

        monkeypatch.setattr(blr, "collect_business_logic_findings", boom)
        data = _data()
        _reviewer()._run_business_logic_pass(data)  # must not raise
        assert len(data["review"]["key_issues_to_review"]) == 1
    finally:
        get_settings().set("pr_reviewer.business_logic_pass_enabled", False)


def test_wiring_chunked_diff_joined():
    r = _reviewer()
    r._chunked_patches_diff_list = ["chunk one @@", "chunk two @@"]
    assert "chunk one @@" in r._business_logic_pass_diff()
    assert "chunk two @@" in r._business_logic_pass_diff()
    del r._chunked_patches_diff_list
    assert r._business_logic_pass_diff() == DIFF
