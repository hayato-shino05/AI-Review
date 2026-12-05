"""Outcome recording in ``PRAgent._run_command`` (review_runs.jsonl).

Regression coverage for runs that end without an exception but are not
successes: a tool whose ``run()`` returns ``False`` and an unknown command.
Both must land in the run store as ``outcome="failure"`` instead of being
invisible or recorded as ``"success"`` and inflating the success rate.

No network, no LLM: repo-settings/policy hooks and the command table entry
are faked; only the run-store write is real (redirected to tmp_path).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/pr_agent_outcome_test.py -v
"""
import asyncio
import json
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.agent import pr_agent as pa  # noqa: E402
from pr_agent.algo import review_run_store as rrs  # noqa: E402

PR_URL = "https://api.github.com/repos/o/r/pulls/9"
FAKE_ACTION = "zzz_outcome_probe"


class _Tool:
    """Minimal command2class entry; ``run()`` returns the class-level result."""

    result = True

    def __init__(self, pr_url, ai_handler=None, args=None):
        self.pr_url = pr_url

    async def run(self):
        return type(self).result


@pytest.fixture()
def memory_dir(tmp_path, monkeypatch):
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


@pytest.fixture()
def agent_env(monkeypatch):
    """Bypass provider/policy plumbing; register the probe command."""
    monkeypatch.setattr(pa, "apply_repo_settings", lambda pr_url: None)
    monkeypatch.setattr(pa, "enforce_request_policy", lambda pr_url: True)
    monkeypatch.setitem(pa.command2class, FAKE_ACTION, _Tool)
    yield
    pa.command2class.pop(FAKE_ACTION, None)


def _runs(memory_dir) -> list[dict]:
    path = memory_dir / rrs.RUNS_FILENAME
    if not path.exists():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_successful_command_records_success(memory_dir, agent_env):
    result = asyncio.run(pa.PRAgent().handle_request(PR_URL, f"/{FAKE_ACTION}"))
    assert result is True
    runs = _runs(memory_dir)
    assert len(runs) == 1
    assert runs[0]["command"] == FAKE_ACTION
    assert runs[0]["outcome"] == "success"
    assert runs[0]["repo"] == "o/r" and runs[0]["pr"] == 9


def test_tool_returning_false_records_failure(memory_dir, agent_env, monkeypatch):
    monkeypatch.setattr(_Tool, "result", False)
    # Non-add_docs commands keep their existing True return contract; only
    # the recorded outcome reflects the tool's failure.
    result = asyncio.run(pa.PRAgent().handle_request(PR_URL, f"/{FAKE_ACTION}"))
    assert result is True
    runs = _runs(memory_dir)
    assert len(runs) == 1
    assert runs[0]["outcome"] == "failure"
    assert runs[0]["error"] == f"{FAKE_ACTION}_tool_returned_false"


def test_unknown_command_records_failure(memory_dir, agent_env):
    result = asyncio.run(pa.PRAgent().handle_request(PR_URL, "/zzz_not_a_command"))
    assert result is False
    runs = _runs(memory_dir)
    assert len(runs) == 1
    assert runs[0]["command"] == "zzz_not_a_command"
    assert runs[0]["outcome"] == "failure"
    assert runs[0]["error"] == "unknown_command"


# --- run-record enrichment: author / score / triage ---------------------------


class _User:
    login = "octocat"


class _FakePR:
    user = _User()


class _FakeProvider:
    pr = _FakePR()


class _TriageFinding:
    def __init__(self, severity, path, message):
        self.severity, self.path, self.message = severity, path, message


class _TriageResult:
    enabled = True
    findings = [_TriageFinding("warning", "a.py", "unused import")]


class _RichTool(_Tool):
    """Tool exposing provider PR metadata, verified findings and triage."""

    git_provider = _FakeProvider()
    _structured_review_data = {"review": {"key_issues_to_review": [
        {"issue_header": "[P0] data loss", "issue_content": "drops table",
         "relevant_file": "a.py", "start_line": 1, "confidence": 1.0},
        {"issue_header": "[P3] nit", "issue_content": "typo",
         "relevant_file": "b.py"},
    ]}}
    _static_triage_result = _TriageResult()


def test_review_run_records_author_score_and_triage(memory_dir, agent_env,
                                                    monkeypatch):
    monkeypatch.setitem(pa.command2class, "review", _RichTool)
    result = asyncio.run(pa.PRAgent().handle_request(PR_URL, "/review"))
    assert result is True
    runs = _runs(memory_dir)
    assert len(runs) == 1
    run = runs[0]
    assert run["author"] == "octocat"
    # P0 @ conf 1.0 -> -1.5; P3 @ default 0.75 -> -0.0875; total 3.4
    assert run["score"] == 3.4
    assert run["triage"]["count"] == 1
    assert run["triage"]["items"] == [
        {"severity": "warning", "file": "a.py", "title": "unused import"}]


def test_failure_run_omits_score(memory_dir, agent_env, monkeypatch):
    monkeypatch.setitem(pa.command2class, "review", _RichTool)
    monkeypatch.setattr(_RichTool, "result", False)
    asyncio.run(pa.PRAgent().handle_request(PR_URL, "/review"))
    run = _runs(memory_dir)[0]
    assert run["outcome"] == "failure"
    assert "score" not in run
    # author/triage are still recorded on failures — they describe the PR.
    assert run["author"] == "octocat"
    assert run["triage"]["count"] == 1
