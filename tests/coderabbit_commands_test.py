"""Tests for the CodeRabbit-parity local commands (Agent A batch).

Covers ``pr_agent.algo.pr_pause_state`` CRUD + fail-open behavior, the
``github_app`` interception of /pause|/ignore|/resume|/rate*|/limits|/quota|
/repo-config|/resolve, the auto-command pause gate, ``/review full`` delta bypass,
and /rate + /repo-config comment formatting. No network, no LLM — providers,
agents and stores are faked or redirected to ``tmp_path`` via
``AI_REVIEW_REPO_MEMORY``.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/coderabbit_commands_test.py -v
"""
import asyncio
import json
import sys
import time
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import circuit_state, pr_pause_state, repo_review_config  # noqa: E402
from pr_agent.servers import github_app as ga  # noqa: E402

SLUG = "acme/widgets"
PR_NUM = 7
PR_URL = f"https://api.github.com/repos/{SLUG}/pulls/{PR_NUM}"


@pytest.fixture()
def memory_root(tmp_path, monkeypatch):
    """Redirect repo_memory (pause state, run store, circuit state) to tmp."""
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


def _cmd_body(text: str, *, user_type: str = "User", login: str = "alice",
              association: str = "MEMBER") -> dict:
    return {
        "action": "created",
        "comment": {
            "id": 99,
            "body": text,
            "user": {"login": login, "type": user_type},
            "author_association": association,
            "pull_request_url": PR_URL,
        },
        "issue": {"number": PR_NUM, "title": "t",
                  "pull_request": {"url": PR_URL}},
        "pull_request": {"url": PR_URL, "number": PR_NUM},
        "repository": {"full_name": SLUG},
        "sender": {"login": login, "type": user_type},
    }


class _FakeProvider:
    def __init__(self, *, files=None, thread_ids=None, resolved=None,
                 iter_threads=None):
        self.published = []
        self.files = files or {}
        self.thread_ids = thread_ids or []
        self.resolved_calls = []
        self._resolved = resolved if resolved is not None else len(self.thread_ids)
        self._iter_threads = iter_threads or []

    def publish_comment(self, text, **kwargs):
        self.published.append(text)

    def add_eyes_reaction(self, comment_id, disable_eyes=False):
        pass

    def react_to_outcome(self, comment_id, succeeded):
        pass

    def set_command_actor(self, actor):
        pass

    def get_repo_file_content(self, path):
        return self.files.get(path, "")

    def agent_review_thread_ids(self, max_threads=50):
        return list(self.thread_ids)[:max_threads]

    def iter_agent_review_thread_roots(self):
        return iter(self._iter_threads)

    def resolve_review_threads(self, thread_ids, max_threads=20):
        self.resolved_calls.append((list(thread_ids), max_threads))
        return min(self._resolved, len(thread_ids))


# --- pr_pause_state -----------------------------------------------------------


