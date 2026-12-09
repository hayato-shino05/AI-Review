"""Tests for chunked-review repo_context dedup and parallel context attaches.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/chunk_repo_context_once_test.py -v
"""
import asyncio
import sys
import threading
import time
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pr_agent.tools import pr_reviewer  # noqa: E402


def _reviewer():
    r = pr_reviewer.PRReviewer.__new__(pr_reviewer.PRReviewer)
    r.vars = {"repo_context": "=== BIG REPO CONTEXT ===", "diff": "d"}
    r.patches_diff = "diff"
    r.pr_description = "desc"
    r.git_provider = types.SimpleNamespace(
        pr=types.SimpleNamespace(title="t"),
        get_filtered_diff_file_names=lambda: [],
    )
    r.ai_handler = None
    return r


class _ChunkBudget:
    def available_tokens(self, *args, **kwargs):
        return 10**9

    def count_tokens(self, text):
        return 1


def _prepare_chunked_reviewer(chunks=3):
    r = _reviewer()
    r._chunked_patches_diff_list = [f"chunk-{i} @@" for i in range(chunks)]
    r._chunked_remaining_files_list = []
    r._chunked_partial_files_list = []
    r._chunked_results = {}
    r._review_attempt_budget = lambda model: _ChunkBudget()
    r._chunk_progress_reporter = lambda total, completed=0: None
    r._merge_cached_review_chunks = lambda: True
    return r


def _stub_chunk_io(r, flags):
    async def fake_review_chunk(model, prompt, include_repo_context=True):
        flags.append(include_repo_context)
        return "prediction"

    r._review_chunk = fake_review_chunk
    r._load_valid_review_yaml = lambda prediction, source="": {
        "review": {"key_issues_to_review": []}}


def test_chunked_review_sends_repo_context_only_on_first_chunk():
    r = _prepare_chunked_reviewer(chunks=3)
    flags = []
    _stub_chunk_io(r, flags)
    assert asyncio.run(r._prepare_chunked_prediction("model")) is True
    assert flags == [True, False, False]
    # vars itself is untouched; only the per-call prompt variables are blanked.
    assert r.vars["repo_context"] == "=== BIG REPO CONTEXT ==="


def test_repo_context_dedup_survives_vars_rebuild_and_cached_chunks():
    r = _prepare_chunked_reviewer(chunks=3)
    flags = []
    _stub_chunk_io(r, flags)
    asyncio.run(r._prepare_chunked_prediction("model"))
    assert flags == [True, False, False]

    # Simulate a fallback attempt: vars rebuilt from _raw_prompt_vars (repo_context
    # back), one chunk still pending.
    r.vars = {"repo_context": "=== BIG REPO CONTEXT ===", "diff": "d"}
    del r._chunked_results[1]
    flags.clear()
    assert asyncio.run(r._prepare_chunked_prediction("fallback-model")) is True
    assert flags == [False]


def test_repo_context_once_can_be_disabled(monkeypatch):
    from pr_agent.config_loader import get_settings
    get_settings().set("pr_reviewer.chunk_repo_context_once", False)
    try:
        r = _prepare_chunked_reviewer(chunks=2)
        flags = []
        _stub_chunk_io(r, flags)
        asyncio.run(r._prepare_chunked_prediction("model"))
        assert flags == [True, True]
    finally:
        get_settings().set("pr_reviewer.chunk_repo_context_once", True)


class _PromptBudget:
    def __init__(self):
        self.seen_variables = None

    def fit_prompt_variable(self, variables, name, text, **kwargs):
        self.seen_variables = variables
        return types.SimpleNamespace(
            optional_text=text, system_prompt="sys", user_prompt="user")


class _AIHandler:
    def __init__(self):
        self.calls = []

    async def chat_completion(self, **kwargs):
        self.calls.append(kwargs)
        return ("prediction", "stop")


def test_get_prediction_blanks_repo_context_per_call_only():
    r = _reviewer()
    budget = _PromptBudget()
    r._review_attempt_budget = lambda model: budget
    r.ai_handler = _AIHandler()

    asyncio.run(r._get_prediction("model", "DIFF"))
    assert budget.seen_variables["repo_context"] == "=== BIG REPO CONTEXT ==="

    asyncio.run(r._get_prediction("model", "DIFF", include_repo_context=False))
    assert budget.seen_variables["repo_context"] == ""
    # self.vars is never mutated; the single-call path keeps full context.
    assert r.vars["repo_context"] == "=== BIG REPO CONTEXT ==="


def _attach_stubs(r, sleep_s=0.2):
    state = {"active": 0, "max_active": 0, "ran": [], "lock": threading.Lock()}

    def make(name):
        def fn():
            with state["lock"]:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
                state["ran"].append(name)
            time.sleep(sleep_s)
            with state["lock"]:
                state["active"] -= 1
        return fn

    names = [
        "_attach_shino_context", "_attach_repo_knowledge",
        "_attach_team_learnings", "_attach_repo_instructions",
        "_attach_static_triage_context", "_attach_path_instructions",
        "_attach_custom_rules",
    ]
    for name in names:
        setattr(r, name, make(name))
    return state


def test_attach_review_contexts_runs_attaches_concurrently():
    r = _reviewer()
    state = _attach_stubs(r, sleep_s=0.2)
    start = time.monotonic()
    asyncio.run(r._attach_review_contexts())
    elapsed = time.monotonic() - start
    assert sorted(state["ran"]) == sorted([
        "_attach_shino_context", "_attach_repo_knowledge",
        "_attach_team_learnings", "_attach_repo_instructions",
        "_attach_static_triage_context", "_attach_path_instructions",
        "_attach_custom_rules"])
    # Sequential would take ~1.4s; concurrent should overlap heavily.
    assert state["max_active"] >= 3
    assert elapsed < 1.0


def test_attach_review_contexts_reraises_first_failure_in_attach_order():
    r = _reviewer()
    state = _attach_stubs(r, sleep_s=0.05)
    calls = []

    def boom():
        calls.append("boom")
        raise ValueError("attach exploded")

    # _attach_repo_knowledge is second in attach order; make it fail.
    r._attach_repo_knowledge = boom
    with pytest.raises(ValueError, match="attach exploded"):
        asyncio.run(r._attach_review_contexts())
    # Every worker still ran to completion before the error surfaced.
    assert "_attach_custom_rules" in state["ran"]
    assert "boom" in calls


def test_concurrent_repo_context_appends_do_not_lose_blocks(monkeypatch):
    r = _reviewer()
    r.vars = {"repo_context": "BASE"}
    r._repo_review_cfg_cache = {}

    def slow_repo_knowledge(*args, **kwargs):
        time.sleep(0.05)
        return "=== REPO KNOWLEDGE test ===\nKNOWLEDGE\n=== END REPO KNOWLEDGE ==="

    monkeypatch.setattr(
        pr_reviewer, "collect_repo_knowledge", slow_repo_knowledge)
    monkeypatch.setattr(
        pr_reviewer.repo_review_config, "custom_rules_context",
        lambda cfg: "### Custom rules\nRULE\n")

    async def run():
        lock = threading.Lock()
        r._context_attach_lock = lock
        await asyncio.gather(
            asyncio.to_thread(r._attach_repo_knowledge),
            asyncio.to_thread(r._attach_custom_rules),
        )

    asyncio.run(run())
    ctx = r.vars["repo_context"]
    assert "KNOWLEDGE" in ctx
    assert "### Custom rules" in ctx
    assert "BASE" in ctx
