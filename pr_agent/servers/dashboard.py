"""Dashboard JSON API + static SPA mount for the AI-Review ops UI.

Serves the vanilla-JS app under ``/dashboard`` and read-only JSON endpoints
under ``/api/dashboard/``. All endpoints are localhost-facing like ``/panel``;
nginx only proxies ``/api/v1/`` and ``/retrigger``, so this stays off the
public webhook surface.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

router = APIRouter()

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LOG_CANDIDATES = [
    "/opt/devbox/opt/AI-Review/pr-agent.log",
    "/opt/AI-Review/pr-agent.log",
]
_ACTIVITY_TAIL_BYTES = 512 * 1024
_ACTIVITY_LIMIT = 150
_STARTED_AT = time.time()


def _log_path() -> str:
    env = os.environ.get("AI_REVIEW_LOG_PATH", "").strip()
    if env:
        return env
    for c in _LOG_CANDIDATES:
        if Path(c).exists():
            return c
    return _LOG_CANDIDATES[0]


def _read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


@router.get("/api/dashboard/overview")
async def overview():
    log = Path(_log_path())
    try:
        st = log.stat()
        log_size, log_mtime = st.st_size, st.st_mtime
    except OSError:
        log_size = log_mtime = None
    return JSONResponse({
        "uptime_seconds": round(time.time() - _STARTED_AT, 1),
        "pid": os.getpid(),
        "python": os.sys.version.split()[0],
        "log_path": str(log),
        "log_size": log_size,
        "log_mtime": log_mtime,
        "time": time.time(),
    })


@router.get("/api/dashboard/queue")
async def queue_state():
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
    return JSONResponse({"items": items, "time": time.time()})


@router.get("/api/dashboard/circuits")
async def circuits():
    state = _read_json(_REPO_ROOT / "repo_memory" / ".circuit_state.json") or {}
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


@router.get("/api/dashboard/models")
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


def _parse_log_events(limit: int = _ACTIVITY_LIMIT) -> list[dict]:
    path = Path(_log_path())
    try:
        size = path.stat().st_size
        with path.open("rb") as f:
            f.seek(max(0, size - _ACTIVITY_TAIL_BYTES))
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


@router.get("/api/dashboard/activity")
async def activity():
    events = _parse_log_events()
    counts = {"DEBUG": 0, "INFO": 0, "WARNING": 0, "ERROR": 0}
    for e in events:
        counts[e["level"]] = counts.get(e["level"], 0) + 1
    return JSONResponse({"events": list(reversed(events)), "counts": counts,
                         "time": time.time()})


def _eval_summary(path: Path) -> dict | None:
    d = _read_json(path)
    if not isinstance(d, dict):
        return None
    if "run_at" in d:
        return {
            "kind": "run", "file": path.name,
            "run_at": d.get("run_at"), "mode": d.get("mode"),
            "total_cases": d.get("total_cases"),
            "duration_seconds": d.get("total_duration_seconds"),
            "recall_rate": d.get("recall_rate"),
            "caught_p1": d.get("caught_p1"), "total_p1": d.get("total_p1"),
            "false_positives": d.get("false_positives"),
            "judge_score": d.get("average_judge_score"),
        }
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


@router.get("/api/dashboard/eval")
async def eval_data():
    hist = _REPO_ROOT / "evals" / "history"
    runs, cases = [], []
    for p in sorted(hist.glob("*.json"), key=lambda x: x.stat().st_mtime):
        s = _eval_summary(p)
        if not s:
            continue
        (runs if s["kind"] == "run" else cases).append(s)
    specs = []
    spec_dir = _REPO_ROOT / "evals" / "specs"
    if spec_dir.is_dir():
        for p in sorted(spec_dir.glob("*.json")):
            d = _read_json(p)
            specs.append({
                "name": p.stem,
                "keys": list(d)[:10] if isinstance(d, dict) else None,
            })
    return JSONResponse({"runs": runs[-60:], "case_files": cases[-30:],
                         "specs": specs, "time": time.time()})