class TestPauseState:
    def test_pause_is_resume_roundtrip(self, memory_root):
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert pr_pause_state.pause(SLUG, PR_NUM, by="alice")
        assert pr_pause_state.is_paused(SLUG, PR_NUM)
        entry = pr_pause_state.list_paused()[f"{SLUG}#{PR_NUM}"]
        assert entry["paused_by"] == "alice"
        assert isinstance(entry["paused_at"], float)
        assert pr_pause_state.resume(SLUG, PR_NUM)
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert pr_pause_state.list_paused() == {}

    def test_resume_idempotent_when_not_paused(self, memory_root):
        assert pr_pause_state.resume(SLUG, PR_NUM)

    def test_key_format_and_scoping(self, memory_root):
        pr_pause_state.pause(SLUG, PR_NUM)
        pr_pause_state.pause("other/repo", PR_NUM)
        pr_pause_state.pause(SLUG, 8)
        paused = pr_pause_state.list_paused()
        assert set(paused) == {f"{SLUG}#{PR_NUM}", f"other/repo#{PR_NUM}",
                               f"{SLUG}#8"}
        assert pr_pause_state.is_paused(SLUG, PR_NUM)
        assert not pr_pause_state.is_paused("acme/other", PR_NUM)

    def test_invalid_inputs_fail_open(self, memory_root):
        assert not pr_pause_state.pause("", PR_NUM)
        assert not pr_pause_state.pause(SLUG, None)
        assert not pr_pause_state.pause(SLUG, "abc")
        assert not pr_pause_state.pause("noslash", PR_NUM)
        assert not pr_pause_state.is_paused("", PR_NUM)
        assert not pr_pause_state.is_paused(SLUG, 0)

    def test_corrupt_file_reads_as_empty(self, memory_root):
        path = pr_pause_state.paused_prs_path()
        path.write_text("{not json!!!", encoding="utf-8")
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert pr_pause_state.list_paused() == {}
        # A subsequent pause still works (load-degrades-to-empty then writes).
        assert pr_pause_state.pause(SLUG, PR_NUM)
        assert pr_pause_state.is_paused(SLUG, PR_NUM)

    def test_non_dict_json_reads_as_empty(self, memory_root):
        path = pr_pause_state.paused_prs_path()
        path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        assert pr_pause_state.list_paused() == {}
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)

    def test_unwritable_state_fails_open(self, memory_root):
        # A directory where the JSON file should be makes writes fail.
        pr_pause_state.paused_prs_path().mkdir()
        assert not pr_pause_state.pause(SLUG, PR_NUM)
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert pr_pause_state.resume(SLUG, PR_NUM) is True  # idempotent: nothing to clear


# --- command matching ----------------------------------------------------------


class TestStateCommandMatching:
    def test_non_commands_return_none(self):
        provider = _FakeProvider()
        for text in ("/review", "/checks", "/remember foo", "/help",
                     "please /pause this", "/pauses", "/configured",
                     "/config"):  # legacy PRConfig command — must pass through
            body = _cmd_body(text)
            assert ga._handle_state_command(
                body, PR_URL, text, provider) is None, text
        assert provider.published == []

    def test_pause_requires_member_association(self, memory_root):
        provider = _FakeProvider()
        body = _cmd_body("/pause", association="NONE")
        assert ga._handle_state_command(body, PR_URL, "/pause", provider) is True
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert provider.published == []

    def test_pause_bot_author_ignored(self, memory_root):
        provider = _FakeProvider()
        body = _cmd_body("/pause", user_type="Bot", login="depbot[bot]")
        assert ga._handle_state_command(body, PR_URL, "/pause", provider) is True
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert provider.published == []

    def test_pause_posts_confirmation(self, memory_root):
        provider = _FakeProvider()
        body = _cmd_body("/PAUSE")  # case-insensitive
        assert ga._handle_state_command(body, PR_URL, "/PAUSE", provider) is True
        assert pr_pause_state.is_paused(SLUG, PR_NUM)
        assert len(provider.published) == 1
        assert "paused" in provider.published[0].lower()
        entry = pr_pause_state.list_paused()[f"{SLUG}#{PR_NUM}"]
        assert entry["paused_by"] == "alice"

    def test_ignore_is_pause_alias(self, memory_root):
        provider = _FakeProvider()
        body = _cmd_body("/ignore")
        assert ga._handle_state_command(body, PR_URL, "/ignore", provider) is True
        assert pr_pause_state.is_paused(SLUG, PR_NUM)
        assert "paused" in provider.published[0].lower()

    def test_resume_clears_and_confirms(self, memory_root):
        pr_pause_state.pause(SLUG, PR_NUM, by="alice")
        provider = _FakeProvider()
        body = _cmd_body("/resume")
        assert ga._handle_state_command(body, PR_URL, "/resume", provider) is True
        assert not pr_pause_state.is_paused(SLUG, PR_NUM)
        assert "resumed" in provider.published[0].lower()

    def test_resume_when_not_paused_still_confirms(self, memory_root):
        provider = _FakeProvider()
        body = _cmd_body("/resume")
        ga._handle_state_command(body, PR_URL, "/resume", provider)
        assert "resumed" in provider.published[0].lower()

    def test_pause_state_write_failure_posts_warning(self, memory_root):
        pr_pause_state.paused_prs_path().mkdir()  # writes now fail
        provider = _FakeProvider()
        body = _cmd_body("/pause")
        assert ga._handle_state_command(body, PR_URL, "/pause", provider) is True
        assert "Could not" in provider.published[0]

    def test_rate_variants_all_match(self, memory_root, monkeypatch):
        monkeypatch.setattr(circuit_state, "load_state",
                            lambda: {"models": {}})
        monkeypatch.setattr(ga.review_run_store, "recent_runs_for_pr",
                            lambda *a, **k: [])
        for text in ("/rate", "/RATE", "/rate-limit", "/limits", "/quota"):
            provider = _FakeProvider()
            body = _cmd_body(text)
            assert ga._handle_state_command(
                body, PR_URL, text, provider) is True, text
            assert len(provider.published) == 1
            assert "shino-rate:" in provider.published[0]

    def test_config_and_resolve_match(self, memory_root):
        provider = _FakeProvider()
        for text in ("/repo-config", "/configuration", "/resolve"):
            body = _cmd_body(text)
            # resolve is gated; give it MEMBER (default). config is open.
            assert ga._handle_state_command(
                body, PR_URL, text, provider) is True, text


