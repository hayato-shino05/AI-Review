"""Unit tests for P1-3 conservative auto-approve.

Covers the ``PRReviewer`` policy gates (``_auto_approve_block_reason`` /
``_maybe_auto_approve``), the per-repo rate-limit state helpers, and the
``GithubProvider.approve_pull_request`` / ``is_pr_draft`` additions. All
provider interaction is mocked - no network.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/auto_approve_test.py -v
"""
import datetime
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.config_loader import get_settings  # noqa: E402
from pr_agent.git_providers.git_provider import GitProvider  # noqa: E402
from pr_agent.git_providers.github_provider import GithubProvider  # noqa: E402
from pr_agent.tools import pr_reviewer as pr  # noqa: E402
from pr_agent.tools.pr_reviewer import PRReviewer  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

@pytest.fixture()
def memory_dir(tmp_path, monkeypatch):
    """Point repo_memory at a tmp dir so the rate-limit state file is isolated."""
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path))
    return tmp_path


@pytest.fixture()
def auto_approve_settings(memory_dir):
    """Enable the flag for the test and restore every touched setting after."""
    settings = get_settings()
    keys = [
        ("github_app.auto_approve_enabled", settings.github_app.get("auto_approve_enabled", False)),
        ("github_app.auto_approve_max_severity", settings.github_app.get("auto_approve_max_severity", "P3")),
        ("github_app.auto_approve_repos", settings.github_app.get("auto_approve_repos", [])),
        ("config.publish_output", settings.config.get("publish_output", True)),
    ]
    yield settings
    for key, previous in keys:
        settings.set(key, previous)


def _enable(settings, **overrides):
    settings.set("github_app.auto_approve_enabled", True)
    settings.set("config.publish_output", True)
    for key, value in overrides.items():
        settings.set(f"github_app.{key}", value)


def _provider(*, approve_result=True, draft=False, repo="o/r", approve_error=None):
    calls = []

    def approve(body=""):
        calls.append(body)
        if approve_error is not None:
            raise approve_error
        return approve_result

    return SimpleNamespace(
        repo=repo,
        pr_num=7,
        pr_url="https://github.com/o/r/pull/7",
        is_pr_draft=lambda: draft,
        approve_pull_request=approve,
        _approve_calls=calls,
    )


def _reviewer(provider=None, *, findings=None, prediction="review: ok", **attrs):
    reviewer = PRReviewer.__new__(PRReviewer)
    reviewer.git_provider = provider if provider is not None else _provider()
    reviewer.prediction = prediction
    reviewer._review_status_findings = findings if findings is not None else []
    reviewer.incremental = SimpleNamespace(is_incremental=False)
    reviewer.remaining_files_list = []
    reviewer.partial_files_list = []
    reviewer.review_failed_chunk_count = 0
    for key, value in attrs.items():
        setattr(reviewer, key, value)
    return reviewer


def _finding(header="[P2] Possible issue", content="the value may be unset",
             verdict="CONFIRMED"):
    issue = {"issue_header": header, "issue_content": content}
    if verdict is not None:
        issue["verification"] = {"verdict": verdict, "confidence": 0.9}
    return issue


# ---------------------------------------------------------------------------
# Policy matrix
# ---------------------------------------------------------------------------

