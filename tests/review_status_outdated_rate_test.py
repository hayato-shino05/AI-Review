"""Unit tests for P1-4 (review result as commit status) and P1-7 (outdated rate).

Covers ``GithubProvider.publish_commit_status`` (mocked requester — no
network), the ``PRReviewer`` status hook gating, failure swallowing, the
status description helpers, and ``compute_outdated_rate`` on synthetic state.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/review_status_outdated_rate_test.py -v
"""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402
from github import GithubException  # noqa: E402

from pr_agent.config_loader import get_settings  # noqa: E402
from pr_agent.git_providers.github_provider import GithubProvider  # noqa: E402
from pr_agent.tools import pr_reviewer as pr  # noqa: E402
from pr_agent.tools.pr_reviewer import PRReviewer  # noqa: E402


# ---------------------------------------------------------------------------
# GithubProvider.publish_commit_status
# ---------------------------------------------------------------------------

class _FakeRequester:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def requestJsonAndCheck(self, method, url, input=None, parameters=None):
        self.calls.append({"method": method, "url": url, "input": input})
        if self.error is not None:
            raise self.error
        return {}, {"id": 1}


def _provider(requester=None, head_sha="abc123", repo="o/r"):
    provider = GithubProvider.__new__(GithubProvider)
    provider.repo = repo
    provider.pr_num = 7
    provider.base_url = "https://api.github.com"
    provider.last_commit_id = SimpleNamespace(sha=head_sha)
    provider.pr = SimpleNamespace(
        head=SimpleNamespace(sha=head_sha),
        html_url="https://github.com/o/r/pull/7",
        _requester=requester or _FakeRequester(),
    )
    return provider


class TestPublishCommitStatus:
    def test_posts_status_on_head_sha(self):
        requester = _FakeRequester()
        provider = _provider(requester)
        assert provider.publish_commit_status(
            state="success", context="ai-review/shino",
            description="3 findings (1 P0/P1)") is True
        assert len(requester.calls) == 1
        call = requester.calls[0]
        assert call["method"] == "POST"
        assert call["url"] == "https://api.github.com/repos/o/r/statuses/abc123"
        assert call["input"]["state"] == "success"
        assert call["input"]["context"] == "ai-review/shino"
        assert call["input"]["description"] == "3 findings (1 P0/P1)"
        assert call["input"]["target_url"] == "https://github.com/o/r/pull/7"

    def test_description_truncated_to_140(self):
        requester = _FakeRequester()
        provider = _provider(requester)
        provider.publish_commit_status("failure", "ctx", "x" * 300)
        assert len(requester.calls[0]["input"]["description"]) == 140

    def test_falls_back_to_last_commit_id(self):
        requester = _FakeRequester()
        provider = _provider(requester)
        provider.pr.head = SimpleNamespace(sha="")
        assert provider.publish_commit_status("success", "ctx", "ok") is True
        assert requester.calls[0]["url"].endswith("/statuses/abc123")

    def test_no_head_sha_returns_false(self):
        requester = _FakeRequester()
        provider = _provider(requester, head_sha="")
        provider.pr.head = SimpleNamespace(sha="")
        provider.last_commit_id = None
        assert provider.publish_commit_status("success", "ctx", "ok") is False
        assert requester.calls == []

    def test_api_error_returns_false_not_raise(self):
        provider = _provider(_FakeRequester(error=GithubException(500, "boom")))
        assert provider.publish_commit_status("failure", "ctx", "err") is False


# ---------------------------------------------------------------------------
# PRReviewer._publish_review_commit_status
# ---------------------------------------------------------------------------

def _reviewer(provider=None, prediction="review: ok", findings=None):
    reviewer = PRReviewer.__new__(PRReviewer)
    reviewer.git_provider = provider if provider is not None else SimpleNamespace(repo="o/r", pr_num=7)
    reviewer.prediction = prediction
    reviewer._review_status_findings = findings
    return reviewer


@pytest.fixture()
def status_flag():
    settings = get_settings()
    previous = settings.pr_reviewer.get("review_status_check_enabled", False)
    yield settings
    settings.set("pr_reviewer.review_status_check_enabled", previous)


