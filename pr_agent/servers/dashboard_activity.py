"""Dashboard log activity: tail parse, per-minute error buckets, SSE feed."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.responses import JSONResponse, Response

from pr_agent.servers import dashboard as _dash


def _parse_log_events(limit: int | None = None) -> list[dict]:
    if limit is None:
        limit = _dash._ACTIVITY_LIMIT
    path = Path(_dash._log_path())
    return _dash._file_cached(path, ("log-events", limit),
                              lambda: _dash._parse_log_events_tail(path, limit))


def _parse_log_events_tail(path: Path, limit: int) -> list[dict]:
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - _dash._ACTIVITY_TAIL_BYTES))
            raw = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    events = []
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith('{"text"'):
            continue
        try:
            rec = json.loads(line).get("record", {})
        except json.JSONDecodeError:
            continue
        extra = rec.get("extra") or {}
        api_url = extra.get("api_url") or ""
        pr = ""
        if "/pulls/" in api_url:
            pr = api_url.rsplit("/pulls/", 1)[-1].split("?")[0]
        events.append({
            "time": (rec.get("time") or {}).get("repr", "")[:19],
            "ts": (rec.get("time") or {}).get("timestamp", 0),
            "level": (rec.get("level") or {}).get("name", "INFO"),
            "message": rec.get("message", "")[:300],
            "repo": extra.get("repo") or "",
            "pr": pr,
            "command": extra.get("command") or "",
            "request_id": extra.get("request_id") or "",
            "function": rec.get("function") or "",
        })
    return events[-limit:]


_ERROR_BUCKET_WINDOW_S = 3600
_ERROR_BUCKET_LEVELS = ("ERROR", "CRITICAL")


def _error_buckets(events: list[dict], now: float | None = None) -> list[dict]:
    """Per-minute ERROR/CRITICAL counts over the last hour of parsed events.

    Buckets are unix-minute epochs (``ts``) with a ``count``; only non-zero
    minutes inside the window are emitted, oldest first.
    """
    now = time.time() if now is None else now
    cutoff = now - _ERROR_BUCKET_WINDOW_S
    counts: dict[int, int] = {}
    for e in events:
        if e.get("level") not in _ERROR_BUCKET_LEVELS:
            continue
        try:
            ts = float(e.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if ts <= 0 or ts < cutoff:
            continue
        minute = int(ts // 60) * 60
        counts[minute] = counts.get(minute, 0) + 1
    return [{"ts": m, "count": c} for m, c in sorted(counts.items())]


@_dash.router.get("/api/dashboard/activity")
async def activity():
    key = ("activity", str(_dash._log_path()))
    hit = _dash._ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    events = _parse_log_events()
    counts = {"DEBUG": 0, "INFO": 0, "WARNING": 0, "ERROR": 0}
    for e in events:
        counts[e["level"]] = counts.get(e["level"], 0) + 1
    payload = {"events": list(reversed(events)), "counts": counts,
               "error_buckets": _error_buckets(events),
               "time": time.time()}
    resp = JSONResponse(payload)
    _dash._ttl_set(key, resp.body)
    return resp