# --- /rate formatting ----------------------------------------------------------


class TestRateCommand:
    def _run(self, provider, monkeypatch, state=None, runs=None):
        monkeypatch.setattr(circuit_state, "load_state",
                            lambda: state if state is not None else {"models": {}})
        monkeypatch.setattr(ga.review_run_store, "recent_runs_for_pr",
                            lambda *a, **k: runs or [])
        body = _cmd_body("/rate")
        ga._handle_state_command(body, PR_URL, "/rate", provider)
        return provider.published[0]

    def test_open_circuit_breakers_listed(self, memory_root, monkeypatch):
        now = time.time()
        state = {"models": {
            "gpt-x": {"kind": "rate_limit", "opened_at": now - 10,
                      "cooldown": 180},
            "old-model": {"kind": "timeout", "opened_at": now - 500,
                          "cooldown": 90},
            "not-a-dict": "junk",
        }}
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch, state=state)
        assert "`gpt-x`" in text and "rate_limit" in text
        assert "old-model" not in text  # cooldown expired
        assert f"shino-rate:{SLUG}#{PR_NUM}" in text

    def test_run_stats_counts_and_avg(self, memory_root, monkeypatch):
        # /rate averages only runs with duration_s > 0: (10+20+6)/3 = 12s;
        # counting the zero-duration run would give 9s.
        runs = [
            {"outcome": "success", "duration_s": 10.0},
            {"outcome": "success", "duration_s": 20.0},
            {"outcome": "failure", "duration_s": 6.0},
            {"outcome": "failure", "duration_s": 0},
        ]
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch, runs=runs)
        assert "2 success" in text and "2 failure" in text
        assert "avg 12s" in text
        assert "none open" in text

    def test_run_stats_no_positive_durations_omits_avg(self, memory_root, monkeypatch):
        runs = [
            {"outcome": "failure", "duration_s": 0},
            {"outcome": "failure"},
        ]
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch, runs=runs)
        assert "2 failure" in text
        assert "avg" not in text

    def test_no_runs_no_breakers(self, memory_root, monkeypatch):
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch)
        assert "no recorded runs" in text
        assert "Circuit breakers: none open" in text

    def test_circuit_state_failure_still_comments(self, memory_root, monkeypatch):
        def _boom():
            raise RuntimeError("disk gone")
        monkeypatch.setattr(circuit_state, "load_state", _boom)
        monkeypatch.setattr(ga.review_run_store, "recent_runs_for_pr",
                            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch)
        assert "shino-rate:" in text


# --- /repo-config -------------------------------------------------------------------


