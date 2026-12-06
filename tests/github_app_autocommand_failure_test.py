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

from pr_agent.algo import review_run_store as rrs  # noqa: E402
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


# --- oncePerPr (.shino-review.json) -------------------------------------------


@pytest.fixture()
def once_per_pr_env(auto_command_env, tmp_path, monkeypatch):
    """auto_command_env plus a temp repo_memory and oncePerPr repo config."""
    provider, agent = auto_command_env
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    monkeypatch.setattr(ga, "_load_repo_review_config",
                        lambda api_url, body=None: {"oncePerPr": True})
    return provider, agent


class TestOncePerPr:
    def test_prior_successful_review_skips_auto_commands(self, once_per_pr_env):
        provider, agent = once_per_pr_env
        rrs.record_review_run("o/r", 1, command="review", outcome="success")
        result = _run_auto_commands(agent)
        assert result is None  # early return before any command ran
        assert agent.requests == []
        assert provider.comments == []

    def test_no_prior_run_runs_commands(self, once_per_pr_env):
        provider, agent = once_per_pr_env
        agent.result = True
        result = _run_auto_commands(agent)
        assert result is True
        assert agent.requests  # the /review command actually ran

    def test_prior_failure_does_not_block(self, once_per_pr_env):
        provider, agent = once_per_pr_env
        agent.result = True
        rrs.record_review_run("o/r", 1, command="review", outcome="failure")
        result = _run_auto_commands(agent)
        assert result is True
        assert agent.requests

    def test_prior_non_review_command_does_not_block(self, once_per_pr_env):
        provider, agent = once_per_pr_env
        agent.result = True
        rrs.record_review_run("o/r", 1, command="ask", outcome="success")
        result = _run_auto_commands(agent)
        assert result is True
        assert agent.requests

    def test_once_per_pr_scoped_to_repo_pr(self, once_per_pr_env):
        provider, agent = once_per_pr_env
        agent.result = True
        # A review of a DIFFERENT PR must not suppress this one.
        rrs.record_review_run("o/r", 2, command="review", outcome="success")
        rrs.record_review_run("other/r", 1, command="review", outcome="success")
        result = _run_auto_commands(agent)
        assert result is True
        assert agent.requests


# --- pull_request closed -> closure run record --------------------------------


@pytest.fixture()
def closed_pr_env(tmp_path, monkeypatch):
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))


class _AnalyticsSettings:
    def get(self, key, default=None):
        if key == "CONFIG.ANALYTICS_FOLDER":
            return "/tmp/analytics"
        return default


class _StatsProvider:
    def __init__(self):
        self.calls = 0

    def calc_pr_statistics(self, pull_request):
        self.calls += 1
        return {"files": 1}


def _closed_body(merged: bool) -> dict:
    return {"action": "closed",
            "pull_request": {
                "merged": merged,
                "url": "https://api.github.com/repos/o/r/pulls/9",
            }}


class TestClosedPrRecording:
    def test_unmerged_close_records_closure_only(self, closed_pr_env):
        ga.handle_closed_pr(_closed_body(False), "pull_request",
                            "closed", {})
        hit = rrs.latest_run_for_pr("o/r", 9)
        assert hit is not None
        assert hit["command"] == "__close__"
        assert hit["outcome"] == "closed"
        assert hit["trigger"] == "webhook"

    def test_merged_close_records_closure_and_stats(self, closed_pr_env,
                                                    monkeypatch):
        stats_provider = _StatsProvider()
        monkeypatch.setattr(ga, "get_settings", lambda: _AnalyticsSettings())
        monkeypatch.setattr(
            ga, "get_git_provider",
            lambda: (lambda pr_url=None: stats_provider))
        ga.handle_closed_pr(_closed_body(True), "pull_request",
                            "closed", {})
        hit = rrs.latest_run_for_pr("o/r", 9)
        assert hit["outcome"] == "merged"
        assert stats_provider.calls == 1  # analytics path still ran

    def test_store_failure_never_breaks_dispatch(self, closed_pr_env,
                                                  monkeypatch):
        def _boom(*a, **k):
            raise RuntimeError("store down")
        monkeypatch.setattr(rrs, "record_pr_closure", _boom)
        ga.handle_closed_pr(_closed_body(False), "pull_request",
                            "closed", {})  # must not raise


# --- statusCheck (.shino-review.json) -> pr_reviewer.review_status_check_enabled --


class _SettingRecordingAgent:
    """Captures the request-scoped pr_reviewer setting during handle_request."""

    def __init__(self, result=True):
        self.result = result
        self.observed = []

    async def handle_request(self, api_url, request, notify=None, **kwargs):
        self.observed.append(
            ga.get_settings().pr_reviewer.get("review_status_check_enabled"))
        return self.result


class TestRepoReviewOverrides:
    def test_repo_review_overrides_merge(self):
        overrides = ga._repo_review_overrides(
            {"strictness": 1, "statusCheck": True})
        assert overrides["num_max_findings"] == 5
        assert overrides["finding_confidence_threshold"] == 0.45
        assert overrides["review_status_check_enabled"] is True

        assert ga._repo_review_overrides({"statusCheck": False}) == {
            "review_status_check_enabled": False}
        assert ga._repo_review_overrides({}) == {}
        assert ga._repo_review_overrides({"statusCheck": "yes"}) == {}

    def test_status_check_true_scopes_setting_during_run(
            self, auto_command_env, monkeypatch):
        provider, _ = auto_command_env
        agent = _SettingRecordingAgent(result=True)
        monkeypatch.setattr(ga, "_load_repo_review_config",
                            lambda api_url, body=None: {"statusCheck": True})
        settings = ga.get_settings()
        previous = settings.pr_reviewer.get("review_status_check_enabled")
        try:
            settings.set("pr_reviewer.review_status_check_enabled", False)
            result = _run_auto_commands(agent)
        finally:
            settings.set("pr_reviewer.review_status_check_enabled", previous)
        assert result is True
        assert agent.observed == [True]
        # Request-scoped: restored after the run so it cannot leak.
        assert settings.pr_reviewer.get("review_status_check_enabled") == previous
        assert provider.comments == []

    def test_status_check_absent_leaves_global_setting(
            self, auto_command_env, monkeypatch):
        _, _ = auto_command_env
        agent = _SettingRecordingAgent(result=True)
        monkeypatch.setattr(ga, "_load_repo_review_config",
                            lambda api_url, body=None: {})
        settings = ga.get_settings()
        previous = settings.pr_reviewer.get("review_status_check_enabled")
        try:
            settings.set("pr_reviewer.review_status_check_enabled", True)
            result = _run_auto_commands(agent)
        finally:
            settings.set("pr_reviewer.review_status_check_enabled", previous)
        assert result is True
        assert agent.observed == [True]  # global setting still applies
