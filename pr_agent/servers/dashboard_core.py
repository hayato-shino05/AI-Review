"""Core dashboard endpoints: overview, queue/events, circuits, eval summary.

Routes register on the root ``dashboard.router`` (imported lazily at call
time) so the aggregated API surface and route names are unchanged.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from pr_agent.servers import dashboard as _dash


def _iso_ts(v):
    """Epoch seconds -> ISO-8601 UTC string; None when unparseable."""
    try:
        return datetime.fromtimestamp(float(v), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


@_dash.router.get("/api/dashboard/overview")
async def overview():
    key = ("overview", str(_dash._log_path()))
    hit = _dash._ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    log = Path(_dash._log_path())
    try:
        st = log.stat()
        log_size, log_mtime = st.st_size, st.st_mtime
    except OSError:
        log_size = log_mtime = None
    payload = {
        "uptime_seconds": round(time.time() - _dash._STARTED_AT, 1),
        "pid": os.getpid(),
        "python": os.sys.version.split()[0],
        "log_path": str(log),
        "log_size": log_size,
        "log_mtime": log_mtime,
        "time": time.time(),
    }
    resp = JSONResponse(payload)
    _dash._ttl_set(key, resp.body)
    return resp


def _queue_items() -> list[dict]:
    from pr_agent.servers import github_app

    items = []
    for key, entry in github_app._pr_review_locks.items():
        repo = ""
        api_url = ""
        if "|" in key:
            repo, api_url = key.split("|", 1)
        items.append({
            "key": key,
            "repo": repo.split("/")[-1] if repo else key,
            "repo_full": repo,
            "api_url": api_url,
            "active": bool(entry.get("active")),
            "pending_rerun": entry.get("latest") is not None,
        })
    items.sort(key=lambda i: (not i["active"], i["repo"]))
    return items


@_dash.router.get("/api/dashboard/queue")
async def queue_state():
    return JSONResponse({"items": _queue_items(), "time": time.time()})


@_dash.router.get("/api/dashboard/events")
async def dashboard_events(request: Request):
    """Lightweight SSE: emits ``queue`` whenever the dispatch-queue payload
    changes (lock added/removed, active or pending-rerun flip), so the SPA can
    re-fetch instead of waiting out its poll interval. Fail-open: clients that
    never connect simply keep polling."""

    async def gen():
        last = None
        while True:
            if await request.is_disconnected():
                break
            items = _queue_items()
            sig = json.dumps(items, sort_keys=True)
            if sig != last:
                last = sig
                yield ("event: queue\n"
                       f"data: {json.dumps({'items': len(items)})}\n\n")
            await asyncio.sleep(1.0)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@_dash.router.get("/api/dashboard/circuits")
async def circuits():
    state = _dash._read_json(_dash._REPO_ROOT / "repo_memory" / ".circuit_state.json") or {}
    now = time.time()
    models = []
    for name, info in (state.get("models") or {}).items():
        opened = float(info.get("opened_at") or 0)
        cooldown = float(info.get("cooldown") or 0)
        remaining = max(0.0, opened + cooldown - now) if opened else 0.0
        models.append({
            "model": name,
            "kind": info.get("kind", "server"),
            "cooldown_seconds": cooldown,
            "remaining_seconds": round(remaining, 1),
            "open": remaining > 0,
        })
    models.sort(key=lambda m: (not m["open"], m["model"]))
    return JSONResponse({"models": models, "time": now})


@_dash.router.get("/api/dashboard/paused")
async def paused_prs():
    """Auto-review pause state (``/pause`` command) for inbox badges."""
    return JSONResponse({"items": _paused_items(), "time": time.time()})


def _paused_items() -> list[dict]:
    """Normalized paused-PR entries for ``repo_memory/paused_prs.json``.

    The file is ``{"owner/repo#N": {"paused_at": epoch, "paused_by": login}}``.
    Missing/corrupt state yields ``[]`` — paused is advisory, never fatal.
    """
    from pr_agent.algo import pr_pause_state

    try:
        path = pr_pause_state.paused_prs_path()
    except (OSError, ValueError):
        return []
    raw = _dash._read_json(path)
    if not isinstance(raw, dict):
        return []
    items = []
    for key, val in raw.items():
        if not isinstance(val, dict):
            continue
        repo, sep, num = str(key).rpartition("#")
        if not sep or "/" not in repo or not num.isdigit():
            continue
        items.append({
            "repo": repo,
            "pr": num,
            "paused_at": _iso_ts(val.get("paused_at")),
            "paused_by": str(val.get("paused_by") or ""),
        })
    items.sort(key=lambda i: (i["repo"].lower(), int(i["pr"])))
    return items


@_dash.router.get("/api/dashboard/models")
async def models():
    out = {"primary": None, "fallbacks": []}
    try:
        from pr_agent.servers import github_app
        settings = getattr(github_app, "global_settings", None)
        if settings is not None:
            out["primary"] = getattr(settings, "model", None) or (
                settings.config.get("model") if hasattr(settings, "config") else None)
            fb = getattr(settings, "fallback_models", None)
            out["fallbacks"] = list(fb) if fb else []
    except Exception:
        pass
    return JSONResponse(out)


def _eval_summary(path: Path) -> dict | None:
    d = _dash._read_json(path)
    if not isinstance(d, dict):
        return None
    if "run_at" in d:
        tokens = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        has_tokens = False
        for r in d.get("results") or []:
            u = r.get("token_usage") if isinstance(r, dict) else None
            if not isinstance(u, dict):
                continue
            has_tokens = True
            for k in tokens:
                try:
                    tokens[k] += int(u.get(k) or 0)
                except (TypeError, ValueError):
                    pass
        out = {
            "kind": "run", "file": path.name,
            "run_at": d.get("run_at"), "mode": d.get("mode"),
            "total_cases": d.get("total_cases"),
            "duration_seconds": d.get("total_duration_seconds"),
            "recall_rate": d.get("recall_rate"),
            "caught_p1": d.get("caught_p1"), "total_p1": d.get("total_p1"),
            "false_positives": d.get("false_positives"),
            "judge_score": d.get("average_judge_score"),
            "flaky_count": d.get("flaky_count"),
            "tier_stats": d.get("tier_stats"),
            "tokens_summary": d.get("tokens"),
        }
        if has_tokens:
            out["tokens"] = tokens
        return out
    # per-case verifier detail file: {case_id: {stats, verdicts}}
    stats = {"total": 0, "kept": 0, "dropped": 0, "confirmed": 0,
             "refuted": 0, "insufficient": 0, "cases": len(d)}
    for case in d.values():
        if not isinstance(case, dict):
            continue
        s = case.get("stats") or {}
        for k in ("total", "kept", "dropped", "confirmed"):
            stats[k] += int(s.get(k) or 0)
        for v in case.get("verdicts") or []:
            verdict = (v.get("verdict") or "").upper()
            if "REFUT" in verdict:
                stats["refuted"] += 1
            elif "INSUFF" in verdict:
                stats["insufficient"] += 1
    return {"kind": "cases", "file": path.name, "stats": stats}


@_dash.router.get("/api/dashboard/eval")
async def eval_data():
    hist = _dash._REPO_ROOT / "evals" / "history"
    runs, cases = [], []
    for p in sorted(hist.glob("*.json"), key=lambda x: x.stat().st_mtime):
        s = _eval_summary(p)
        if not s:
            continue
        (runs if s["kind"] == "run" else cases).append(s)
    specs = []
    spec_dir = _dash._REPO_ROOT / "evals" / "specs"
    if spec_dir.is_dir():
        for p in sorted(spec_dir.glob("*.json")):
            d = _dash._read_json(p)
            specs.append({
                "name": p.stem,
                "keys": list(d)[:10] if isinstance(d, dict) else None,
            })
    return JSONResponse({"runs": runs[-60:], "case_files": cases[-30:],
                         "specs": specs, "time": time.time()})


@_dash.router.get("/api/dashboard/benchmarks")
async def benchmarks():
    research = _dash._REPO_ROOT / "research"
    files = []
    if research.is_dir():
        for p in sorted(research.glob("benchmark*.md"), key=lambda x: x.name):
            title = ""
            try:
                for line in p.read_text(errors="replace").splitlines():
                    line = line.strip()
                    if line.startswith("#"):
                        title = line.lstrip("#").strip()
                        break
            except OSError:
                pass
            try:
                size = p.stat().st_size
            except OSError:
                size = None
            files.append({"file": p.name, "title": title, "size": size})
    return JSONResponse({"files": files, "time": time.time()})
