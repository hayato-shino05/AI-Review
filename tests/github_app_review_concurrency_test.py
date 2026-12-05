"""Unit tests for the global review concurrency gate in github_app.

Covers ``_review_execution_slot`` / ``_review_concurrency_limit``: cap
enforcement, queueing (never dropping), QUEUE_WAIT logging, release on
completion/failure/cancellation, and the unlimited (<= 0) mode.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/github_app_review_concurrency_test.py -v

No network, no LLM: the slot is exercised directly with local coroutines.
"""
import asyncio
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.config_loader import get_settings  # noqa: E402
from pr_agent.servers import github_app as ga  # noqa: E402

API = "https://api.github.com/repos/{repo}/pulls/{pr}"


@pytest.fixture
def gate(monkeypatch):
    """Isolate gate state and restore the configured limit after each test."""
    settings = get_settings()
    previous = settings.get("github_app.max_concurrent_reviews")

    def reset():
        ga._review_gate.update({"active": 0, "waiting": 0, "cond": None})

    reset()
    yield settings
    reset()
    if previous is None:
        settings.unset("github_app.max_concurrent_reviews")
    else:
        settings.set("github_app.max_concurrent_reviews", previous)


async def _wait_until(predicate, timeout=2.0):
    """Poll ``predicate`` until true; fail the test on timeout."""
    for _ in range(int(timeout / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met within timeout")


def _set_limit(settings, value):
    settings.set("github_app.max_concurrent_reviews", value)


def test_cap_enforced_excess_request_waits(gate):
    """With cap=2, a third concurrent execution must wait, then run."""
    _set_limit(gate, 2)
    entered = []
    release = {name: asyncio.Event() for name in "abc"}

    async def worker(name):
        async with ga._review_execution_slot(API.format(repo=f"o/{name}", pr=1)):
            entered.append(name)
            await release[name].wait()

    async def scenario():
        tasks = [asyncio.ensure_future(worker(n)) for n in "abc"]
        await _wait_until(lambda: len(entered) == 2)
        # Third request is queued, not dropped or run.
        assert ga._review_gate["active"] == 2
        assert ga._review_gate["waiting"] == 1
        assert "c" not in entered
        release["a"].set()
        await _wait_until(lambda: "c" in entered)
        for n in "abc":
            release[n].set()
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert sorted(entered) == ["a", "b", "c"]
    assert ga._review_gate["active"] == 0
    assert ga._review_gate["waiting"] == 0


def test_slot_released_on_exception_no_deadlock(gate):
    """An exception inside the slot frees it; later work proceeds."""
    _set_limit(gate, 1)
    ran_after = []

    async def scenario():
        with pytest.raises(RuntimeError):
            async with ga._review_execution_slot(API.format(repo="o/r", pr=1)):
                raise RuntimeError("boom")
        assert ga._review_gate["active"] == 0
        async with ga._review_execution_slot(API.format(repo="o/r", pr=2)):
            ran_after.append("next")

    asyncio.run(scenario())
    assert ran_after == ["next"]
    assert ga._review_gate["active"] == 0


def test_slot_released_on_cancellation(gate):
    """Cancelling a holder frees the slot for the next waiter."""
    _set_limit(gate, 1)
    entered = []
    blocker = asyncio.Event()

    async def holder():
        async with ga._review_execution_slot(API.format(repo="o/r", pr=1)):
            entered.append("holder")
            await blocker.wait()

    async def waiter():
        async with ga._review_execution_slot(API.format(repo="o/r", pr=2)):
            entered.append("waiter")

    async def scenario():
        t1 = asyncio.ensure_future(holder())
        await _wait_until(lambda: "holder" in entered)
        t2 = asyncio.ensure_future(waiter())
        await _wait_until(lambda: ga._review_gate["waiting"] == 1)
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1
        await asyncio.wait_for(t2, timeout=2)
        assert entered == ["holder", "waiter"]

    asyncio.run(scenario())
    assert ga._review_gate["active"] == 0
    assert ga._review_gate["waiting"] == 0


def test_zero_limit_is_unlimited(gate):
    """flag=0 disables the gate: all executions run concurrently."""
    _set_limit(gate, 0)
    entered = []
    release = asyncio.Event()

    async def worker(name):
        async with ga._review_execution_slot(API.format(repo=f"o/{name}", pr=1)):
            entered.append(name)
            await release.wait()

    async def scenario():
        tasks = [asyncio.ensure_future(worker(n)) for n in "abcde"]
        await _wait_until(lambda: len(entered) == 5)
        release.set()
        await asyncio.gather(*tasks)

    asyncio.run(scenario())
    assert len(entered) == 5
    assert ga._review_gate["active"] == 0


def test_negative_limit_is_unlimited(gate):
    _set_limit(gate, -1)

    async def scenario():
        async with ga._review_execution_slot(API.format(repo="o/r", pr=1)):
            assert ga._review_gate["active"] == 0  # bypassed entirely

    asyncio.run(scenario())


def test_queue_wait_log_emitted_with_position(gate, monkeypatch):
    """A waiting review logs QUEUE_WAIT with repo/pr/position fields."""
    _set_limit(gate, 1)
    records = []

    class FakeLogger:
        def info(self, message, *args, **kwargs):
            records.append((message, kwargs))

    monkeypatch.setattr(ga, "get_logger", lambda *a, **k: FakeLogger())
    entered = []
    release = asyncio.Event()

    async def holder():
        async with ga._review_execution_slot(API.format(repo="o/r", pr=1)):
            entered.append("holder")
            await release.wait()

    async def waiter():
        async with ga._review_execution_slot(API.format(repo="o/other", pr=9)):
            entered.append("waiter")

    async def scenario():
        t1 = asyncio.ensure_future(holder())
        await _wait_until(lambda: "holder" in entered)
        t2 = asyncio.ensure_future(waiter())
        await _wait_until(lambda: ga._review_gate["waiting"] == 1)
        release.set()
        await asyncio.gather(t1, t2)

    asyncio.run(scenario())
    waits = [r for r in records if "QUEUE_WAIT" in r[0]]
    assert len(waits) == 1
    _, fields = waits[0]
    assert fields["repo"] == "o/other"
    assert fields["pr"] == 9
    assert fields["position"] == 1
    assert fields["limit"] == 1


def test_default_limit_when_flag_unset(gate):
    """With no configured value the built-in default applies."""
    gate.unset("github_app.max_concurrent_reviews")
    assert ga._review_concurrency_limit() == ga._DEFAULT_MAX_CONCURRENT_REVIEWS


def test_invalid_flag_value_falls_back_to_default(gate):
    _set_limit(gate, "not-a-number")
    assert ga._review_concurrency_limit() == ga._DEFAULT_MAX_CONCURRENT_REVIEWS


def test_coalescing_still_serializes_per_pr_while_gate_caps(gate):
    """Per-PR coalescing composes with the global gate: same-PR triggers fold
    into one rerun even while other PRs hold gate slots."""
    _set_limit(gate, 1)
    calls = []
    release = asyncio.Event()

    async def invoke():
        # Mirror the real flow: execution sites wrap handle_request in the
        # global slot, and the per-PR coalescer sits outside it.
        async with ga._review_execution_slot(API.format(repo="o/r", pr=1)):
            calls.append("run")
            await release.wait()
        return "done"

    async def scenario():
        runner = asyncio.ensure_future(ga._dispatch_coalesced("o/r|pr1", invoke))
        await _wait_until(lambda: calls == ["run"])
        # Same PR folds into pending rerun without touching the gate count.
        r2 = await ga._dispatch_coalesced("o/r|pr1", invoke)
        assert r2 is ga._QUEUED
        assert ga._review_gate["active"] == 1
        release.set()
        result = await runner
        # The pending rerun executes after the first finishes.
        await _wait_until(lambda: calls == ["run", "run"])
        return result

    result = asyncio.run(scenario())
    assert result == "done"
    assert ga._review_gate["active"] == 0