class TestConfigCommand:
    def _run(self, provider, monkeypatch, cfg, filename):
        monkeypatch.setattr(repo_review_config, "load_repo_review_config",
                            lambda repo="", source=None: cfg)
        monkeypatch.setattr(ga, "_repo_config_file", lambda p: filename)
        body = _cmd_body("/repo-config")
        ga._handle_state_command(body, PR_URL, "/repo-config", provider)
        return provider.published[0]

    def test_absent_config_says_defaults(self, memory_root, monkeypatch):
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch, {}, "")
        assert "defaults apply" in text
        assert "autoReview" in text

    def test_present_config_renders_json_and_features(self, memory_root, monkeypatch):
        cfg = {
            "strictness": 2,
            "autoReview": ["open", "push"],
            "oncePerPr": True,
            "commentRouting": {"inlineMinSeverity": "P1",
                               "maxInlineFindings": 5},
            "autoEffort": True,
            "pathFilters": {"include": ["src/**"], "exclude": ["*.snap"]},
            "pathInstructions": [{"path": "src/**", "instructions": "x"}],
            "maxFiles": 50,
        }
        provider = _FakeProvider()
        text = self._run(provider, monkeypatch, cfg, ".shino-review.json")
        assert "```json" in text
        assert '"strictness": 2' in text
        assert "open, push" in text
        assert "oncePerPr`: on" in text
        assert "commentRouting" in text and "P1" in text
        assert "autoEffort" in text
        assert "pathFilters" in text and "pathInstructions" in text
        assert "maxFiles" in text
        # The comment must stay bounded (GitHub limit is 65536 chars; the
        # handler caps it well below that).
        assert len(text) <= 5000

    def test_repo_config_file_probe_remote(self, memory_root):
        provider = _FakeProvider(files={".shino-review.json": '{"strictness": 1}'})
        assert ga._repo_config_file(provider) == ".shino-review.json"
        provider2 = _FakeProvider(files={})
        assert ga._repo_config_file(provider2) == ""

    def test_repo_config_file_probe_local_root(self, memory_root, monkeypatch, tmp_path):
        root = tmp_path / "checkout"
        root.mkdir()
        (root / ".shino-review.json").write_text("{}")
        provider = _FakeProvider()
        provider.repo_path = str(root)
        monkeypatch.delenv("SHINO_REVIEW_CONFIG_ROOT", raising=False)
        assert ga._repo_config_file(provider) == ".shino-review.json"


# --- /resolve ------------------------------------------------------------------


class TestResolveCommand:
    def test_resolves_agent_threads(self, memory_root):
        provider = _FakeProvider(thread_ids=["t1", "t2", "t3"])
        body = _cmd_body("/resolve")
        assert ga._handle_state_command(body, PR_URL, "/resolve", provider) is True
        (ids, max_threads), = provider.resolved_calls
        assert ids == ["t1", "t2", "t3"]
        assert isinstance(max_threads, int) and 0 < max_threads <= 100
        assert "Resolved 3 of 3" in provider.published[0]

    def test_resolve_caps_thread_count(self, memory_root):
        provider = _FakeProvider(thread_ids=[f"t{i}" for i in range(120)])
        body = _cmd_body("/resolve")
        ga._handle_state_command(body, PR_URL, "/resolve", provider)
        (ids, _), = provider.resolved_calls
        assert 0 < len(ids) < 120

    def test_resolve_partial_count(self, memory_root):
        provider = _FakeProvider(thread_ids=["t1", "t2"], resolved=1)
        body = _cmd_body("/resolve")
        ga._handle_state_command(body, PR_URL, "/resolve", provider)
        assert "Resolved 1 of 2" in provider.published[0]

    def test_no_threads_message(self, memory_root):
        provider = _FakeProvider(thread_ids=[])
        body = _cmd_body("/resolve")
        ga._handle_state_command(body, PR_URL, "/resolve", provider)
        assert provider.resolved_calls == []
        assert "No open review threads" in provider.published[0]

    def test_resolve_requires_association(self, memory_root):
        provider = _FakeProvider(thread_ids=["t1"])
        body = _cmd_body("/resolve", association="NONE")
        assert ga._handle_state_command(body, PR_URL, "/resolve", provider) is True
        assert provider.resolved_calls == []
        assert provider.published == []

    def test_resolve_bot_ignored(self, memory_root):
        provider = _FakeProvider(thread_ids=["t1"])
        body = _cmd_body("/resolve", user_type="Bot", login="bot")
        ga._handle_state_command(body, PR_URL, "/resolve", provider)
        assert provider.resolved_calls == []

    def test_resolve_falls_back_to_key_issue_iterator(self, memory_root):
        class _IterOnly(_FakeProvider):
            agent_review_thread_ids = None
        provider = _IterOnly(
            thread_ids=[],
            iter_threads=[{"thread_id": "k1"}, {"thread_id": "k2"}])
        body = _cmd_body("/resolve")
        ga._handle_state_command(body, PR_URL, "/resolve", provider)
        (ids, max_threads), = provider.resolved_calls
        assert ids == ["k1", "k2"]
        assert isinstance(max_threads, int) and 0 < max_threads <= 100

    def test_resolve_provider_without_support_is_silent(self, memory_root):
        class _NoResolve(_FakeProvider):
            agent_review_thread_ids = None
            iter_agent_review_thread_roots = None
            resolve_review_threads = None
        provider = _NoResolve(thread_ids=["t1"])
        body = _cmd_body("/resolve")
        assert ga._handle_state_command(body, PR_URL, "/resolve", provider) is True
        assert provider.published == []


