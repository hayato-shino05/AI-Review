"""Dashboard repo-memory viewer: per-repo learnings + feedback verdict tail."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.responses import JSONResponse, Response

from pr_agent.servers import dashboard as _dash

_MEMORY_MAX_REPOS = 10
_MEMORY_MAX_LEARNINGS = 20
_MEMORY_MAX_FEEDBACK = 10
_MEMORY_TEXT_MAX = 300
_MEMORY_FEEDBACK_PER_REPO = 5

_LEARNING_KEYS = ("ts", "pr", "path", "reply_text", "sentiment", "author",
                  "summary", "kind")
_FEEDBACK_KEYS = ("timestamp", "pr_url", "verdict", "finding", "evidence",
                  "invariant")


def _memory_root() -> Path:
    try:
        from pr_agent.algo.repo_memory import repo_memory_root
        return repo_memory_root()
    except Exception:
        return _dash._REPO_ROOT / "repo_memory"


def _mem_clip(v, cap: int = _MEMORY_TEXT_MAX):
    """Whitelist scalar -> capped string; None/bool/dict/list -> None."""
    if v is None or isinstance(v, bool):
        return None
    if not isinstance(v, (str, int, float)):
        return None
    return str(v)[:cap]


def _sanitize_learning(rec: dict) -> dict:
    out = {k: _mem_clip(rec.get(k)) for k in _LEARNING_KEYS}
    return {k: v for k, v in out.items() if v is not None}


def _sanitize_feedback(rec: dict) -> dict:
    out = {k: _mem_clip(rec.get(k)) for k in _FEEDBACK_KEYS}
    validation = rec.get("validation")
    if isinstance(validation, dict):
        distilled = _mem_clip(validation.get("distilled_invariant"))
        if distilled is not None:
            out["distilled_invariant"] = distilled
    return {k: v for k, v in out.items() if v is not None}


def _learning_sort_key(rec: dict):
    try:
        return float(rec.get("ts") or 0)
    except (TypeError, ValueError):
        return 0.0


def _memory_payload() -> dict:
    """Build the /memory payload. Never raises — returns empty lists."""
    try:
        from pr_agent.algo.feedback_store import iter_jsonl
    except Exception:
        return {"repos": [], "feedback_tail": [], "time": time.time()}

    root = _memory_root()
    repos = []
    learnings_dir = root / "learnings"
    try:
        store_files = sorted(learnings_dir.glob("*.jsonl"))
    except OSError:
        store_files = []
    for store in store_files[:_MEMORY_MAX_REPOS * 2]:
        try:
            records = list(iter_jsonl(store, max_lines=_MEMORY_MAX_LEARNINGS))
        except Exception:
            records = []
        records = [_sanitize_learning(r) for r in records if isinstance(r, dict)]
        records = [r for r in records if r]
        if not records:
            continue
        records.reverse()  # file is append-ordered; surface newest first
        stem = store.stem
        # _repo_slug_file maps owner/repo -> owner__repo; GitHub owners cannot
        # contain '_', so the first '__' is the owner/repo separator.
        repos.append({
            "repo": stem.replace("__", "/", 1),
            "store": stem,
            "count": len(records),
            "latest_ts": max((_learning_sort_key(r) for r in records),
                             default=0.0),
            "learnings": records[:_MEMORY_MAX_LEARNINGS],
        })
    repos.sort(key=lambda r: (-r["latest_ts"], r["repo"]))
    repos = repos[:_MEMORY_MAX_REPOS]
    for r in repos:
        r.pop("latest_ts", None)

    feedback = []
    try:
        entries = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        entries = []
    for d in entries:
        store = d / "feedback.jsonl"
        try:
            if not store.is_file():
                continue
            records = list(iter_jsonl(store, max_lines=_MEMORY_FEEDBACK_PER_REPO))
        except Exception:
            continue
        for rec in records:
            if not isinstance(rec, dict):
                continue
            item = _sanitize_feedback(rec)
            if item:
                # Dir names are <owner>_<repo> with ambiguous '_' — keep raw.
                item["repo"] = d.name
                feedback.append(item)
    def _fb_ts(item):
        try:
            return float(item.get("timestamp") or 0)
        except (TypeError, ValueError):
            return 0.0
    feedback.sort(key=_fb_ts, reverse=True)
    return {"repos": repos, "feedback_tail": feedback[:_MEMORY_MAX_FEEDBACK],
            "time": time.time()}


@_dash.router.get("/api/dashboard/memory")
async def memory_view():
    key = ("memory", str(_memory_root()))
    hit = _dash._ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    try:
        payload = _memory_payload()
    except Exception:
        payload = {"repos": [], "feedback_tail": [], "time": time.time()}
    resp = JSONResponse(payload)
    _dash._ttl_set(key, resp.body)
    return resp
