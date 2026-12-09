"""Tests for the ``/tests`` command (PRGenerateTests).

Covers command registration/aliases in ``command2class``, the output cap and
comment formatting, and ``run()`` end-to-end with a fake git provider, a fake
token budget and a mocked AI handler — no network, no LLM.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/pr_generate_tests_test.py -v
"""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.agent import pr_agent as pa  # noqa: E402
from pr_agent.command_descriptions import COMMAND_DESCRIPTIONS  # noqa: E402
from pr_agent.tools import pr_generate_tests as pgt  # noqa: E402
from pr_agent.tools.pr_generate_tests import NO_TESTABLE_CHANGES, PRGenerateTests  # noqa: E402


class _Section(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)


class _FakeSettings:
    def __init__(self, *, publish_output=True, num_tests_max=3):
        self.pr_generate_tests = _Section(num_tests_max=num_tests_max, extra_instructions="")
        self.pr_generate_tests_prompt = _Section(system="sys {{ num_tests_max }}", user="user {{ diff }}")
        self.config = _Section(publish_output=publish_output, temperature=0,
                               propagate_tool_errors=False, output_run_details=False)

    def get(self, key, default=None):
        section, _, name = key.partition(".")
        value = getattr(self, section, None)
        if isinstance(value, dict):
            return value.get(name, default)
        return default


class _FakeProvider:
    def __init__(self):
        self.comments = []
        self.removed_initial = False

    def get_pr_id(self):
        return "o/r#1"

    def get_languages(self):
        return {"python": 100}

    def get_files(self):
        return []

    def get_pr_branch(self):
        return "feature"

    def get_pr_description(self, full=True):
        return "desc"

    def get_commit_messages(self):
        return "msg"

    def publish_comment(self, text, is_temporary=False):
        self.comments.append((text, is_temporary))
        return object()

    def remove_initial_comment(self):
        self.removed_initial = True


class _FakeAIHandler:
    def __init__(self, response=""):
        self.response = response
        self.calls = []

    async def chat_completion(self, model, temperature, system, user, **kwargs):
        self.calls.append({"model": model, "system": system, "user": user})
        return self.response, None


class _FakeBudget:
    def __init__(self):
        self.token_handler = None

    @classmethod
    def for_prompt_attempt(cls, model, pr, variables, system, user, **kwargs):
        return cls()

    def require_input_capacity(self, *args, **kwargs):
        pass

    def fit_prompt_variable(self, variables, name, text, **kwargs):
        variables[name] = text
        return SimpleNamespace(optional_text=text, system_prompt="SYS", user_prompt="USER")


def _make_tool(monkeypatch, *, response="", publish_output=True, num_tests_max=3):
    provider = _FakeProvider()
    ai = _FakeAIHandler(response)
    settings = _FakeSettings(publish_output=publish_output, num_tests_max=num_tests_max)
    monkeypatch.setattr(pgt, "get_settings", lambda: settings)
    monkeypatch.setattr(pgt, "get_git_provider", lambda: (lambda pr_url: provider))
    monkeypatch.setattr(pgt, "TokenHandler", lambda *a, **k: None)
    monkeypatch.setattr(pgt, "AttemptTokenBudget", _FakeBudget)
    monkeypatch.setattr(pgt, "get_pr_diff", lambda *a, **k: ("DIFF", []))

    async def fake_retry(f, **kwargs):
        await f("fake-model")

    monkeypatch.setattr(pgt, "retry_with_fallback_models", fake_retry)

    provider.pr = SimpleNamespace(title="t")
    tool = PRGenerateTests("https://example.com/pr/1", ai_handler=lambda: ai)
    return tool, provider, ai


# ---------------- registration ----------------

def test_command_registration():
    for alias in ("tests", "test", "unittest"):
        assert pa.command2class[alias] is PRGenerateTests
        assert alias in pa.commands
    assert COMMAND_DESCRIPTIONS["tests"]


def test_parse_command_routes_through_command_table():
    # The agent lowercases and strips the leading "/" before the command2class lookup.
    action = "/tests".lstrip("/").lower()
    assert pa.command2class[action] is PRGenerateTests


# ---------------- output formatting ----------------

def test_prepare_answer_wraps_prediction(monkeypatch):
    tool, _, _ = _make_tool(monkeypatch, response="ignored")
    tool.prediction = "### 1. parses input\n**Target:** `a.py`\n```python\nx=1\n```\n**Why:** edge case"
    answer = tool._prepare_answer()
    assert answer.startswith("**Unit Test Suggestions**")
    assert "### 1. parses input" in answer
    assert answer.endswith("\n")


def test_prepare_answer_no_testable_changes(monkeypatch):
    tool, _, _ = _make_tool(monkeypatch)
    tool.prediction = NO_TESTABLE_CHANGES
    assert "No focused unit tests" in tool._prepare_answer()


def test_prepare_answer_sanitizes_slash_commands(monkeypatch):
    tool, _, _ = _make_tool(monkeypatch)
    tool.prediction = "### 1. t\n/review this\n"
    assert "\n/review" not in tool._prepare_answer()


def test_cap_suggestions(monkeypatch):
    sections = "\n".join(f"### {i}. t{i}\nbody{i}" for i in range(1, 6))
    tool, _, _ = _make_tool(monkeypatch, num_tests_max=3)
    capped = tool._cap_suggestions(sections)
    assert "### 3." in capped
    assert "### 4." not in capped


def test_cap_suggestions_disabled_when_zero(monkeypatch):
    sections = "\n".join(f"### {i}. t{i}\nbody{i}" for i in range(1, 6))
    tool, _, _ = _make_tool(monkeypatch, num_tests_max=0)
    assert tool._cap_suggestions(sections) == sections


# ---------------- run() ----------------

def test_run_publishes_suggestion_comment(monkeypatch):
    prediction = "\n".join(
        f"### {i}. test {i}\n**Target:** `m.py`\n```python\ndef test_{i}(): pass\n```\n**Why:** w{i}"
        for i in range(1, 6)
    )
    tool, provider, ai = _make_tool(monkeypatch, response=prediction)
    asyncio.run(tool.run())

    assert len(ai.calls) == 1
    assert ai.calls[0]["model"] == "fake-model"
    assert ai.calls[0]["system"] == "SYS"

    permanent = [c for c, tmp in provider.comments if not tmp]
    assert len(permanent) == 1
    body = permanent[0]
    assert "**Unit Test Suggestions**" in body
    # num_tests_max=3 caps the five model sections
    assert "### 3." in body and "### 4." not in body
    assert provider.removed_initial is True


def test_run_no_analyzable_diff_skips_model(monkeypatch):
    tool, provider, ai = _make_tool(monkeypatch)
    # Empty diff and no remaining files: every changed file was filtered out.
    monkeypatch.setattr(pgt, "get_pr_diff", lambda *a, **k: ("", []))
    result = asyncio.run(tool.run())
    assert not result
    assert ai.calls == []
    assert not [c for c, tmp in provider.comments if not tmp]


def test_run_model_failure_records_and_returns_empty(monkeypatch):
    tool, provider, _ = _make_tool(monkeypatch)

    async def failing_retry(f, **kwargs):
        raise RuntimeError("all models failed")

    monkeypatch.setattr(pgt, "retry_with_fallback_models", failing_retry)
    result = asyncio.run(tool.run())
    assert result == ""
    assert not [c for c, tmp in provider.comments if not tmp]
    assert provider.removed_initial is True