# --- /review full ---------------------------------------------------------------


class TestFullReviewCommand:
    @pytest.mark.parametrize("text,expected", [
        ("/review full", "/review"),
        ("/review full m3", "/review m3"),
        ("/REVIEW FULL", "/review"),
        ("/full", "/review"),
        ("/full review", "/review"),
        ("/Full please", "/review please"),
        ("/review", "/review"),
        ("/review deeper", "/review deeper"),
        ("/review fullscreen", "/review fullscreen"),
        ("/describe full", "/describe full"),
    ])
    def test_expand_full_review_command(self, text, expected):
        new_cmd, is_full = ga._expand_full_review_command(text)
        assert new_cmd == expected
        assert is_full == (expected != text or text in ("/review full", "/full"))

    def test_full_flag_semantics(self):
        assert ga._expand_full_review_command("/review full")[1] is True
        assert ga._expand_full_review_command("/full")[1] is True
        assert ga._expand_full_review_command("/review")[1] is False
        assert ga._expand_full_review_command("/review deep")[1] is False
        assert ga._expand_full_review_command("not a command")[1] is False


# --- auto-command pause gate ----------------------------------------------------


AUTO_BODY = {"action": "opened", "pull_request": {"draft": False}}
AUTO_API_URL = "https://api.github.com/repos/o/r/pulls/1"


class _AutoAgent:
    def __init__(self, result=True):
        self.result = result
        self.requests = []

    async def handle_request(self, api_url, request, notify=None, **kwargs):
        self.requests.append(request)
        return self.result


@pytest.fixture()
def auto_env(monkeypatch, memory_root):
    provider = _FakeProvider()
    agent = _AutoAgent()
    monkeypatch.setattr(ga, "get_pr_commands", lambda source: ["/review"])
    monkeypatch.setattr(ga, "should_process_pr_logic", lambda body: True)
    monkeypatch.setattr(ga, "get_git_provider_with_context",
                        lambda pr_url=None: provider)
    monkeypatch.setattr(ga, "_load_repo_review_config",
                        lambda api_url, body=None: {})
    return provider, agent


def _run_auto(agent):
    return asyncio.run(
        ga._perform_auto_commands_github("pr_commands", agent, AUTO_BODY,
                                         AUTO_API_URL, {}))


class TestAutoCommandPauseGate:
    def test_paused_pr_skips_auto_commands(self, auto_env):
        provider, agent = auto_env
        pr_pause_state.pause("o/r", 1, by="alice")
        result = _run_auto(agent)
        assert result is None
        assert agent.requests == []

    def test_unpaused_pr_runs_auto_commands(self, auto_env):
        provider, agent = auto_env
        result = _run_auto(agent)
        assert result is True
        assert agent.requests == [["/review"]]

    def test_resume_restores_auto_commands(self, auto_env):
        provider, agent = auto_env
        pr_pause_state.pause("o/r", 1)
        assert pr_pause_state.resume("o/r", 1)
        result = _run_auto(agent)
        assert result is True
        assert agent.requests

    def test_pause_scoped_to_other_pr(self, auto_env):
        provider, agent = auto_env
        pr_pause_state.pause("o/r", 2)  # different PR
        result = _run_auto(agent)
        assert result is True
        assert agent.requests

    def test_corrupt_pause_state_does_not_block(self, auto_env):
        provider, agent = auto_env
        pr_pause_state.paused_prs_path().write_text("garbage{{{", encoding="utf-8")
        result = _run_auto(agent)
        assert result is True
        assert agent.requests