class TestReviewCommitStatusHook:
    def test_disabled_by_default_posts_nothing(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", False)
        calls = []
        provider = SimpleNamespace(
            publish_commit_status=lambda **kw: calls.append(kw) or True)
        reviewer = _reviewer(provider)
        reviewer._publish_review_commit_status(review_failed=False, review_error=None)
        assert calls == []

    def test_success_status_with_findings_summary(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)
        calls = []
        provider = SimpleNamespace(
            publish_commit_status=lambda **kw: calls.append(kw) or True)
        findings = [
            {"issue_header": "Null deref", "issue_content": "crash when user is None"},
            {"issue_header": "Typo", "issue_content": "recieve should be receive"},
            {"issue_header": "Missing doc", "issue_content": "function lacks docs"},
        ]
        reviewer = _reviewer(provider, findings=findings)
        reviewer._publish_review_commit_status(review_failed=False, review_error=None)
        assert len(calls) == 1
        assert calls[0]["state"] == "success"
        assert calls[0]["context"] == "ai-review/shino"
        assert calls[0]["description"] == "3 findings (1 P0/P1)"

    def test_no_findings_description(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)
        calls = []
        provider = SimpleNamespace(
            publish_commit_status=lambda **kw: calls.append(kw) or True)
        reviewer = _reviewer(provider, findings=[])
        reviewer._publish_review_commit_status(review_failed=False, review_error=None)
        assert calls[0]["description"] == "No findings"

    def test_failure_status_uses_error_type_only(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)
        calls = []
        provider = SimpleNamespace(
            publish_commit_status=lambda **kw: calls.append(kw) or True)
        reviewer = _reviewer(provider)
        reviewer._publish_review_commit_status(
            review_failed=True, review_error=RuntimeError("secret detail"))
        assert calls[0]["state"] == "failure"
        assert calls[0]["description"] == "Review failed (RuntimeError)"
        assert "secret detail" not in calls[0]["description"]

    def test_no_prediction_posts_nothing(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)
        calls = []
        provider = SimpleNamespace(
            publish_commit_status=lambda **kw: calls.append(kw) or True)
        reviewer = _reviewer(provider, prediction=None)
        reviewer._publish_review_commit_status(review_failed=False, review_error=None)
        assert calls == []

    def test_provider_without_method_is_noop(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)
        reviewer = _reviewer(SimpleNamespace(repo="o/r", pr_num=7))
        reviewer._publish_review_commit_status(review_failed=True, review_error=ValueError("x"))

    def test_provider_exception_is_swallowed(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)

        def boom(**kw):
            raise RuntimeError("api down")

        reviewer = _reviewer(SimpleNamespace(repo="o/r", pr_num=7, publish_commit_status=boom))
        reviewer._publish_review_commit_status(review_failed=False, review_error=None)  # must not raise

    def test_rejected_status_only_warns(self, status_flag):
        status_flag.set("pr_reviewer.review_status_check_enabled", True)
        provider = SimpleNamespace(publish_commit_status=lambda **kw: False)
        reviewer = _reviewer(provider)
        reviewer._publish_review_commit_status(review_failed=False, review_error=None)  # must not raise


# ---------------------------------------------------------------------------
# Outdated rate (P1-7)
# ---------------------------------------------------------------------------

def _finding(state):
    return {"finding_id": state, "state": state, "path": "a.py", "body": "**H**\n\nx"}


class TestComputeOutdatedRate:
    def test_mixed_state(self):
        state = {"findings": [_finding("ACTIVE"), _finding("RESOLVED"),
                              _finding("RESOLVED"), _finding("ACTIVE")]}
        rate, resolved, total = pr.compute_outdated_rate(state)
        assert rate == 0.5
        assert (resolved, total) == (2, 4)

    def test_all_resolved_and_all_active(self):
        assert pr.compute_outdated_rate({"findings": [_finding("RESOLVED")]})[0] == 1.0
        assert pr.compute_outdated_rate({"findings": [_finding("ACTIVE")]})[0] == 0.0

    def test_empty_or_invalid_returns_none(self):
        assert pr.compute_outdated_rate(None) is None
        assert pr.compute_outdated_rate({}) is None
        assert pr.compute_outdated_rate({"findings": []}) is None
        assert pr.compute_outdated_rate({"findings": "nope"}) is None


class _FakeLogger:
    def __init__(self):
        self.infos = []
        self.warnings = []

    def info(self, msg, **kw):
        self.infos.append(msg)

    def warning(self, msg, **kw):
        self.warnings.append(msg)


class TestOutdatedRateLog:
    def test_log_line_format(self, monkeypatch):
        logger = _FakeLogger()
        monkeypatch.setattr(pr, "get_logger", lambda: logger)
        reviewer = _reviewer(SimpleNamespace(repo="o/r", pr_num=7))
        reviewer._review_state_result = SimpleNamespace(state={
            "findings": [_finding("RESOLVED"), _finding("ACTIVE"), _finding("RESOLVED"),
                         _finding("ACTIVE")],
        })
        reviewer._log_outdated_rate()
        assert len(logger.infos) == 1
        line = logger.infos[0]
        assert line.startswith("OUTDATED_RATE repo=o/r pr=7 ")
        assert "rate=0.50" in line
        assert "resolved=2" in line and "total=4" in line

    def test_no_state_logs_nothing(self, monkeypatch):
        logger = _FakeLogger()
        monkeypatch.setattr(pr, "get_logger", lambda: logger)
        reviewer = _reviewer()
        reviewer._review_state_result = None
        reviewer._log_outdated_rate()
        assert logger.infos == []

    def test_logger_failure_swallowed(self, monkeypatch):
        class Boom:
            def info(self, *a, **k):
                raise RuntimeError("log sink down")

            def warning(self, *a, **k):
                pass

        monkeypatch.setattr(pr, "get_logger", lambda: Boom())
        reviewer = _reviewer(SimpleNamespace(repo="o/r", pr_num=7))
        reviewer._review_state_result = SimpleNamespace(state={"findings": [_finding("RESOLVED")]})
        reviewer._log_outdated_rate()  # must not raise


class TestStatusHelpers:
    def test_summary_counts_blocking(self):
        issues = [
            {"issue_header": "[P1] crash", "issue_content": "x"},
            {"issue_header": "Nit", "issue_content": "typo here"},
        ]
        assert pr._review_status_findings_summary(issues) == (2, 1)
        assert pr._review_status_findings_summary("notalist") == (0, 0)
        assert pr._review_status_findings_summary(None) == (0, 0)

    def test_description_variants(self):
        assert pr._review_status_description(0, 0) == "No findings"
        assert pr._review_status_description(3, 1) == "3 findings (1 P0/P1)"
        assert pr._review_status_description(2, 0) == "2 findings"
