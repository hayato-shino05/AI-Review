import asyncio
from contextlib import asynccontextmanager
from typing import Any

from pr_agent.servers.github_app_commands import _repo_pr_from_api_url


def _pr_lock_key(body: dict[str, Any], event: str) -> str:
    """Stable key identifying the PR a webhook event targets ("" when none)."""
    pr_url = ""
    if event == "issue_comment":
        pr_url = (body.get("comment") or {}).get("pull_request_url") or ""
        if not pr_url:
            pr_url = ((body.get("issue") or {}).get("pull_request") or {}).get("url") or ""
    else:
        pr_url = (body.get("pull_request") or {}).get("url") or ""
    if not pr_url:
        return ""
    repo = (body.get("repository") or {}).get("full_name") or ""
    return f"{repo}|{pr_url}" if repo else pr_url


async def _dispatch_coalesced(key: str, invoke):
    """Run ``invoke()`` serialized per PR; collapse concurrent triggers.

    ``invoke`` is a zero-arg coroutine factory producing the dispatch for ONE
    request. The first caller becomes the runner; callers arriving while a
    runner is active only overwrite ``entry["latest"]`` and get ``_QUEUED``
    back immediately. After each dispatch the runner replays the newest
    pending payload once, so the latest request always gets served.
    """
    import pr_agent.servers.github_app as _ga
    if not key:
        return await invoke()
    entry = _ga._pr_review_locks.get(key)
    if entry is None:
        if len(_ga._pr_review_locks) >= _ga._PR_REVIEW_LOCK_MAX:
            # Evict only idle entries (no holder, no waiter, no active run)
            # before growing past the cap.
            for stale in [k for k, e in _ga._pr_review_locks.items()
                          if e["refs"] == 0 and not e["active"]]:
                _ga._pr_review_locks.pop(stale, None)
        entry = _ga._pr_review_locks.setdefault(key, {"refs": 0, "active": False, "latest": None})
    entry["refs"] += 1
    try:
        if entry["active"]:
            # Check-and-set above is await-free, so on a single event loop
            # exactly one coroutine can observe active=False and become the
            # runner; everyone else folds into `latest`.
            entry["latest"] = invoke
            return _ga._QUEUED
        entry["active"] = True
        try:
            current = invoke
            while True:
                result = await current()
                if entry["latest"] is None:
                    return result
                current = entry["latest"]
                entry["latest"] = None
        finally:
            entry["active"] = False
    finally:
        entry["refs"] -= 1
        if entry["refs"] == 0:
            _ga._pr_review_locks.pop(key, None)


def _review_concurrency_limit() -> int:
    """Configured cap; <= 0 means unlimited.

    Read on every acquire so repo-level settings overrides apply without a
    restart, and so tests can change the flag mid-scenario.
    """
    import pr_agent.servers.github_app as _ga
    raw = _ga.get_settings().get("github_app.max_concurrent_reviews",
                             _ga._DEFAULT_MAX_CONCURRENT_REVIEWS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return _ga._DEFAULT_MAX_CONCURRENT_REVIEWS


def _get_review_gate_cond() -> asyncio.Condition:
    import pr_agent.servers.github_app as _ga
    cond = _ga._review_gate["cond"]
    if cond is None:
        cond = asyncio.Condition()
        _ga._review_gate["cond"] = cond
    return cond


@asynccontextmanager
async def _review_execution_slot(api_url: str = ""):
    """Hold one global slot for the duration of an LLM command execution.

    Wraps ``agent.handle_request`` at the execution sites so queued webhook
    payloads still coalesce per PR before ever reaching the gate. Waiters are
    counted so the QUEUE_WAIT line reports queue position. The slot is always
    released in ``finally`` — exceptions and cancellation cannot deadlock the
    gate. State is process-local and in-memory: a restart drops queued and
    in-flight work (P2-7, no resume — see backlog).
    """
    import pr_agent.servers.github_app as _ga
    if _review_concurrency_limit() <= 0:
        yield
        return
    cond = _get_review_gate_cond()
    repo, pr = _repo_pr_from_api_url(api_url) if api_url else ("", None)
    async with cond:
        if _ga._review_gate["active"] >= _review_concurrency_limit():
            _ga._review_gate["waiting"] += 1
            try:
                _ga.get_logger().info(
                    "QUEUE_WAIT review waiting for concurrency slot",
                    repo=repo, pr=pr, position=_ga._review_gate["waiting"],
                    limit=_review_concurrency_limit(),
                    waiting=_ga._review_gate["waiting"])
                while True:
                    limit = _review_concurrency_limit()
                    if limit <= 0 or _ga._review_gate["active"] < limit:
                        break
                    await cond.wait()
            finally:
                _ga._review_gate["waiting"] -= 1
        _ga._review_gate["active"] += 1
    try:
        yield
    finally:
        async with cond:
            _ga._review_gate["active"] -= 1
            cond.notify_all()
