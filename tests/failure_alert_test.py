"""Unit tests for repeated-failure alerting (P0-6).

Exercises the throttle logic in ``_route_failure_notice`` with a fake git
provider — no network, no LLM.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/failure_alert_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import review_run_store as rrs  # noqa: E402
from pr_agent.servers import github_app as ga  # noqa: E402

API_URL = "https://api.github.com/repos/o/r/pulls/9"
REPO_SLUG = "o/r"
PR = 9


class FakeProvider:
    def __init__(self):
        self.comments = []

    def publish_comment(self, text, **kwargs):
        self.comments.append(text)


@pytest.fixture()
def memory_dir(tmp_path, monkeypatch):
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


@pytest.fixture()
def provider(monkeypatch, memory_dir):
    fake = FakeProvider()
    monkeypatch.setattr(ga, "get_git_provider_with_context", lambda pr_url=None: fake)
    return fake


def _record_failures(n, repo=REPO_SLUG, pr=PR, command="review", error="boom"):
    for _ in range(n):
        rrs.record_review_run(repo, pr, command=command, outcome="failure",
                              error=error)


def _record_success(repo=REPO_SLUG, pr=PR):
    rrs.record_review_run(repo, pr, command="review", outcome="success")


def test_regular_notice_below_threshold(provider):
    _record_failures(1)
    assert ga._route_failure_notice(API_URL, provider, "regular failure") is True
    assert provider.comments == ["regular failure"]


def test_regular_notice_still_posts_on_second_failure(provider):
    _record_failures(2)
    ga._route_failure_notice(API_URL, provider, "regular failure")
    assert provider.comments == ["regular failure"]


def test_aggregate_notice_at_threshold_posts_once(provider):
    _record_failures(3, error="RuntimeError: quota exhausted")
    assert ga._route_failure_notice(API_URL, provider, "regular failure") is True
    assert len(provider.comments) == 1
    body = provider.comments[0]
    assert "keeps failing" in body
    assert "3 consecutive" in body
    assert "quota exhausted" in body
    assert "regular failure" not in body


def test_throttled_after_aggregate_notice(provider):
    _record_failures(3)
    ga._route_failure_notice(API_URL, provider, "regular failure")
    assert len(provider.comments) == 1
    # 4th and 5th failures: no new comments at all.
    _record_failures(2)
    assert ga._route_failure_notice(API_URL, provider, "regular failure") is False
    assert ga._route_failure_notice(API_URL, provider, "regular failure") is False
    assert len(provider.comments) == 1


def test_success_resets_streak_and_rearms_alert(provider):
    _record_failures(3)
    ga._route_failure_notice(API_URL, provider, "regular failure")
    assert len(provider.comments) == 1
    _record_success()
    # Below threshold again: regular notices resume, aggregate needs 3 new failures.
    _record_failures(2)
    ga._route_failure_notice(API_URL, provider, "regular failure")
    assert provider.comments[-1] == "regular failure"
    _record_failures(1)
    ga._route_failure_notice(API_URL, provider, "regular failure")
    assert "keeps failing" in provider.comments[-1]


def test_no_regular_body_means_silent_below_threshold(provider):
    """The manual-comment path passes regular_body=None: only the aggregate
    notice may post, so ordinary failures stay reaction-only."""
    _record_failures(1)
    assert ga._route_failure_notice(API_URL, provider, None) is False
    assert provider.comments == []
    _record_failures(2)
    assert ga._route_failure_notice(API_URL, provider, None) is True
    assert "keeps failing" in provider.comments[0]


def test_alert_scoped_per_pr(provider):
    _record_failures(3, pr=1)
    # PR 2 has no streak: only its regular notice may post.
    assert ga._route_failure_notice(
        "https://api.github.com/repos/o/r/pulls/2", provider, "regular") is True
    assert provider.comments == ["regular"]


def test_publish_retrigger_failure_uses_throttle(provider):
    _record_failures(3, error="model down")
    ga._publish_retrigger_failure(API_URL, REPO_SLUG, PR)
    assert len(provider.comments) == 1
    assert "keeps failing" in provider.comments[0]
    # Second retrigger failure inside the window: silent.
    _record_failures(1)
    ga._publish_retrigger_failure(API_URL, REPO_SLUG, PR)
    assert len(provider.comments) == 1


def test_publish_auto_command_failure_signature_and_throttle(provider, monkeypatch):
    monkeypatch.setattr(ga, "get_settings", lambda: type(
        "S", (), {"config": type("C", (), {"publish_output": True})()})())
    _record_failures(3)
    ga._publish_auto_command_failure(provider, ["/review"], api_url=API_URL)
    assert len(provider.comments) == 1
    assert "keeps failing" in provider.comments[0]


def test_non_review_failures_do_not_trigger_alert(provider):
    for _ in range(4):
        rrs.record_review_run(REPO_SLUG, PR, command="ask", outcome="failure",
                              error="boom")
    ga._route_failure_notice(API_URL, provider, "regular failure")
    assert provider.comments == ["regular failure"]
