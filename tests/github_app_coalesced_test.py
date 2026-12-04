"""Unit tests for pr_agent.servers.github_app._dispatch_coalesced.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/github_app_coalesced_test.py -v

No network, no LLM: invokes are local coroutine factories.
"""
import asyncio
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.servers import github_app as ga  # noqa: E402


@pytest.fixture(autouse=True)
def clean_locks():
    """Isolate the module-level lock registry between tests."""
    ga._pr_review_locks.clear()
    yield
    ga._pr_review_locks.clear()


def test_concurrent_triggers_collapse_to_one_rerun_with_newest_payload():
    calls = []
    started = asyncio.Event()
    release = asyncio.Event()

    async def invoke_first():
        calls.append("first")
        started.set()
        await release.wait()
        return "result-first"

    async def invoke_second():
        calls.append("second")
        return "result-second"

    async def invoke_third():
        calls.append("third")
        return "result-third"

    async def scenario():
        runner = asyncio.ensure_future(
            ga._dispatch_coalesced("pr|1", invoke_first))
        await started.wait()
        # Both arrive while the first dispatch is still active.
        r2 = await ga._dispatch_coalesced("pr|1", invoke_second)
        r3 = await ga._dispatch_coalesced("pr|1", invoke_third)
        release.set()
        return await runner, r2, r3

    result, r2, r3 = asyncio.run(scenario())
    # Folded callers get the sentinel, not a result.
    assert r2 is ga._QUEUED
    assert r3 is ga._QUEUED
    # Runner's own result is replaced by the single rerun using the NEWEST
    # payload — the intermediate "second" payload never runs.
    assert result == "result-third"
    assert calls == ["first", "third"]
    assert "pr|1" not in ga._pr_review_locks


def test_sequential_calls_are_unaffected():
    calls = []

    async def make(name):
        async def invoke():
            calls.append(name)
            return name
        return invoke

    async def scenario():
        r1 = await ga._dispatch_coalesced("pr|2", await make("one"))
        r2 = await ga._dispatch_coalesced("pr|2", await make("two"))
        return r1, r2

    r1, r2 = asyncio.run(scenario())
    assert (r1, r2) == ("one", "two")
    assert calls == ["one", "two"]
    assert "pr|2" not in ga._pr_review_locks


def test_different_keys_run_independently():
    calls = []
    gate_a = asyncio.Event()
    gate_b = asyncio.Event()

    async def invoke_a():
        calls.append("a-start")
        await gate_a.wait()
        calls.append("a-end")
        return "a"

    async def invoke_b():
        calls.append("b-start")
        await gate_b.wait()
        calls.append("b-end")
        return "b"

    async def scenario():
        ta = asyncio.ensure_future(ga._dispatch_coalesced("pr|a", invoke_a))
        tb = asyncio.ensure_future(ga._dispatch_coalesced("pr|b", invoke_b))
        # Both keys active concurrently; neither folds into the other.
        await asyncio.sleep(0)
        assert calls == ["a-start", "b-start"]
        gate_a.set()
        gate_b.set()
        return await ta, await tb

    ra, rb = asyncio.run(scenario())
    assert (ra, rb) == ("a", "b")
    assert "pr|a" not in ga._pr_review_locks
    assert "pr|b" not in ga._pr_review_locks


def test_queued_sentinel_returned_to_folded_callers():
    release = asyncio.Event()
    folded = []

    async def invoke_runner():
        await release.wait()
        return "done"

    async def invoke_extra():
        return "extra"

    async def scenario():
        runner = asyncio.ensure_future(
            ga._dispatch_coalesced("pr|3", invoke_runner))
        await asyncio.sleep(0)
        r = await ga._dispatch_coalesced("pr|3", invoke_extra)
        folded.append(r)
        release.set()
        await runner
        return folded[0]

    sentinel = asyncio.run(scenario())
    assert sentinel is ga._QUEUED
    assert sentinel is not None
    assert "pr|3" not in ga._pr_review_locks


def test_entry_cleanup_after_completion_and_on_error():
    async def ok_invoke():
        return "ok"

    async def boom_invoke():
        raise RuntimeError("dispatch failed")

    async def scenario():
        assert await ga._dispatch_coalesced("pr|ok", ok_invoke) == "ok"
        assert "pr|ok" not in ga._pr_review_locks
        with pytest.raises(RuntimeError):
            await ga._dispatch_coalesced("pr|boom", boom_invoke)
        assert "pr|boom" not in ga._pr_review_locks

    asyncio.run(scenario())


def test_empty_key_bypasses_coalescing():
    calls = []

    async def invoke():
        calls.append(1)
        return "direct"

    async def scenario():
        # No key: every call runs its own dispatch, no lock entry created.
        r1 = await ga._dispatch_coalesced("", invoke)
        r2 = await ga._dispatch_coalesced("", invoke)
        return r1, r2

    r1, r2 = asyncio.run(scenario())
    assert (r1, r2) == ("direct", "direct")
    assert calls == [1, 1]
    assert ga._pr_review_locks == {}
