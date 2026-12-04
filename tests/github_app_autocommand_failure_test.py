"""Unit tests for auto-command failure visibility in pr_agent.servers.github_app.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/github_app_autocommand_failure_test.py -v

No network, no LLM: the git provider and PRAgent are faked.
"""
import asyncio
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.servers import github_app as ga  # noqa: E402


class FakeProvider:
    def __init__(self, fail_publish=False):
        self.comments = []
        self.fail_publish = fail_publish

    def publish_comment(self, text, **kwargs):
        if self.fail_publish:
            raise RuntimeError("publish failed")
        self.comments.append(text)


class FakeAgent:
    """handle_request returning a fixed result for every command."""

    def __init__(self, result):
        self.result = result
        self.requests = []

    async def handle_request(self, api_url, request, notify=None, **kwargs):
        self.requests.append(request)
        if notify:
            notify()
        return self.result


@pytest.fixture()
def auto_command_env(monkeypatch):
    """Wire _perform_auto_commands_github to fakes; returns (provider, agent)."""
    provider = FakeProvider()
    agent = FakeAgent(result=False)
    monkeypatch.setattr(ga, "get_pr_commands", lambda source: ["/review"])
    monkeypatch.setattr(ga, "should_process_pr_logic", lambda body: True)
    monkeypatch.setattr(ga, "get_git_provider_with_context", lambda pr_url=None: provider)
    return provider, agent


BODY = {"action": "opened", "pull_request": {"draft": False}}
API_URL = "https://api.github.com/repos/o/r/pulls/1"


def _run_auto_commands(agent):
    return asyncio.run(
        ga._perform_auto_commands_github("pr_commands", agent, BODY, API_URL, {}))


class TestAutoCommandFailureNotice:
    def test_failed_command_posts_failure_comment(self, auto_command_env):
        provider, agent = auto_command_env
        result = _run_auto_commands(agent)
        assert result is False
        assert len(provider.comments) == 1
        assert "failed to run" in provider.comments[0]
        assert "/review" in provider.comments[0]

    def test_successful_command_posts_nothing(self, auto_command_env):
        provider, agent = auto_command_env
        agent.result = True
        result = _run_auto_commands(agent)
        assert result is True
        assert provider.comments == []

    def test_check_run_signal_suppresses_comment(self, auto_command_env, monkeypatch):
        provider, agent = auto_command_env
        check_provider = FakeProvider()
        check_provider.start_check_run = lambda name, summary: True
        check_provider.finish_check_run = lambda *a, **k: True
        monkeypatch.setattr(ga, "_check_run_provider", lambda api_url: check_provider)
        result = _run_auto_commands(agent)
        assert result is False
        # The check run already carries the failure; no extra comment.
        assert provider.comments == []

    def test_failed_check_run_open_still_comments(self, auto_command_env, monkeypatch):
        provider, agent = auto_command_env
        check_provider = FakeProvider()
        check_provider.start_check_run = lambda name, summary: False
        monkeypatch.setattr(ga, "_check_run_provider", lambda api_url: check_provider)
        result = _run_auto_commands(agent)
        assert result is False
        assert len(provider.comments) == 1


class TestPublishAutoCommandFailure:
    def test_respects_publish_output_off(self, monkeypatch):
        provider = FakeProvider()
        settings = ga.get_settings()
        previous = settings.config.publish_output
        settings.config.publish_output = False
        try:
            ga._publish_auto_command_failure(provider, ["/review"])
        finally:
            settings.config.publish_output = previous
        assert provider.comments == []

    def test_publish_error_is_swallowed(self):
        provider = FakeProvider(fail_publish=True)
        ga._publish_auto_command_failure(provider, ["/review"])  # must not raise