class TestAutoApprovePolicy:
    def test_disabled_by_default_never_approves(self, auto_approve_settings):
        get_settings().set("github_app.auto_approve_enabled", False)
        provider = _provider()
        reviewer = _reviewer(provider)
        reviewer._maybe_auto_approve(review_failed=False)
        assert provider._approve_calls == []

    def test_clean_review_approves_with_transparency_body(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        reviewer = _reviewer(provider, findings=[])
        reviewer._maybe_auto_approve(review_failed=False)
        assert len(provider._approve_calls) == 1
        assert "Auto-approved" in provider._approve_calls[0]
        # rate-limit state was persisted under the tmp repo_memory dir
        state = pr._read_auto_approve_state()
        assert "o/r" in state

    def test_p1_finding_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        reviewer = _reviewer(provider, findings=[_finding("[P1] Null deref", "crash on None")])
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None
        reviewer._maybe_auto_approve(review_failed=False)
        assert provider._approve_calls == []

    def test_p0_finding_blocks(self, auto_approve_settings):
        _enable(get_settings())
        reviewer = _reviewer(findings=[_finding("[P0] Data loss", "drops the table")])
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_low_finding_without_verdict_blocks(self, auto_approve_settings):
        _enable(get_settings())
        reviewer = _reviewer(findings=[_finding(verdict=None)])
        reason = reviewer._auto_approve_block_reason(review_failed=False)
        assert reason == "finding is not verifier-confirmed"

    def test_low_finding_unconfirmed_verdict_blocks(self, auto_approve_settings):
        _enable(get_settings())
        reviewer = _reviewer(findings=[_finding(verdict="INSUFFICIENT_EVIDENCE")])
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_confirmed_p2_p3_findings_allow(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        findings = [
            _finding("[P2] Missing doc", "function lacks docs"),
            _finding("[P3] Typo", "recieve -> receive"),
        ]
        reviewer = _reviewer(provider, findings=findings)
        assert reviewer._auto_approve_block_reason(review_failed=False) is None
        reviewer._maybe_auto_approve(review_failed=False)
        assert len(provider._approve_calls) == 1

    def test_draft_pr_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider(draft=True)
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None
        reviewer._maybe_auto_approve(review_failed=False)
        assert provider._approve_calls == []

    def test_unknown_draft_status_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        provider.is_pr_draft = lambda: None
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_missing_draft_method_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        del provider.is_pr_draft
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_review_failed_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=True) is not None
        reviewer._maybe_auto_approve(review_failed=True)
        assert provider._approve_calls == []

    def test_no_prediction_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        reviewer = _reviewer(provider, prediction=None)
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_publish_output_off_blocks(self, auto_approve_settings):
        _enable(get_settings())
        get_settings().set("config.publish_output", False)
        reviewer = _reviewer()
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_incremental_review_blocks(self, auto_approve_settings):
        _enable(get_settings())
        reviewer = _reviewer(incremental=SimpleNamespace(is_incremental=True))
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_failed_chunks_block(self, auto_approve_settings):
        _enable(get_settings())
        reviewer = _reviewer(review_failed_chunk_count=1)
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_unreviewed_files_block(self, auto_approve_settings):
        _enable(get_settings())
        reviewer = _reviewer(remaining_files_list=["big.py"])
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None
        reviewer = _reviewer(partial_files_list=["big.py"])
        assert reviewer._auto_approve_block_reason(review_failed=False) is not None

    def test_allowlist_blocks_other_repo(self, auto_approve_settings):
        _enable(get_settings(), auto_approve_repos=["someone/else"])
        reviewer = _reviewer(_provider(repo="o/r"))
        reason = reviewer._auto_approve_block_reason(review_failed=False)
        assert "auto_approve_repos" in reason

    def test_allowlist_permits_listed_repo(self, auto_approve_settings):
        _enable(get_settings(), auto_approve_repos=["o/r"])
        provider = _provider(repo="o/r")
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) is None
        reviewer._maybe_auto_approve(review_failed=False)
        assert len(provider._approve_calls) == 1

    def test_provider_without_approve_blocks(self, auto_approve_settings):
        _enable(get_settings())
        provider = SimpleNamespace(
            repo="o/r", pr_url="u", is_pr_draft=lambda: False)
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) == "provider cannot approve"
        reviewer._maybe_auto_approve(review_failed=False)  # must not raise

    def test_provider_rejection_is_swallowed(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider(approve_result=False)
        reviewer = _reviewer(provider)
        reviewer._maybe_auto_approve(review_failed=False)  # must not raise
        # no rate-limit state recorded for a rejected approval
        state_path = pr._auto_approve_state_path()
        assert not state_path.exists() or "o/r" not in json.loads(state_path.read_text())

    def test_provider_exception_is_swallowed(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider(approve_error=RuntimeError("api down"))
        reviewer = _reviewer(provider)
        reviewer._maybe_auto_approve(review_failed=False)  # must not raise


# ---------------------------------------------------------------------------
# Rate limit
# ---------------------------------------------------------------------------

class TestAutoApproveRateLimit:
    def test_second_approval_within_hour_blocked(self, auto_approve_settings):
        _enable(get_settings())
        provider = _provider()
        reviewer = _reviewer(provider)
        reviewer._maybe_auto_approve(review_failed=False)
        reviewer._maybe_auto_approve(review_failed=False)
        assert len(provider._approve_calls) == 1
        reason = reviewer._auto_approve_block_reason(review_failed=False)
        assert "rate limit" in reason

    def test_approval_after_window_allowed(self, auto_approve_settings):
        _enable(get_settings())
        now = datetime.datetime.now(datetime.timezone.utc)
        old = (now - datetime.timedelta(seconds=3700)).isoformat().replace("+00:00", "Z")
        state = {"o/r": {"last_approved_at": old, "pr_url": "u"}}
        pr._auto_approve_state_path().parent.mkdir(parents=True, exist_ok=True)
        pr._auto_approve_state_path().write_text(json.dumps(state))
        provider = _provider()
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) is None
        reviewer._maybe_auto_approve(review_failed=False)
        assert len(provider._approve_calls) == 1

    def test_rate_limit_is_per_repo(self, auto_approve_settings):
        _enable(get_settings())
        now = datetime.datetime.now(datetime.timezone.utc)
        state = {"other/repo": {"last_approved_at": now.isoformat()}}
        pr._auto_approve_state_path().parent.mkdir(parents=True, exist_ok=True)
        pr._auto_approve_state_path().write_text(json.dumps(state))
        provider = _provider(repo="o/r")
        reviewer = _reviewer(provider)
        assert reviewer._auto_approve_block_reason(review_failed=False) is None

    def test_corrupt_state_treated_as_empty(self, auto_approve_settings):
        _enable(get_settings())
        path = pr._auto_approve_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json")
        assert pr._read_auto_approve_state() == {}
        provider = _provider()
        reviewer = _reviewer(provider)
        reviewer._maybe_auto_approve(review_failed=False)
        assert len(provider._approve_calls) == 1

    def test_state_roundtrip(self, auto_approve_settings):
        now = datetime.datetime.now(datetime.timezone.utc)
        assert pr._record_auto_approve("o/r", now, pr_url="u") is True
        state = pr._read_auto_approve_state()
        assert state["o/r"]["pr_url"] == "u"
        assert pr._auto_approve_rate_limited(state, "o/r", now) is True
        later = now + datetime.timedelta(seconds=3601)
        assert pr._auto_approve_rate_limited(state, "o/r", later) is False
        assert pr._auto_approve_rate_limited(state, "x/y", now) is False


# ---------------------------------------------------------------------------
# Provider additions
# ---------------------------------------------------------------------------

class _FakeReview:
    def __init__(self, state="APPROVED"):
        self.state = state


class TestGithubProviderApprove:
    def _provider(self, draft=False, review_state="APPROVED", error=None):
        provider = GithubProvider.__new__(GithubProvider)
        provider.repo = "o/r"
        provider.pr_num = 7
        provider.pr_url = "https://github.com/o/r/pull/7"
        calls = []

        def create_review(**kwargs):
            calls.append(kwargs)
            if error is not None:
                raise error
            return _FakeReview(review_state)

        provider.pr = SimpleNamespace(draft=draft, create_review=create_review)
        provider._calls = calls
        return provider

    def test_approve_posts_approve_event_with_body(self):
        provider = self._provider()
        assert provider.approve_pull_request(body="policy note") is True
        assert provider._calls == [{"event": "APPROVE", "body": "policy note"}]

    def test_approve_without_body_omits_it(self):
        provider = self._provider()
        assert provider.approve_pull_request() is True
        assert provider._calls == [{"event": "APPROVE"}]

    def test_approve_non_approved_state_returns_false(self):
        provider = self._provider(review_state="COMMENTED")
        assert provider.approve_pull_request() is False

    def test_approve_api_error_returns_false(self):
        from github import GithubException
        provider = self._provider(error=GithubException(403, "self approval"))
        assert provider.approve_pull_request() is False

    def test_is_pr_draft_reads_flag(self):
        assert self._provider(draft=True).is_pr_draft() is True
        assert self._provider(draft=False).is_pr_draft() is False

    def test_is_pr_draft_none_when_unavailable(self):
        provider = GithubProvider.__new__(GithubProvider)
        provider.pr = None
        assert provider.is_pr_draft() is None
        provider.pr = SimpleNamespace()  # no draft attr
        assert provider.is_pr_draft() is None


class TestGitProviderDefaults:
    def test_defaults(self):
        # GitProvider is abstract; the defaults ignore ``self`` entirely.
        assert GitProvider.approve_pull_request(object()) is False
        assert GitProvider.is_pr_draft(object()) is None