# --- manual /review still runs while paused --------------------------------------


class _ManualAgent:
    def __init__(self):
        self.requests = []
        self.delta_during = []

    async def handle_request(self, api_url, request, notify=None, **kwargs):
        self.requests.append(request)
        try:
            self.delta_during.append(
                ga.get_settings().get("github_app.delta_review_enabled", False))
        except Exception:
            self.delta_during.append(None)
        return True


@pytest.fixture()
def manual_env(monkeypatch, memory_root):
    from pr_agent.identity_providers.identity_provider import Eligibility

    provider = _FakeProvider()
    agent = _ManualAgent()
    monkeypatch.setattr(ga, "preprocess_bot_comment",
                        lambda body, **kw: body)
    monkeypatch.setattr(ga, "get_git_provider_with_context",
                        lambda pr_url=None, **kw: provider)
    monkeypatch.setattr(ga.repo_review_config, "load_repo_review_config",
                        lambda repo="", source=None: {})
    identity = type("I", (), {
        "verify_eligibility": staticmethod(
            lambda provider_name, sender_id, api_url: Eligibility.ELIGIBLE)})
    monkeypatch.setattr(ga, "get_identity_provider", lambda: identity())
    monkeypatch.setattr(repo_review_config, "load_repo_review_config",
                        lambda repo="", source=None: {})
    return provider, agent


def _run_manual(agent, provider, text):
    body = _cmd_body(text, association="MEMBER")
    return asyncio.run(ga.handle_comments_on_pr(
        body, "issue_comment", "alice", "1", "created", {}, agent))


def _delta_flag_write_spy(monkeypatch):
    """Record any ``settings.set`` writes to ``github_app.delta_review_enabled``.

    Patches ``LazySettings.set`` so the spy sees writes through any settings
    instance without mutating the shared global setting — the contract under
    test is that manual commands never write this flag at all.
    """
    from dynaconf.base import LazySettings

    writes = []

    def _spy_set(self, key, value, *args, **kwargs):
        if str(key).lower() == "github_app.delta_review_enabled":
            writes.append(value)
        return self.__getattr__("set")(key, value, *args, **kwargs)

    monkeypatch.setattr(LazySettings, "set", _spy_set, raising=False)
    return writes


class TestManualReviewWhilePaused:
    def test_manual_review_runs_despite_pause(self, manual_env):
        provider, agent = manual_env
        pr_pause_state.pause(SLUG, PR_NUM)
        result = _run_manual(agent, provider, "/review")
        assert agent.requests == ["/review"]
        assert result is True

    def test_review_full_rewritten_without_delta_flag_mutation(self, manual_env, monkeypatch):
        provider, agent = manual_env
        delta_writes = _delta_flag_write_spy(monkeypatch)
        ambient = ga.get_settings().get("github_app.delta_review_enabled", False)
        _run_manual(agent, provider, "/review full")
        assert agent.requests == ["/review"]
        # The flag is never written for a manual command — concurrent
        # /review full requests cannot corrupt the shared setting.
        assert delta_writes == []
        assert agent.delta_during == [ambient]
        assert ga.get_settings().get("github_app.delta_review_enabled", False) is ambient

    def test_full_alias_rewritten(self, manual_env):
        provider, agent = manual_env
        _run_manual(agent, provider, "/full")
        assert agent.requests == ["/review"]

    def test_plain_review_keeps_delta_flag(self, manual_env, monkeypatch):
        provider, agent = manual_env
        delta_writes = _delta_flag_write_spy(monkeypatch)
        ambient = ga.get_settings().get("github_app.delta_review_enabled", False)
        _run_manual(agent, provider, "/review")
        assert agent.delta_during == [ambient]
        assert delta_writes == []

    def test_state_command_short_circuits_before_agent(self, manual_env):
        provider, agent = manual_env
        _run_manual(agent, provider, "/pause")
        assert agent.requests == []
        assert pr_pause_state.is_paused(SLUG, PR_NUM)
