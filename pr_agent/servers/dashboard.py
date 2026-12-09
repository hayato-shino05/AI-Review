"""Dashboard JSON API + static SPA mount for the AI-Review ops UI.

Serves the vanilla-JS app under ``/dashboard`` and read-only JSON endpoints
under ``/api/dashboard/``. All endpoints are localhost-facing like ``/panel``;
nginx only proxies ``/api/v1/`` and ``/retrigger``, so this stays off the
public webhook surface.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from pr_agent.algo import pr_pause_state, review_run_store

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


# ---------------------------------------------------------------------------
# Read caches. Single-process service: a plain dict is sufficient and the
# event loop never awaits between check and store, so no locking is needed.
#
# Two layers:
# - ``_file_cached`` memoizes file parses on (path, size, mtime_ns), so an
#   appended/rotated file is reparsed on the very next request — file-backed
#   data is never staler than one stat() call.
# - ``_ttl_*`` caches rendered JSON bodies for _DASH_TTL seconds to absorb
#   bursts from multiple visible tabs — hits skip recompute AND serialization.
#   This is the only staleness window: a brand-new review run or log line can
#   take up to _DASH_TTL to appear. Errors are never cached — bodies are
#   stored only after the handler computes them successfully.
# ---------------------------------------------------------------------------

_DASH_TTL = 5.0
_ANALYTICS_TTL_S = 30.0
_TTL_CACHE_MAX = 512
_TTL_CACHE: dict = {}
_FILE_CACHE: dict = {}


def _ttl_get(key):
    ent = _TTL_CACHE.get(key)
    if ent is None:
        return None
    expires, payload = ent
    if expires <= time.time():
        _TTL_CACHE.pop(key, None)
        return None
    return payload


def _ttl_set(key, payload, ttl_s: float | None = None):
    if len(_TTL_CACHE) >= _TTL_CACHE_MAX:
        now = time.time()
        for k in [k for k, v in _TTL_CACHE.items() if v[0] <= now]:
            _TTL_CACHE.pop(k, None)
        if len(_TTL_CACHE) >= _TTL_CACHE_MAX:
            oldest = min(_TTL_CACHE, key=lambda k: _TTL_CACHE[k][0])
            _TTL_CACHE.pop(oldest, None)
    _TTL_CACHE[key] = (time.time() + (ttl_s if ttl_s is not None else _DASH_TTL),
                       payload)


def _file_cached(path: Path, extra, fn):
    """Memoize ``fn()`` on ``path``'s (size, mtime_ns); reparse when it changes."""
    try:
        st = path.stat()
        sig = (st.st_size, st.st_mtime_ns)
    except OSError:
        sig = None
    path_key = str(path)
    for k in [k for k in _FILE_CACHE
              if k[0] == path_key and k[2] == extra and k[1] != sig]:
        _FILE_CACHE.pop(k, None)
    key = (path_key, sig, extra)
    if key not in _FILE_CACHE:
        _FILE_CACHE[key] = fn()
    return _FILE_CACHE[key]


@router.get("/api/dashboard/overview")
async def overview():
    key = ("overview", str(_log_path()))
    hit = _ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    log = Path(_log_path())
    try:
        st = log.stat()
        log_size, log_mtime = st.st_size, st.st_mtime
    except OSError:
        log_size = log_mtime = None
    payload = {
        "uptime_seconds": round(time.time() - _STARTED_AT, 1),
        "pid": os.getpid(),
        "python": os.sys.version.split()[0],
        "log_path": str(log),
        "log_size": log_size,
        "log_mtime": log_mtime,
        "time": time.time(),
    }
    resp = JSONResponse(payload)
    _ttl_set(key, resp.body)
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


@router.get("/api/dashboard/queue")
async def queue_state():
    return JSONResponse({"items": _queue_items(), "time": time.time()})


@router.get("/api/dashboard/events")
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


def _iso_ts(v):
    """Epoch seconds -> ISO-8601 UTC string; None when unparseable."""
    try:
        return datetime.fromtimestamp(float(v), tz=UTC).isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _paused_items() -> list[dict]:
    """Normalized paused-PR entries for ``repo_memory/paused_prs.json``.

    The file is ``{"owner/repo#N": {"paused_at": epoch, "paused_by": login}}``.
    Missing/corrupt state yields ``[]`` — paused is advisory, never fatal.
    """
    try:
        path = pr_pause_state.paused_prs_path()
    except (OSError, ValueError):
        return []
    raw = _read_json(path)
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


@router.get("/api/dashboard/paused")
async def paused_prs():
    """Auto-review pause state (``/pause`` command) for inbox badges."""
    return JSONResponse({"items": _paused_items(), "time": time.time()})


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


# ---------------------------------------------------------------------------
# Repo memory viewer: per-repo learnings (repo_memory/learnings/<stem>.jsonl,
# written by pr_agent.algo.repo_learnings) plus a tail of distilled feedback
# verdicts (repo_memory/<owner>_<repo>/feedback.jsonl, written by
# pr_agent.tools.pr_feedback). Read-only, whitelist-bounded, fail-open.
# ---------------------------------------------------------------------------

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
        return _REPO_ROOT / "repo_memory"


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


@router.get("/api/dashboard/memory")
async def memory_view():
    key = ("memory", str(_memory_root()))
    hit = _ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    try:
        payload = _memory_payload()
    except Exception:
        payload = {"repos": [], "feedback_tail": [], "time": time.time()}
    resp = JSONResponse(payload)
    _ttl_set(key, resp.body)
    return resp


def _parse_log_events(limit: int = _ACTIVITY_LIMIT) -> list[dict]:
    path = Path(_log_path())
    return _file_cached(path, ("log-events", limit),
                        lambda: _parse_log_events_tail(path, limit))


def _parse_log_events_tail(path: Path, limit: int) -> list[dict]:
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


@router.get("/api/dashboard/activity")
async def activity():
    key = ("activity", str(_log_path()))
    hit = _ttl_get(key)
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
    _ttl_set(key, resp.body)
    return resp


def _eval_summary(path: Path) -> dict | None:
    d = _read_json(path)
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


# Whitelisted, non-secret settings surfaced on the Settings tab. Anything not
# listed here — openai.key, github.webhook_secret, github.user_token,
# github.private_key, and every other *_key/*_token/*_secret — is never read
# into the response. Values come from the merged Dynaconf settings, so
# .secrets.toml overrides are reflected but secrets themselves stay out.
_SETTINGS_GROUPS = [
    ("model", "CONFIG", [
        "model", "fallback_models", "model_weak", "ai_timeout",
        "http_request_timeout", "num_retries", "retry_same_model_on_timeout",
        "retry_same_model_on_length", "response_language", "log_level",
        "max_output_tokens", "custom_model_max_tokens",
        "publish_output", "publish_output_progress",
    ]),
    ("github", "GITHUB", [
        "deployment_type", "app_id", "installation_id",
    ]),
    ("openai", "OPENAI", [
        # api_base only — the API key itself is never exposed.
        "api_base",
    ]),
    ("review", "PR_REVIEWER", [
        "enable_large_pr_chunking", "max_number_of_calls",
        "semantic_chunking", "chunk_prior_findings_summary",
        "business_logic_pass_enabled", "business_logic_pass_model",
        "business_logic_pass_timeout_seconds",
        "business_logic_pass_repo_context_max_chars",
        "business_logic_pass_max_chunks",
        "finding_verification_enabled", "finding_verification_batch_size",
        "finding_verification_timeout_seconds",
        "finding_verification_total_timeout_seconds",
        "learnings_enabled", "learnings_max_chars",
        "inline_key_issues", "persistent_inline_comments",
        "num_max_findings", "enable_review_skip", "final_update_message",
        "enable_intro_text", "enable_help_text", "enable_review_coverage_footer",
        "require_risk_assessment", "require_merge_recommendation",
        "require_failure_modes", "review_dimensions_enabled",
    ]),
    ("skills", "SKILLS", [
        "enabled", "paths", "max_skills_tokens",
    ]),
]


def _safe_setting_value(v):
    """Return a JSON-safe scalar/list, redacting anything that looks secret."""
    if isinstance(v, str):
        if (len(v) > 300 or "PRIVATE KEY" in v or "BEGIN " in v
                or "SECRET" in v or "PASSWORD" in v or "API_KEY" in v):
            return "<redacted>"
        return v
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_safe_setting_value(x) for x in v[:50]]
    if isinstance(v, dict):
        from pr_agent.config_utils import is_secret_field_name
        return {str(k): ("<redacted>" if is_secret_field_name(k)
                         else _safe_setting_value(x))
                for k, x in list(v.items())[:50]}
    return str(v)[:300]


@router.get("/api/dashboard/settings")
async def settings_view():
    from pr_agent.config_loader import get_settings

    s = get_settings(use_context=False)
    try:
        from pr_agent import config_utils
        overrides = config_utils.load_override_file(config_utils.overrides_path())
    except Exception:
        overrides = {}
    groups = []
    for section, prefix, keys in _SETTINGS_GROUPS:
        fields = []
        section_overrides = overrides.get(prefix.lower()) or {}
        for key in keys:
            try:
                value = s.get(f"{prefix}.{key.upper()}")
            except Exception:
                value = None
            fields.append({
                "key": key,
                "value": _safe_setting_value(value),
                "overridden": key in section_overrides,
            })
        groups.append({"section": section, "fields": fields})
    return JSONResponse({"groups": groups, "time": time.time()})


@router.get("/api/dashboard/benchmarks")
async def benchmarks():
    research = _REPO_ROOT / "research"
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


# ---------------------------------------------------------------------------
# Review-run store (repo_memory/review_runs.jsonl) — one JSON object per line,
# appended by the review pipeline. Written by a concurrent agent; this module
# only reads it and must tolerate a missing/empty/malformed file.
# ---------------------------------------------------------------------------

_RUNS_REL_PATH = Path("repo_memory") / "review_runs.jsonl"
_RUNS_TAIL_LINES = 500
_RUNS_TAIL_BYTES = 512 * 1024
_RUN_TEXT_FIELDS = ("ts", "repo", "pr", "level", "trigger", "command",
                    "outcome", "model", "error", "head_sha", "author",
                    "verdict", "gate_status")
_RUN_COUNT_FIELDS = ("findings_count", "p0_count", "p1_count", "p2_count",
                     "p3_count")
_RUN_TOKEN_FIELDS = ("prompt_tokens", "completion_tokens",
                     "cache_read_tokens", "cache_creation_tokens",
                     "total_tokens")
_FINDING_KEYS = ("severity", "file", "line", "title", "finding_id",
                 "content", "reasoning", "reproduction", "fix_prompt",
                 "category", "confidence", "end_line",
                 "suggestion")
_FINDING_MAX_ITEMS = 20
_FINDING_FIELD_MAX = 500
# Per-field caps mirror review_run_store's truncation bounds; everything is
# stringified on the way out, so these bound the serialized size.
_FINDING_FIELD_MAX_CHARS = {
    "content": 800,
    "reasoning": 400,
    "reproduction": 600,
    "fix_prompt": 600,
    "category": 40,
    "confidence": 40,
    "end_line": 20,
    "suggestion": 800,
}


def _runs_path() -> Path:
    return _REPO_ROOT / _RUNS_REL_PATH


def _tail_lines(path: Path, max_lines: int) -> list[str]:
    """Return the last ``max_lines`` lines of ``path`` without loading it all."""
    try:
        size = path.stat().st_size
        offset = max(0, size - _RUNS_TAIL_BYTES)
        with path.open("rb") as f:
            # The tail may begin mid-line; the first line is partial only when
            # the byte before the offset is not a newline (offset 0 is a boundary).
            partial_first = False
            if offset > 0:
                f.seek(offset - 1)
                partial_first = f.read(1) != b"\n"
            f.seek(offset)
            raw = f.read()
    except OSError:
        return []
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    # Drop the partial first line; keep it when the seek landed on a boundary.
    if partial_first and lines:
        lines = lines[1:]
    return lines[-max_lines:]


def _coerce_int(v):
    if isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _coerce_float(v):
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _sanitize_findings(v) -> list:
    """Whitelist + bound the findings array before it leaves the API.

    The writer already caps at 20 items, but the jsonl file is local state and
    could be corrupted — re-validate shape and truncate string fields.
    """
    if not isinstance(v, list):
        return []
    out = []
    for item in v[:_FINDING_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        f = {}
        for k in _FINDING_KEYS:
            val = item.get(k)
            if val is None or isinstance(val, bool):
                continue
            if not isinstance(val, (str, int, float)):
                continue
            cap = _FINDING_FIELD_MAX_CHARS.get(k, _FINDING_FIELD_MAX)
            f[k] = str(val)[:cap]
        if f:
            out.append(f)
    return out


_TRIAGE_ITEM_KEYS = ("severity", "file", "title")
_TRIAGE_MAX_ITEMS = 10
_TRIAGE_FIELD_MAX = 300


def _sanitize_triage(v) -> dict | None:
    """Whitelist the compact triage payload stored on run records."""
    if not isinstance(v, dict):
        return None
    items = v.get("items")
    if not isinstance(items, list):
        return None
    out_items = []
    for item in items[:_TRIAGE_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        it = {}
        for k in _TRIAGE_ITEM_KEYS:
            val = item.get(k)
            if val is None or isinstance(val, bool):
                continue
            if not isinstance(val, (str, int, float)):
                continue
            it[k] = str(val)[:_TRIAGE_FIELD_MAX]
        if it:
            out_items.append(it)
    count = _coerce_int(v.get("count"))
    return {"count": count if count is not None else len(out_items),
            "items": out_items}


def _sanitize_outdated(v) -> dict | None:
    """Whitelist the outdated-rate payload stored on run records."""
    if not isinstance(v, dict):
        return None
    rate = _coerce_float(v.get("rate"))
    resolved = _coerce_int(v.get("resolved"))
    total = _coerce_int(v.get("total"))
    if rate is None and resolved is None and total is None:
        return None
    return {"rate": rate, "resolved": resolved, "total": total}


def _normalize_run(d: dict) -> dict:
    rec = {k: d.get(k) for k in _RUN_TEXT_FIELDS}
    for k in _RUN_COUNT_FIELDS:
        rec[k] = _coerce_int(d.get(k))
    rec["duration_s"] = _coerce_float(d.get("duration_s"))
    rec["score"] = _coerce_float(d.get("score"))
    rec["cost_usd"] = _coerce_float(d.get("cost_usd"))
    for k in _RUN_TOKEN_FIELDS:
        rec[k] = _coerce_int(d.get(k))
    rec["findings"] = _sanitize_findings(d.get("findings"))
    rec["triage"] = _sanitize_triage(d.get("triage"))
    rec["outdated"] = _sanitize_outdated(d.get("outdated"))
    rec["stage_tokens"] = _sanitize_stage_tokens(d.get("stage_tokens"))
    rec["gate_failed_count"] = _coerce_int(d.get("gate_failed_count"))
    rec["ratings"] = _sanitize_ratings(d.get("ratings"))
    # Keep the documented field order stable for consumers.
    return {
        "ts": rec["ts"], "repo": rec["repo"], "pr": rec["pr"],
        "level": rec["level"], "trigger": rec["trigger"],
        "command": rec["command"], "outcome": rec["outcome"],
        "findings_count": rec["findings_count"], "p0_count": rec["p0_count"],
        "p1_count": rec["p1_count"], "p2_count": rec["p2_count"],
        "p3_count": rec["p3_count"],
        "duration_s": rec["duration_s"], "model": rec["model"],
        "error": rec["error"], "head_sha": rec["head_sha"],
        "author": rec["author"], "score": rec["score"],
        "verdict": rec["verdict"],
        "findings": rec["findings"], "triage": rec["triage"],
        "outdated": rec["outdated"],
        "prompt_tokens": rec["prompt_tokens"],
        "completion_tokens": rec["completion_tokens"],
        "cache_read_tokens": rec["cache_read_tokens"],
        "cache_creation_tokens": rec["cache_creation_tokens"],
        "total_tokens": rec["total_tokens"],
        "cost_usd": rec["cost_usd"],
        "stage_tokens": rec["stage_tokens"],
        "gate_status": rec["gate_status"],
        "gate_failed_count": rec["gate_failed_count"],
        "ratings": rec["ratings"],
    }


_STAGE_TOKEN_VALUE_KEYS = ("calls", "prompt_tokens", "completion_tokens",
                           "total_tokens", "cache_read_tokens",
                           "cache_creation_tokens")
_MAX_STAGE_TOKEN_STAGES = 32


_RATING_KEYS = ("security", "reliability", "maintainability")


def _sanitize_ratings(v) -> dict | None:
    """Whitelist the A-E quality ratings stored on run records."""
    if not isinstance(v, dict):
        return None
    out = {}
    for k in _RATING_KEYS:
        r = str(v.get(k) or "")[:1].upper()
        if r in {"A", "B", "C", "D", "E"}:
            out[k] = r
    return out or None


def _sanitize_stage_tokens(v) -> dict | None:
    """Whitelist the per-stage token map stored on run records."""
    if not isinstance(v, dict):
        return None
    out: dict[str, dict] = {}
    for stage, entry in v.items():
        if len(out) >= _MAX_STAGE_TOKEN_STAGES:
            break
        if not isinstance(entry, dict):
            continue
        name = str(stage or "other")[:64]
        bucket = {}
        for k in _STAGE_TOKEN_VALUE_KEYS:
            n = _coerce_int(entry.get(k))
            if n is not None:
                bucket[k] = n
        if bucket:
            out[name] = bucket
    return out or None


def _parse_review_runs_tail() -> list[dict]:
    runs = []
    for line in _tail_lines(_runs_path(), _RUNS_TAIL_LINES):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        runs.append(_normalize_run(d))
    runs.reverse()  # file is append-ordered; surface newest first
    return runs


def _read_review_runs() -> list[dict]:
    """Parsed tail of review_runs.jsonl, newest first. Never raises.

    Memoized on the file's (size, mtime_ns): appends are picked up on the
    next request, so callers never see staler-than-one-stat data.
    """
    return _file_cached(_runs_path(), "runs", _parse_review_runs_tail)


@router.get("/api/dashboard/runs")
async def review_runs(repo: str = "", pr: str = "", outcome: str = "",
                      limit: int = 100, findings: str = ""):
    limit = max(1, min(int(limit or 100), _RUNS_TAIL_LINES))
    key = ("runs", str(_runs_path()), repo, pr, outcome, limit, findings)
    hit = _ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    runs = _read_review_runs()
    if repo:
        want = repo.strip().lower()
        runs = [r for r in runs
                if str(r.get("repo") or "").lower() == want]
    if pr:
        want = pr.strip()
        runs = [r for r in runs if str(r.get("pr") or "") == want]
    if outcome:
        want = outcome.strip().lower()
        runs = [r for r in runs
                if str(r.get("outcome") or "").lower() == want]
    out = runs[:limit]
    if findings == "summary":
        out = [{**r, "findings": [],
                "findings_summary": _run_findings_summary(r)} for r in out]
    resp = JSONResponse(out)
    _ttl_set(key, resp.body)
    return resp


# ---------------------------------------------------------------------------
# PR detail (Cubic/Greptile-style): GitHub PR metadata + per-file patches plus
# the latest review run's findings for the same repo+pr. The GitHub fetch
# fails soft — any API/credential error still returns 200 with meta=None so
# the UI degrades to the findings-only view. Tokens are never logged.
# ---------------------------------------------------------------------------

_PR_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_PR_DETAIL_FILES_MAX = 100
_PR_DETAIL_PATCH_BUDGET = 150_000
_PR_DETAIL_TTL_S = 60.0
# GitHub caps compare files at 300 with no pagination — a full page means the
# touched set may be incomplete, so the scope verdict is inconclusive.
_PR_STALE_FILES_MAX = 300


def _norm_repo_path(p) -> str:
    p = str(p or "")
    return p[2:] if p.startswith("./") else p


def _stale_scope(repo: str, run_sha: str, head_sha: str, finding_files: set) -> dict:
    """Classify whether commits since the artifact's run touched finding files.

    Returns {"scope": "findings"|"none"|"unknown", ...}; "unknown" covers API
    failures and the 300-file compare cap — callers should treat it as stale.
    """
    try:
        compare = _github_client().get_repo(repo).compare(run_sha, head_sha)
        files = list(compare.files)
        if len(files) >= _PR_STALE_FILES_MAX:
            return {"scope": "unknown"}
        touched = set()
        for f in files:
            for attr in ("filename", "previous_filename"):
                name = getattr(f, attr, None)
                if name:
                    touched.add(_norm_repo_path(name))
        overlap = sorted(touched & {_norm_repo_path(x) for x in finding_files})
        return {"scope": "findings" if overlap else "none",
                "overlap": overlap, "touched": len(touched)}
    except Exception:
        return {"scope": "unknown"}


def _github_client():
    """Build an authenticated PyGithub client from the configured credentials.

    Prefers the GitHub App installation token (app_id + private_key +
    installation_id) and falls back to ``github.user_token``. Raises when no
    usable credential is configured.
    """
    from github import Auth, Github
    from pr_agent.config_loader import get_settings

    gh = get_settings().github
    app_id = getattr(gh, "app_id", None)
    private_key = getattr(gh, "private_key", None)
    installation_id = getattr(gh, "installation_id", None)
    if app_id and private_key and installation_id:
        auth = Auth.AppInstallationAuth(
            Auth.AppAuth(app_id=str(app_id), private_key=private_key),
            installation_id=int(installation_id),
        )
    else:
        token = getattr(gh, "user_token", None)
        if not token:
            raise ValueError("no GitHub credentials configured")
        auth = Auth.Token(token)
    return Github(auth=auth)


def _cap_file_patches(files: list) -> list:
    """Attach capped ``patch`` text to raw file entries.

    Patches are included while the accumulated patch text stays under
    ``_PR_DETAIL_PATCH_BUDGET`` chars; the first file that would overflow —
    and every file after it — gets ``patch=""`` and
    ``patch_truncated=True``. Filename/status/stats are always kept.
    """
    out = []
    budget = _PR_DETAIL_PATCH_BUDGET
    exhausted = False
    for f in files:
        patch = str(getattr(f, "patch", None) or "")
        entry = {
            "filename": getattr(f, "filename", "") or "",
            "status": getattr(f, "status", "") or "",
            "additions": getattr(f, "additions", 0) or 0,
            "deletions": getattr(f, "deletions", 0) or 0,
            "patch": "",
            "patch_truncated": False,
        }
        if not exhausted and patch and len(patch) <= budget:
            entry["patch"] = patch
            budget -= len(patch)
        elif patch:
            exhausted = True
            entry["patch_truncated"] = True
        out.append(entry)
    return out


def _fetch_pr_detail(repo: str, pr_number: int):
    """Return ``(meta, files)`` for a pull request; raises on API errors."""
    client = _github_client()
    pull = client.get_repo(repo).get_pull(pr_number)
    user = getattr(pull, "user", None)
    base = getattr(pull, "base", None)
    head = getattr(pull, "head", None)
    meta = {
        "title": getattr(pull, "title", None),
        "state": getattr(pull, "state", None),
        "user": getattr(user, "login", None),
        "additions": getattr(pull, "additions", None),
        "deletions": getattr(pull, "deletions", None),
        "changed_files": getattr(pull, "changed_files", None),
        "html_url": getattr(pull, "html_url", None),
        "base_ref": getattr(base, "ref", None),
        "head_ref": getattr(head, "ref", None),
        "head_sha": getattr(head, "sha", None),
    }
    # PaginatedList slicing fetches only the pages needed for the cap.
    files = _cap_file_patches(pull.get_files()[:_PR_DETAIL_FILES_MAX])
    return meta, files


def _latest_pr_success_runs(repo: str, pr: str) -> list:
    """Successful run records for repo+pr, newest first."""
    want_repo = repo.lower()
    matched = [
        r for r in _read_review_runs()
        if str(r.get("repo") or "").lower() == want_repo
        and str(r.get("pr") or "") == pr
        and _run_is_success(r)
    ]
    return matched


@router.get("/api/dashboard/pr")
async def pr_detail(repo: str = "", pr: str = "", patches: str = ""):
    repo = (repo or "").strip()
    pr = (pr or "").strip()
    if not _PR_REPO_RE.match(repo) or not pr.isdigit():
        return JSONResponse({"error": "repo must be 'owner/name' and pr a number"},
                            status_code=400)
    key = ("pr-detail", repo.lower(), pr, patches)
    hit = _ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    successes = _latest_pr_success_runs(repo, pr)
    findings = []
    for r in successes:
        f = r.get("findings")
        if isinstance(f, list) and f:
            findings = f
            break
    else:
        if successes:
            f = successes[0].get("findings")
            findings = f if isinstance(f, list) else []
    score = None
    run_sha = None
    if successes:
        s = successes[0].get("score")
        score = s if isinstance(s, (int, float)) and not isinstance(s, bool) else None
        run_sha = successes[0].get("head_sha") or None
    try:
        meta, files = _fetch_pr_detail(repo, int(pr))
        error = None
    except Exception as e:
        meta, files = None, []
        error = f"{type(e).__name__}: {e}"
    if patches == "summary" and files:
        files = [{k: f.get(k) for k in
                  ("filename", "status", "additions", "deletions")}
                 for f in files]
    stale = None
    head_sha = (meta or {}).get("head_sha")
    if head_sha and run_sha and str(run_sha) != str(head_sha):
        ffiles = {f.get("file") for f in findings
                  if isinstance(f, dict) and f.get("file")}
        stale = _stale_scope(repo, str(run_sha), str(head_sha), ffiles)
    resp = JSONResponse({
        "meta": meta,
        "files": files,
        "findings": findings,
        "score": score,
        "stale": stale,
        "error": error,
        "time": time.time(),
    })
    _ttl_set(key, resp.body, ttl_s=_PR_DETAIL_TTL_S)
    return resp


def _run_date(ts) -> str | None:
    """Extract YYYY-MM-DD from an ISO timestamp; None if unparseable."""
    if not isinstance(ts, str) or len(ts) < 10:
        return None
    head = ts[:10]
    try:
        datetime.strptime(head, "%Y-%m-%d")
    except ValueError:
        return None
    return head


_SEVERITY_COUNT_KEYS = ("p0_count", "p1_count", "p2_count", "p3_count")
_SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_SEVERITY_NAME = {v: k for k, v in _SEVERITY_RANK.items()}


def _run_is_success(r: dict) -> bool:
    return str(r.get("outcome") or "").strip().lower() == "success"


def _run_findings_total(r: dict) -> int:
    """Sum of the per-severity finding counts, matching findings_by_severity."""
    total = 0
    for k in _SEVERITY_COUNT_KEYS:
        v = r.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            total += int(v)
    return total


def _run_findings_summary(r: dict) -> dict | None:
    """Counts/severities/categories for ``?findings=summary`` list mode."""
    findings = r.get("findings")
    if not isinstance(findings, list) or not findings:
        return None
    by_sev: Counter = Counter()
    by_cat: Counter = Counter()
    for f in findings:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity") or "").strip().upper()
        if sev:
            by_sev[sev] += 1
        cat = str(f.get("category") or "").strip().lower()
        if cat:
            by_cat[cat] += 1
    total = _coerce_int(r.get("findings_count"))
    return {"total": total if total is not None else len(findings),
            "by_severity": dict(by_sev),
            "by_category": dict(by_cat.most_common(8))}


def _avg_duration(values: list) -> float | None:
    vals = [v for v in values
            if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(vals) / len(vals), 2) if vals else None


@router.get("/api/dashboard/analytics")
async def analytics(compact: bool = False):
    # Cache key carries the runs-file stat, so an unchanged file serves the
    # same payload no matter how often clients poll; the 30s TTL is only a
    # backstop for inputs outside the file (reaction learnings, day rollover).
    try:
        _st = _runs_path().stat()
        runs_sig = (_st.st_size, _st.st_mtime_ns)
    except OSError:
        runs_sig = None
    key = ("analytics", str(_runs_path()), runs_sig, bool(compact),
           datetime.now(timezone.utc).date().isoformat())
    hit = _ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    all_runs = _read_review_runs()
    # Synthetic __close__ records (pull_request closed webhooks) are not
    # reviews: exclude them from every review aggregate and feed them to the
    # resolution section below instead.
    closures = [r for r in all_runs
                if str(r.get("command") or "") == review_run_store.PR_CLOSE_COMMAND]
    runs = [r for r in all_runs
            if str(r.get("command") or "") != review_run_store.PR_CLOSE_COMMAND]
    # compact mode skips the per-entity detail aggregates (per_repo /
    # per_author / per_model / findings_by_file) — empty inputs, empty output.
    detail_runs = runs if not compact else []
    total = len(runs)
    successes = sum(1 for r in runs if _run_is_success(r))
    severity = {"p1": 0, "p2": 0, "p3": 0}
    for r in runs:
        for k in severity:
            v = r.get(f"{k}_count")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                severity[k] += int(v)
    durations = [r["duration_s"] for r in runs
                 if isinstance(r.get("duration_s"), (int, float))
                 and not isinstance(r.get("duration_s"), bool)]
    avg_duration = round(sum(durations) / len(durations), 2) if durations else None
    # Latency percentiles (nearest-rank) — avg alone hides the tail that
    # matters for webhook UX on large PRs.
    dur_sorted = sorted(durations)

    def _pctile(p: int):
        if not dur_sorted:
            return None
        idx = max(0, min(len(dur_sorted) - 1,
                         (p * len(dur_sorted) + 99) // 100 - 1))
        return round(dur_sorted[idx], 2)

    latency = {"runs": len(durations),
               "p50": _pctile(50), "p90": _pctile(90), "p95": _pctile(95)}

    today = datetime.now(timezone.utc).date()
    per_day = { (today - timedelta(days=i)).isoformat(): 0
                for i in range(13, -1, -1) }
    findings_per_day = {d: 0 for d in per_day}
    for r in runs:
        d = _run_date(r.get("ts"))
        if d in per_day:
            per_day[d] += 1
            findings_per_day[d] += _run_findings_total(r)
    reviews_per_day = [{"date": d, "count": c}
                       for d, c in sorted(per_day.items())]
    findings_trend = [{"date": d, "count": c}
                      for d, c in sorted(findings_per_day.items())]

    repo_counts = Counter(
        str(r.get("repo")) for r in runs if r.get("repo"))
    model_counts = Counter(
        str(r.get("model")) for r in runs if r.get("model"))

    # --- Rich table aggregates (all derived from the same `runs` tail) ---
    per_repo_map: dict[str, dict] = {}
    for r in detail_runs:
        repo = str(r.get("repo") or "").strip()
        if not repo:
            continue
        agg = per_repo_map.get(repo)
        if agg is None:
            agg = {"repo": repo, "reviews": 0, "successes": 0,
                   "durations": [], "findings_total": 0,
                   "p0": 0, "p1": 0, "p2": 0, "p3": 0,
                   "last_seen": None}
            per_repo_map[repo] = agg
        agg["reviews"] += 1
        if _run_is_success(r):
            agg["successes"] += 1
        d = r.get("duration_s")
        if isinstance(d, (int, float)) and not isinstance(d, bool):
            agg["durations"].append(d)
        for i, k in enumerate(_SEVERITY_COUNT_KEYS):
            v = r.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                agg[f"p{i}"] += int(v)
                agg["findings_total"] += int(v)
        ts = r.get("ts")
        if isinstance(ts, str) and ts and (
                agg["last_seen"] is None or ts > agg["last_seen"]):
            agg["last_seen"] = ts
    per_repo = []
    for agg in per_repo_map.values():
        reviews = agg["reviews"]
        per_repo.append({
            "repo": agg["repo"],
            "reviews": reviews,
            "successes": agg["successes"],
            "success_rate": round(agg["successes"] / reviews, 4)
            if reviews else None,
            "avg_duration_s": _avg_duration(agg["durations"]),
            "findings_total": agg["findings_total"],
            "p0": agg["p0"], "p1": agg["p1"], "p2": agg["p2"],
            "p3": agg["p3"],
            "last_seen": agg["last_seen"],
        })
    per_repo.sort(key=lambda a: (-a["reviews"], a["repo"]))
    per_repo = per_repo[:20]

    # Per-PR-author rollup. Runs recorded before the author field existed
    # (or from providers that don't expose a login) are skipped.
    per_author_map: dict[str, dict] = {}
    for r in detail_runs:
        author = str(r.get("author") or "").strip()
        if not author:
            continue
        agg = per_author_map.get(author)
        if agg is None:
            agg = {"author": author, "reviews": 0, "successes": 0,
                   "findings_total": 0,
                   "p0": 0, "p1": 0, "p2": 0, "p3": 0,
                   "last_seen": None}
            per_author_map[author] = agg
        agg["reviews"] += 1
        if _run_is_success(r):
            agg["successes"] += 1
        for i, k in enumerate(_SEVERITY_COUNT_KEYS):
            v = r.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                agg[f"p{i}"] += int(v)
                agg["findings_total"] += int(v)
        ts = r.get("ts")
        if isinstance(ts, str) and ts and (
                agg["last_seen"] is None or ts > agg["last_seen"]):
            agg["last_seen"] = ts
    per_author = [{
        "author": a["author"],
        "reviews": a["reviews"],
        "successes": a["successes"],
        "findings_total": a["findings_total"],
        "p0": a["p0"], "p1": a["p1"], "p2": a["p2"], "p3": a["p3"],
        "last_seen": a["last_seen"],
    } for a in per_author_map.values()]
    per_author.sort(key=lambda a: (-a["reviews"], a["author"]))
    per_author = per_author[:20]

    per_model_map: dict[str, dict] = {}
    for r in detail_runs:
        model = str(r.get("model") or "").strip()
        if not model:
            continue
        agg = per_model_map.get(model)
        if agg is None:
            agg = {"model": model, "calls": 0, "successes": 0,
                   "durations": [], "findings_total": 0}
            per_model_map[model] = agg
        agg["calls"] += 1
        if _run_is_success(r):
            agg["successes"] += 1
        d = r.get("duration_s")
        if isinstance(d, (int, float)) and not isinstance(d, bool):
            agg["durations"].append(d)
        agg["findings_total"] += _run_findings_total(r)
    per_model = [{
        "model": a["model"],
        "calls": a["calls"],
        "failures": a["calls"] - a["successes"],
        "avg_duration_s": _avg_duration(a["durations"]),
        "findings_total": a["findings_total"],
    } for a in per_model_map.values()]
    per_model.sort(key=lambda a: (-a["calls"], a["model"]))
    per_model = per_model[:20]

    command_counts = Counter(
        str(r.get("command") or "").strip()
        for r in runs if str(r.get("command") or "").strip())
    per_command = [{"command": c, "count": n}
                   for c, n in sorted(command_counts.items(),
                                      key=lambda kv: (-kv[1], kv[0]))]

    # Outdated-rate / suggestion-adoption aggregate (P1-7): pool resolved and
    # tracked-finding counts across runs that carry the metric; older records
    # simply lack the field and contribute nothing.
    outdated_resolved = outdated_total = outdated_runs = 0
    for r in runs:
        o = r.get("outdated")
        if not isinstance(o, dict):
            continue
        res = _coerce_int(o.get("resolved"))
        tot = _coerce_int(o.get("total"))
        if res is not None and tot is not None and tot > 0:
            outdated_resolved += res
            outdated_total += tot
            outdated_runs += 1

    # Acceptance analytics (Graphite parity): the per-run `outdated` metric
    # (resolved/total of previously-reported findings) bucketed per day, plus
    # a per-category findings breakdown once findings carry `category`.
    acceptance_by_day: dict[str, dict] = {d: {"resolved": 0, "total": 0}
                                          for d in per_day}
    category_counts: Counter = Counter()
    for r in runs:
        o = r.get("outdated")
        if isinstance(o, dict):
            d = _run_date(r.get("ts"))
            if d in acceptance_by_day:
                res = _coerce_int(o.get("resolved"))
                tot = _coerce_int(o.get("total"))
                if res is not None and tot is not None and tot > 0:
                    acceptance_by_day[d]["resolved"] += res
                    acceptance_by_day[d]["total"] += tot
        findings = r.get("findings")
        if isinstance(findings, list):
            for f in findings:
                if not isinstance(f, dict):
                    continue
                cat = str(f.get("category") or "").strip().lower()
                if cat:
                    category_counts[cat] += 1
    acceptance_trend = [
        {"date": d, "resolved": v["resolved"], "total": v["total"],
         "rate": round(v["resolved"] / v["total"], 4) if v["total"] else None}
        for d, v in sorted(acceptance_by_day.items()) if v["total"]]
    findings_by_category = [
        {"category": c, "count": n}
        for c, n in sorted(category_counts.items(),
                           key=lambda kv: (-kv[1], kv[0]))[:12]]

    # Quality gate + ratings analytics (SonarQube parity): pass/fail/skip
    # counts over evaluated runs, a per-day gate trend, and the A-E rating
    # distribution per software quality. Absent fields -> quality=None.
    gate_counts: Counter = Counter()
    rating_counts = {q: Counter() for q in
                     ("security", "reliability", "maintainability")}
    gate_by_day: dict[str, dict] = {}
    for r in runs:
        gs = str(r.get("gate_status") or "").strip().lower()
        if gs in ("passed", "failed", "skipped"):
            gate_counts[gs] += 1
            d = _run_date(r.get("ts"))
            if d:
                slot = gate_by_day.setdefault(
                    d, {"passed": 0, "failed": 0, "skipped": 0})
                slot[gs] += 1
        ratings = r.get("ratings")
        if isinstance(ratings, dict):
            for q, counter in rating_counts.items():
                letter = str(ratings.get(q) or "").strip().upper()[:1]
                if letter in {"A", "B", "C", "D", "E"}:
                    counter[letter] += 1
    gate_evaluated = gate_counts["passed"] + gate_counts["failed"]
    quality = None
    if gate_counts or any(rating_counts[q] for q in rating_counts):
        quality = {
            "evaluated": gate_evaluated,
            "passed": gate_counts["passed"],
            "failed": gate_counts["failed"],
            "skipped": gate_counts["skipped"],
            "pass_rate": (round(gate_counts["passed"] / gate_evaluated, 4)
                          if gate_evaluated else None),
            "per_day": [{"date": d, **gate_by_day[d]}
                        for d in sorted(gate_by_day)],
            "ratings": {q: dict(sorted(rating_counts[q].items()))
                        for q in rating_counts if rating_counts[q]},
        }

    # Reaction learnings (R1.5): 👍/👎 signals captured from bot review
    # comments, counted per repo. kind="reaction" records only; other
    # learning kinds are feedback text, not votes.
    reactions = {"positive": 0, "negative": 0, "records": 0, "per_repo": {}}
    try:
        from pr_agent.algo.repo_memory import repo_memory_root
        from pr_agent.algo.feedback_store import iter_jsonl
        learn_dir = repo_memory_root() / "learnings"
        if learn_dir.is_dir():
            for jf in sorted(learn_dir.glob("*.jsonl")):
                repo = jf.stem
                for rec in iter_jsonl(jf):
                    if rec.get("kind") != "reaction":
                        continue
                    sent = str(rec.get("sentiment") or "").strip().lower()
                    if sent not in ("positive", "negative"):
                        continue
                    reactions[sent] += 1
                    reactions["records"] += 1
                    slot = reactions["per_repo"].setdefault(
                        repo, {"positive": 0, "negative": 0})
                    slot[sent] += 1
    except Exception:
        pass

    outcome_counts = Counter(
        (str(r.get("outcome") or "").strip().lower() or "unknown")
        for r in runs)
    per_outcome = [{"outcome": o, "count": n}
                   for o, n in sorted(outcome_counts.items(),
                                      key=lambda kv: (-kv[1], kv[0]))]

    error_counts = Counter()
    for r in runs:
        err = str(r.get("error") or "").strip()
        if err:
            error_counts[err[:160]] += 1
    top_errors = [{"error": e, "count": n}
                  for e, n in sorted(error_counts.items(),
                                     key=lambda kv: (-kv[1], kv[0]))[:10]]

    file_stats: dict[str, list] = {}
    for r in detail_runs:
        findings = r.get("findings")
        if not isinstance(findings, list):
            continue
        for f in findings:
            if not isinstance(f, dict):
                continue
            fname = str(f.get("file") or "").strip() or "(unknown)"
            stat = file_stats.get(fname)
            if stat is None:
                stat = [0, len(_SEVERITY_RANK)]
                file_stats[fname] = stat
            stat[0] += 1
            sev = str(f.get("severity") or "").strip().upper()
            rank = _SEVERITY_RANK.get(sev)
            if rank is not None and rank < stat[1]:
                stat[1] = rank
    findings_by_file = [{
        "file": fn,
        "count": st[0],
        "worst_severity": _SEVERITY_NAME.get(st[1]),
    } for fn, st in file_stats.items()]
    findings_by_file.sort(key=lambda a: (-a["count"], a["file"]))
    findings_by_file = findings_by_file[:15]

    # --- PR-closure resolution proxies -------------------------------------
    # __close__ records mark pull_request closed webhooks. There is no local
    # per-finding thread-resolution signal (finding lifecycle state lives in
    # the PR's hidden review-state marker, not in repo_memory), so v1 reports
    # honest proxies: for each distinct closed/merged PR we join the newest
    # successful review run and aggregate its finding total and score.
    # TODO(true-resolution): join finding_ids against review_finding_state
    # resolved markers (requires fetching PR review comments at close time).
    latest_success_by_pr: dict[tuple[str, str], dict] = {}
    for r in runs:  # newest first — first hit per PR is the latest success
        if not _run_is_success(r):
            continue
        repo_key = str(r.get("repo") or "").strip().lower()
        pr_key = str(r.get("pr") or "").strip()
        if repo_key and pr_key:
            latest_success_by_pr.setdefault((repo_key, pr_key), r)

    def _closure_key(c: dict) -> tuple[str, str]:
        return (str(c.get("repo") or "").strip().lower(),
                str(c.get("pr") or "").strip())

    merged_prs = closed_prs = 0
    reviews_on_merged = 0
    findings_on_merged: list[float] = []
    scores_on_merged: list[float] = []
    seen_closures: set[tuple[str, str]] = set()
    author_res: dict[str, dict] = {}
    for c in closures:
        outcome = str(c.get("outcome") or "").strip().lower()
        key = _closure_key(c)
        if not key[0] or not key[1] or key in seen_closures:
            continue
        seen_closures.add(key)
        if outcome == "merged":
            merged_prs += 1
        elif outcome == "closed":
            closed_prs += 1
        else:
            continue
        run = latest_success_by_pr.get(key)
        if run is None:
            continue
        if outcome == "merged":
            reviews_on_merged += 1
            findings_on_merged.append(float(_run_findings_total(run)))
            score = run.get("score")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                scores_on_merged.append(float(score))
            author = str(run.get("author") or "").strip()
            if author:
                agg = author_res.setdefault(
                    author, {"author": author, "merged_prs": 0,
                             "findings": [], "scores": []})
                agg["merged_prs"] += 1
                agg["findings"].append(float(_run_findings_total(run)))
                if isinstance(score, (int, float)) and not isinstance(score, bool):
                    agg["scores"].append(float(score))
    resolution = {
        "merged_prs": merged_prs,
        "closed_prs": closed_prs,
        "reviews_on_merged": reviews_on_merged,
        "avg_findings_on_merged": (
            round(sum(findings_on_merged) / len(findings_on_merged), 2)
            if findings_on_merged else None),
        # Mean merge-readiness score of the last successful review on each
        # merged PR (None when no merged PR carried a score).
        "score_on_merged": (
            round(sum(scores_on_merged) / len(scores_on_merged), 2)
            if scores_on_merged else None),
        "per_author": [{
            "author": a["author"],
            "merged_prs": a["merged_prs"],
            "avg_findings": round(sum(a["findings"]) / len(a["findings"]), 2),
            "avg_score": (round(sum(a["scores"]) / len(a["scores"]), 2)
                          if a["scores"] else None),
        } for a in sorted(author_res.values(),
                          key=lambda a: (-a["merged_prs"], a["author"]))[:10]],
    }

    # --- Token/cache usage --------------------------------------------------
    # Only runs carrying token fields contribute; records written before
    # usage tracking (or whose provider reported none) lack the keys and are
    # skipped, so `tokens` stays empty until real usage data exists.
    token_runs = [
        r for r in runs
        if any(isinstance(r.get(k), int) and not isinstance(r.get(k), bool)
               for k in _RUN_TOKEN_FIELDS)
    ]
    tokens: dict = {}
    if token_runs:
        totals = {k: 0 for k in _RUN_TOKEN_FIELDS}
        day_tokens = {d: dict.fromkeys(_RUN_TOKEN_FIELDS, 0) for d in per_day}
        day_cost: dict[str, float] = {}
        model_tokens: dict[str, dict] = {}
        cost_total = 0.0
        has_cost = False
        for r in token_runs:
            day = _run_date(r.get("ts"))
            day_bucket = day_tokens.get(day) if day else None
            cost = r.get("cost_usd")
            cost_val = (float(cost) if isinstance(cost, (int, float))
                        and not isinstance(cost, bool) else None)
            for k in _RUN_TOKEN_FIELDS:
                v = r.get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    totals[k] += v
                    if day_bucket is not None:
                        day_bucket[k] += v
            if cost_val is not None:
                cost_total += cost_val
                has_cost = True
                if day_bucket is not None:
                    day_cost[day] = day_cost.get(day, 0.0) + cost_val
            model = str(r.get("model") or "").strip()
            if model:
                mt = model_tokens.get(model)
                if mt is None:
                    mt = {"model": model, "runs": 0,
                          **dict.fromkeys(_RUN_TOKEN_FIELDS, 0),
                          "cost_usd": 0.0, "has_cost": False}
                    model_tokens[model] = mt
                mt["runs"] += 1
                for k in _RUN_TOKEN_FIELDS:
                    v = r.get(k)
                    if isinstance(v, int) and not isinstance(v, bool):
                        mt[k] += v
                if cost_val is not None:
                    mt["cost_usd"] += cost_val
                    mt["has_cost"] = True
        totals_out = dict(totals)
        if has_cost:
            totals_out["cost_usd"] = round(cost_total, 6)
        tokens["runs"] = len(token_runs)
        tokens["totals"] = totals_out
        tokens["per_day"] = [
            {"date": d,
             **{k: day_tokens[d][k] for k in _RUN_TOKEN_FIELDS},
             **({"cost_usd": round(day_cost[d], 6)} if d in day_cost else {})}
            for d in sorted(day_tokens)
        ]
        per_model_tokens = []
        for mt in model_tokens.values():
            entry = {"model": mt["model"], "runs": mt["runs"]}
            entry.update({k: mt[k] for k in _RUN_TOKEN_FIELDS})
            if mt["has_cost"]:
                entry["cost_usd"] = round(mt["cost_usd"], 6)
            per_model_tokens.append(entry)
        per_model_tokens.sort(key=lambda a: (-a["runs"], a["model"]))
        tokens["per_model"] = per_model_tokens[:20]
        # Per-stage breakdown (review/verify/business_logic/other) aggregated
        # from record["stage_tokens"]; absent on runs written before C2.
        stage_tokens: dict[str, dict] = {}
        for r in token_runs:
            stages = r.get("stage_tokens")
            if not isinstance(stages, dict):
                continue
            for stage, entry in stages.items():
                if not isinstance(entry, dict):
                    continue
                name = str(stage or "other")[:64]
                agg = stage_tokens.get(name)
                if agg is None:
                    agg = {k: 0 for k in _RUN_TOKEN_FIELDS}
                    agg["calls"] = 0
                    stage_tokens[name] = agg
                agg["calls"] += int(entry.get("calls") or 0)
                for k in _RUN_TOKEN_FIELDS:
                    v = entry.get(k)
                    if isinstance(v, int) and not isinstance(v, bool):
                        agg[k] += v
        if stage_tokens:
            tokens["per_stage"] = [
                {"stage": name, **stage_tokens[name]}
                for name in sorted(
                    stage_tokens,
                    key=lambda n: (-stage_tokens[n]["total_tokens"], n))[:20]
            ]
        prompt_total = totals["prompt_tokens"]
        if prompt_total > 0:
            tokens["cache_hit_rate"] = round(
                totals["cache_read_tokens"] / prompt_total, 4)
        # Cost/volume per PR — Graphite-style unit economics. Denominator is
        # distinct reviewed PRs (repo+pr pairs), not runs, so retriggers on
        # the same PR don't inflate the per-PR cost.
        unique_prs = {
            (str(r.get("repo") or "").strip().lower(),
             str(r.get("pr") or "").strip())
            for r in runs
            if str(r.get("repo") or "").strip() and str(r.get("pr") or "").strip()
        }
        n_prs = len(unique_prs)
        tokens["per_pr"] = {
            "prs": n_prs,
            "total_tokens": totals.get("total_tokens"),
            "tokens_per_pr": (round(totals["total_tokens"] / n_prs)
                              if n_prs and totals.get("total_tokens") else None),
            "cost_per_pr": (round(totals_out["cost_usd"] / n_prs, 6)
                            if n_prs and has_cost else None),
        }

    payload = {
        "reviews_total": total,
        "success_rate": round(successes / total, 4) if total else None,
        "successes": successes,
        "failures": total - successes,
        "findings_by_severity": severity,
        "findings_total": sum(severity.values()),
        "avg_duration_s": avg_duration,
        "latency": latency,
        "reviews_per_day": reviews_per_day,
        "top_repos": [{"repo": k, "count": v}
                      for k, v in repo_counts.most_common(10)],
        "model_usage": dict(model_counts.most_common()),
        "per_repo": per_repo,
        "per_author": per_author,
        "per_model": per_model,
        "per_command": per_command,
        "per_outcome": per_outcome,
        "top_errors": top_errors,
        "findings_by_file": findings_by_file,
        "findings_trend": findings_trend,
        "resolution": resolution,
        "tokens": tokens,
        "outdated": {
            "runs": outdated_runs,
            "resolved": outdated_resolved,
            "total": outdated_total,
            "rate": (round(outdated_resolved / outdated_total, 4)
                     if outdated_total else None),
        },
        "acceptance_trend": acceptance_trend,
        "findings_by_category": findings_by_category,
        "quality": quality,
        "reactions": reactions,
        "time": time.time(),
    }
    if compact:
        for k in ("per_repo", "per_author", "per_model", "findings_by_file"):
            payload.pop(k, None)
    resp = JSONResponse(payload)
    _ttl_set(key, resp.body, ttl_s=_ANALYTICS_TTL_S)
    return resp


# ---------------------------------------------------------------------------
# Eval runner (P0-8). ``--no-llm`` is used instead of ``--dry-run``: dry-run
# still executes the full real-LLM pipeline (and only skips the GitHub issue),
# which fails/hangs when the model gateway is down. ``--no-llm`` validates the
# corpus diffs through the real parser with zero external calls.
# ---------------------------------------------------------------------------

_EVAL_JOBS: dict[str, dict] = {}
_EVAL_MAX_CONCURRENT = 3
_EVAL_MAX_TRACKED = 50


def _eval_job_view(job: dict) -> dict:
    proc = job.get("proc")
    rc = proc.poll() if proc is not None else job.get("returncode")
    status = "running" if rc is None else "exited"
    return {
        "job_id": job["job_id"],
        "pid": job["pid"],
        "started_at": job["started_at"],
        "status": status,
        "returncode": rc,
        "log": job.get("log"),
    }


def _eval_running_count() -> int:
    running = 0
    for job in _EVAL_JOBS.values():
        proc = job.get("proc")
        if proc is not None and proc.poll() is None:
            running += 1
    return running


@router.post("/api/dashboard/eval/run")
async def eval_run():
    if _eval_running_count() >= _EVAL_MAX_CONCURRENT:
        return JSONResponse(
            {"error": "too many concurrent eval runs",
             "max_concurrent": _EVAL_MAX_CONCURRENT},
            status_code=429)

    job_id = f"eval-{uuid.uuid4().hex[:12]}"
    runner = _REPO_ROOT / "evals" / "runner.py"
    argv = [sys.executable, str(runner), "--no-llm"]
    log_dir = _REPO_ROOT / "repo_memory" / "eval_jobs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{job_id}.log"
        log_fh = log_path.open("ab")
    except OSError as e:
        return JSONResponse({"error": f"cannot open eval log: {e}"},
                            status_code=500)
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(_REPO_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as e:
        log_fh.close()
        return JSONResponse({"error": f"failed to spawn eval runner: {e}"},
                            status_code=500)
    finally:
        log_fh.close()

    _EVAL_JOBS[job_id] = {
        "job_id": job_id,
        "pid": proc.pid,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "proc": proc,
        "log": str(log_path.relative_to(_REPO_ROOT)),
    }
    # Bound the tracker: drop the oldest exited jobs first.
    while len(_EVAL_JOBS) > _EVAL_MAX_TRACKED:
        exited = [j for j in _EVAL_JOBS.values()
                  if j.get("proc") is not None and j["proc"].poll() is not None]
        if not exited:
            break
        oldest = min(exited, key=lambda j: j["started_at"])
        _EVAL_JOBS.pop(oldest["job_id"], None)

    return JSONResponse({"job_id": job_id, "pid": proc.pid,
                         "status": "running"}, status_code=202)


@router.get("/api/dashboard/eval/jobs")
async def eval_jobs():
    jobs = [_eval_job_view(j) for j in _EVAL_JOBS.values()]
    jobs.sort(key=lambda j: j["started_at"], reverse=True)
    return JSONResponse({"jobs": jobs, "time": time.time()})


# ---------------------------------------------------------------------------
# Settings write-path (P0-10).
#
# ``POST /api/dashboard/settings`` persists whitelisted, non-secret keys to
# ``repo_memory/dashboard_overrides.toml`` — a last-precedence layer that
# ``pr_agent.config_loader.apply_dashboard_overrides`` merges into Dynaconf
# at startup and the endpoint re-applies live via
# ``config_utils.merge_override_into_settings``. Because each request cycle
# deep-copies ``global_settings`` into the starlette context, writes take
# effect for NEW requests immediately; in-flight requests and module-level
# constants captured at import time (e.g. ``github_app._WEBHOOK_DELIVERY_TTL``)
# keep their old values until restart.
# ---------------------------------------------------------------------------

# Whitelist lookup: lowercase key -> (dynaconf prefix, canonical key, section).
_SETTINGS_KEY_MAP = {
    key.lower(): (prefix, key)
    for _label, prefix, keys in _SETTINGS_GROUPS
    for key in keys
}

_SETTING_TYPE_NAMES = {
    bool: "boolean",
    int: "number",
    float: "number",
    str: "string",
    list: "list",
    tuple: "list",
    dict: "object",
}

# Human-readable display names for every whitelisted key. Display-only — the
# raw ``key`` remains the config path and is still shown as secondary text.
_SETTING_LABELS = {
    # model (CONFIG)
    "model": "Primary model",
    "fallback_models": "Fallback models",
    "model_weak": "Weak model",
    "ai_timeout": "LLM timeout (s)",
    "http_request_timeout": "HTTP request timeout (s)",
    "num_retries": "Retries per LLM call",
    "retry_same_model_on_timeout": "Retry same model on timeout",
    "retry_same_model_on_length": "Retry same model on length",
    "response_language": "Response language",
    "log_level": "Log level",
    "max_output_tokens": "Max output tokens",
    "custom_model_max_tokens": "Custom model max tokens",
    "publish_output": "Publish output",
    "publish_output_progress": "Publish output progress",
    # github (GITHUB)
    "deployment_type": "Deployment type",
    "app_id": "GitHub App ID",
    "installation_id": "GitHub App installation ID",
    # openai (OPENAI)
    "api_base": "API base URL",
    # review (PR_REVIEWER)
    "enable_large_pr_chunking": "Large PR chunking",
    "max_number_of_calls": "Max LLM calls per review",
    "semantic_chunking": "Semantic chunking",
    "chunk_prior_findings_summary": "Prior-findings summary per chunk",
    "business_logic_pass_enabled": "Business-logic review pass",
    "business_logic_pass_model": "Business-logic pass model",
    "business_logic_pass_timeout_seconds": "Business-logic pass timeout (s)",
    "business_logic_pass_repo_context_max_chars": "Business-logic pass repo context (chars)",
    "business_logic_pass_max_chunks": "Business-logic pass max chunks",
    "finding_verification_enabled": "Finding verification",
    "finding_verification_batch_size": "Verification batch size",
    "finding_verification_timeout_seconds": "Verification timeout (s)",
    "finding_verification_total_timeout_seconds": "Verification total timeout (s)",
    "learnings_enabled": "Repo learnings",
    "learnings_max_chars": "Learnings max chars",
    "inline_key_issues": "Inline key issues",
    "persistent_inline_comments": "Persistent inline comments",
    "num_max_findings": "Max findings per review",
    "enable_review_skip": "Skip review when no changes",
    "final_update_message": "Final update message",
    "enable_intro_text": "Intro text",
    "enable_help_text": "Help text",
    "enable_review_coverage_footer": "Review coverage footer",
    "require_risk_assessment": "Require risk assessment",
    "require_merge_recommendation": "Require merge recommendation",
    "require_failure_modes": "Require failure modes",
    "review_dimensions_enabled": "Review dimensions",
    # skills (SKILLS)
    "enabled": "Skills enabled",
    "paths": "Skill paths",
    "max_skills_tokens": "Max skills tokens",
}


def _setting_label(key: str) -> str:
    """Display label for a whitelisted key; falls back to a humanized key."""
    label = _SETTING_LABELS.get(key)
    if label:
        return label
    humanized = " ".join(w.capitalize() for w in key.split("_") if w)
    return humanized or key


# Short hints for keys whose expected shape is not obvious from the name.
_SETTING_HINTS = {
    "model": "Primary model identifier sent to the LLM gateway.",
    "fallback_models": "Ordered fallback model list on primary failure.",
    "ai_timeout": "Per-call LLM timeout in seconds.",
    "num_retries": "Retries per LLM call before failing over.",
    "response_language": "Language for review output (e.g. en, ja, vi).",
    "log_level": "Log verbosity: DEBUG/INFO/WARNING/ERROR/CRITICAL.",
    "publish_output": "Where review output is published.",
    "deployment_type": "GitHub deployment flavor (e.g. app, user).",
    "api_base": "OpenAI-compatible API base URL (key is never exposed).",
    "enable_large_pr_chunking": "Split oversized PR diffs into chunks.",
    "max_number_of_calls": "Max LLM calls allowed for one review.",
    "semantic_chunking": "Group diff hunks semantically before review.",
    "business_logic_pass_enabled": "Run the extra business-logic review pass.",
    "finding_verification_enabled": "Verify findings against repo evidence.",
    "learnings_enabled": "Persist per-repo learnings across reviews.",
    "num_max_findings": "Cap on published findings per review.",
    "enabled": "Master switch for the skills subsystem.",
}


def _setting_value_type(v) -> str:
    if v is None:
        return "unknown"
    for py_type, name in _SETTING_TYPE_NAMES.items():
        if isinstance(v, py_type):
            return name
    return "string"


_SCALAR_TYPES = (str, int, float, bool)


def _coerce_setting_value(key: str, raw, expected_type: str):
    """Coerce ``raw`` to the schema type of ``key``.

    Returns ``(value, None)`` on success or ``(None, reason)`` on failure.
    """
    if expected_type == "boolean":
        if isinstance(raw, bool):
            return raw, None
        if isinstance(raw, str):
            lowered = raw.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True, None
            if lowered in ("false", "0", "no", "off"):
                return False, None
        if isinstance(raw, (int, float)) and raw in (0, 1):
            return bool(raw), None
        return None, "expected a boolean"
    if expected_type == "number":
        if isinstance(raw, bool):
            return None, "expected a number"
        if isinstance(raw, (int, float)):
            return raw, None
        if isinstance(raw, str):
            text = raw.strip()
            try:
                return int(text), None
            except ValueError:
                pass
            try:
                return float(text), None
            except ValueError:
                pass
        return None, "expected a number"
    if expected_type == "string":
        if isinstance(raw, str):
            return raw, None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return str(raw), None
        return None, "expected a string"
    if expected_type == "list":
        if isinstance(raw, (list, tuple)):
            items = list(raw)
            if all(isinstance(v, _SCALAR_TYPES) for v in items):
                return items, None
            return None, "list items must be scalars"
        if isinstance(raw, str):
            return [p.strip() for p in raw.split(",") if p.strip()], None
        return None, "expected a list"
    # "unknown"/"object": accept JSON scalars and flat scalar lists as-is.
    if isinstance(raw, _SCALAR_TYPES):
        return raw, None
    if (isinstance(raw, list)
            and all(isinstance(v, _SCALAR_TYPES) for v in raw)):
        return raw, None
    return None, f"type '{expected_type}' is not writable"


@router.get("/api/dashboard/settings/schema")
async def settings_schema():
    """Expose the writable-key whitelist with types/hints for the editor."""
    values = {}
    try:
        from pr_agent.config_loader import get_settings
        s = get_settings(use_context=False)
        for _section, prefix, keys in _SETTINGS_GROUPS:
            for key in keys:
                try:
                    values[key] = s.get(f"{prefix}.{key.upper()}")
                except Exception:
                    values[key] = None
    except Exception:
        pass

    groups = []
    for section, _prefix, keys in _SETTINGS_GROUPS:
        fields = [{
            "key": key,
            "label": _setting_label(key),
            "type": _setting_value_type(values.get(key)),
            "hint": _SETTING_HINTS.get(key, ""),
            "writable": True,
        } for key in keys]
        groups.append({"section": section, "fields": fields})
    return JSONResponse({
        "groups": groups,
        "writable": True,
        "override_file": "repo_memory/dashboard_overrides.toml",
        "time": time.time(),
    })


@router.post("/api/dashboard/settings")
async def settings_write(request: Request):
    """Persist whitelisted settings to dashboard_overrides.toml and apply live.

    Accepts ``{"key": value, ...}`` or ``{"settings": {"key": value, ...}}``.
    Only keys in ``_SETTINGS_GROUPS`` are writable; secret-shaped names are
    rejected even if they somehow appear in the whitelist (defense in depth —
    ``config_utils.is_secret_field_name`` is the same check the loader merge
    applies). Writes are atomic with 0600 permissions.
    """
    from pr_agent import config_utils
    from pr_agent.config_loader import get_settings

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "request body must be valid JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "request body must be a JSON object"},
                            status_code=400)

    if "settings" in body:
        if not isinstance(body["settings"], dict):
            return JSONResponse({"error": "'settings' must be an object"},
                                status_code=400)
        payload = body["settings"]
    else:
        payload = body
    if not payload:
        return JSONResponse({"error": "no settings supplied"}, status_code=400)

    s = get_settings(use_context=False)
    unknown, rejected, coerced = [], [], {}
    for raw_key, raw_value in payload.items():
        if not isinstance(raw_key, str):
            unknown.append(str(raw_key))
            continue
        entry = _SETTINGS_KEY_MAP.get(raw_key.strip().lower())
        if entry is None:
            unknown.append(raw_key)
            continue
        prefix, canonical = entry
        field_name = canonical.lower()
        if config_utils.is_secret_field_name(field_name):
            rejected.append(raw_key)
            continue
        try:
            current = s.get(f"{prefix}.{canonical.upper()}")
        except Exception:
            current = None
        expected = _setting_value_type(current)
        value, reason = _coerce_setting_value(canonical, raw_value, expected)
        if reason is not None:
            return JSONResponse(
                {"error": f"invalid value for '{canonical}': {reason}"},
                status_code=400)
        section = prefix.lower()
        coerced.setdefault(section, {})[field_name] = value

    if unknown or rejected:
        return JSONResponse({
            "error": "rejected settings",
            "unknown_keys": unknown,
            "secret_keys": rejected,
        }, status_code=400)

    try:
        path = config_utils.overrides_path()
        existing = config_utils.load_override_file(path)
        for section, fields in coerced.items():
            existing.setdefault(section, {}).update(fields)
        written = config_utils.write_override_file(existing, path)
        # Live-apply to the running config: new request cycles deep-copy
        # global_settings, so this takes effect without a restart.
        config_utils.merge_override_into_settings(s, existing)
    except OSError as e:
        return JSONResponse({"error": f"failed to persist overrides: {e}"},
                            status_code=500)

    applied = {k: v for fields in coerced.values() for k, v in fields.items()}
    return JSONResponse({
        "applied": applied,
        "override_file": str(written),
        "hot_reload": ("applies to new requests immediately; in-flight "
                       "requests and import-time cached constants need restart"),
        "time": time.time(),
    })


# ---------------------------------------------------------------------------
# LLM gateway connection (``/api/dashboard/llm``).
#
# ``api_base`` stays on the whitelisted settings path
# (``POST /api/dashboard/settings`` -> ``dashboard_overrides.toml``); this pair
# of endpoints exists because ``OPENAI.KEY`` is secret-shaped and can never
# travel through the overrides file. The key is written to the last-precedence
# secrets file ``pr_agent/settings_prod/.secrets.toml`` under ``[openai]``
# (``custom_merge_loader`` loads it after ``settings/.secrets.toml``, so it
# wins among file sources; the dynaconf env loader still beats both).
# Responses only ever expose ``api_key_set`` + a last-4 hint — never the key.
# ---------------------------------------------------------------------------

_LLM_SECRETS_REL = Path("pr_agent") / "settings_prod" / ".secrets.toml"
_LLM_KEY_MAX = 500
_LLM_BASE_MAX = 500
_OPENAI_SECTION_RE = re.compile(r"^\s*\[\s*openai\s*\]\s*(#.*)?$", re.IGNORECASE)
_TOML_SECTION_RE = re.compile(r"^\s*\[")
_OPENAI_KEY_LINE_RE = re.compile(r"^\s*key\s*=", re.IGNORECASE)


def _llm_secrets_path() -> Path:
    return _REPO_ROOT / _LLM_SECRETS_REL


def _llm_key_env_override() -> str | None:
    """Return the env-provided OPENAI.KEY value, or None.

    ``envvar_prefix=False`` makes dynaconf's env loader map ``OPENAI__KEY``
    onto ``openai.key``; env vars outrank every file source.
    """
    for name, value in os.environ.items():
        if name.upper() == "OPENAI__KEY" and value:
            return value
    return None


def _read_secrets_openai_key(path: Path) -> str | None:
    """Return ``[openai].key`` from the secrets file, or None. Never raises."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return None
    section = data.get("openai")
    if not isinstance(section, dict):
        return None
    value = section.get("key")
    return value if isinstance(value, str) and value else None


def _secrets_text_with_key(text: str, api_key: str | None) -> str:
    """Return ``text`` with ``key`` set (str) or removed (None) under
    ``[openai]``, preserving every other section, key and comment line."""
    lines = text.splitlines()
    header_idx = next(
        (i for i, line in enumerate(lines) if _OPENAI_SECTION_RE.match(line)),
        None)
    if header_idx is None:
        out = list(lines)
        if out and out[-1].strip():
            out.append("")
        out.append("[openai]")
        if api_key is not None:
            out.append(f"key = {json.dumps(api_key, ensure_ascii=False)}")
        out.append("")
        return "\n".join(out) + "\n"
    end_idx = next(
        (i for i in range(header_idx + 1, len(lines))
         if _TOML_SECTION_RE.match(lines[i])),
        len(lines))
    key_idx = next(
        (i for i in range(header_idx + 1, end_idx)
         if _OPENAI_KEY_LINE_RE.match(lines[i])),
        None)
    if api_key is None:
        if key_idx is None:
            return text
        del lines[key_idx]
        return "\n".join(lines) + "\n"
    new_line = f"key = {json.dumps(api_key, ensure_ascii=False)}"
    if key_idx is not None:
        lines[key_idx] = new_line
    else:
        lines.insert(header_idx + 1, new_line)
    return "\n".join(lines) + "\n"


def _write_openai_key(path: Path, api_key: str | None) -> None:
    """Atomically write/remove ``[openai].key`` in the secrets TOML file.

    ``api_key=None`` removes the entry. The result is round-trip validated
    with ``tomllib`` before the atomic replace so a malformed edit can never
    reach disk.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError as e:
        raise ValueError(f"cannot read secrets file: {e}") from e
    body = _secrets_text_with_key(text, api_key)
    if not text.strip():
        body = "# Managed by AI-Review dashboard.\n\n" + body
    tomllib.loads(body)  # raises TOMLDecodeError before anything is written
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _apply_llm_key_live(api_key: str | None) -> None:
    """Mirror the secrets-file key into the running Dynaconf settings.

    Skipped when an ``OPENAI__KEY`` env var is set: env outranks files, and a
    ``set()`` here would shadow the env value until restart. Best-effort —
    a failure only means the change applies on next process start.
    """
    if _llm_key_env_override() is not None:
        return
    try:
        from pr_agent.config_loader import get_settings
        s = get_settings(use_context=False)
        current = s.get("openai")
        merged = dict(current) if isinstance(current, dict) else {}
        if api_key is None:
            merged.pop("key", None)
        else:
            merged["key"] = api_key
        s.set("openai", merged)
    except Exception:
        pass


def _mask_url_userinfo(url):
    """Mask ``user:pass@`` in a URL; return non-strings/parse failures as-is."""
    if not isinstance(url, str) or not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    netloc = parts.netloc or ""
    if "@" not in netloc:
        return url
    host_part = netloc.rsplit("@", 1)[-1]
    try:
        return urlunsplit((parts.scheme, "***@" + host_part,
                           parts.path, parts.query, parts.fragment))
    except ValueError:
        return url


def _validate_llm_api_base(raw):
    """Return ``(value, None)`` or ``(None, error)`` for an api_base input."""
    if not isinstance(raw, str):
        return None, "api_base must be a string"
    value = raw.strip()
    if len(value) > _LLM_BASE_MAX:
        return None, f"api_base must be at most {_LLM_BASE_MAX} characters"
    if not value:
        return "", None  # empty clears the dashboard override
    if any(ch.isspace() for ch in value):
        return None, "api_base must not contain whitespace"
    try:
        parts = urlsplit(value)
    except ValueError:
        return None, "api_base is not a valid URL"
    if parts.scheme.lower() not in ("http", "https"):
        return None, "api_base must be an http(s) URL"
    if not parts.netloc:
        return None, "api_base must include a host"
    if parts.username is not None or parts.password is not None \
            or "@" in parts.netloc:
        return None, "api_base must not contain credentials"
    return value, None


def _validate_llm_api_key(raw):
    """Return ``(value, None)`` or ``(None, error)`` for an api_key input."""
    if not isinstance(raw, str):
        return None, "api_key must be a string"
    value = raw.strip()
    if not value:
        return None, "api_key must be non-empty"
    if len(value) > _LLM_KEY_MAX:
        return None, f"api_key must be at most {_LLM_KEY_MAX} characters"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None, "api_key must not contain control characters"
    return value, None


def _llm_key_hint(key) -> str | None:
    """Last-4 hint for display; never exposes a short key in full."""
    if not isinstance(key, str) or not key:
        return None
    return "…" + key[-4:] if len(key) > 4 else "…"


def _llm_payload() -> dict:
    """Build the GET /llm payload. Never includes the raw key."""
    from pr_agent.config_loader import get_settings

    s = get_settings(use_context=False)
    try:
        api_base = s.get("OPENAI.API_BASE")
    except Exception:
        api_base = None
    try:
        eff_key = s.get("OPENAI.KEY")
    except Exception:
        eff_key = None
    if not isinstance(eff_key, str) or not eff_key:
        eff_key = None

    env_key = _llm_key_env_override()
    file_key = _read_secrets_openai_key(_llm_secrets_path())
    hint_source = env_key or file_key or eff_key

    if env_key is not None:
        source = "env"
    elif file_key is not None or eff_key is not None:
        # File-backed or provider-supplied (e.g. AWS secrets manager) key —
        # the secrets file is the dashboard's canonical store either way.
        source = "secrets"
    else:
        source = "unset"

    return {
        "api_base": _mask_url_userinfo(api_base),
        "api_key_set": bool(eff_key or env_key or file_key),
        "api_key_hint": _llm_key_hint(hint_source),
        "source": source,
        "time": time.time(),
    }


@router.get("/api/dashboard/llm")
async def llm_config_view():
    return JSONResponse(_llm_payload())


@router.post("/api/dashboard/llm")
async def llm_config_write(request: Request):
    """Update the LLM gateway connection.

    ``api_key`` (str) writes ``[openai].key`` to the secrets file;
    ``clear_api_key: true`` removes it; ``api_base`` (optional str) is routed
    through the existing ``dashboard_overrides.toml`` mechanism — the same
    file and live-merge path as ``POST /api/dashboard/settings``. The key is
    never echoed back; only ``api_key_set``/``api_key_hint`` are returned.
    """
    from pr_agent import config_utils
    from pr_agent.config_loader import get_settings

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "request body must be valid JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "request body must be a JSON object"},
                            status_code=400)

    has_base = "api_base" in body
    has_key = "api_key" in body
    clear_key = body.get("clear_api_key") is True
    if has_key and clear_key:
        return JSONResponse(
            {"error": "api_key and clear_api_key are mutually exclusive"},
            status_code=400)
    if not has_base and not has_key and not clear_key:
        return JSONResponse({"error": "nothing to update"}, status_code=400)

    api_base = None
    if has_base:
        api_base, reason = _validate_llm_api_base(body.get("api_base"))
        if reason is not None:
            return JSONResponse({"error": reason}, status_code=400)

    api_key = None
    if has_key:
        api_key, reason = _validate_llm_api_key(body.get("api_key"))
        if reason is not None:
            return JSONResponse({"error": reason}, status_code=400)

    s = get_settings(use_context=False)
    actions = []
    try:
        if has_key or clear_key:
            _write_openai_key(_llm_secrets_path(), api_key)
            _apply_llm_key_live(None if clear_key else api_key)
            actions.append("key=cleared" if clear_key else "key=rotated")
        if has_base:
            path = config_utils.overrides_path()
            overrides = config_utils.load_override_file(path)
            openai_sec = overrides.setdefault("openai", {})
            if api_base:
                openai_sec["api_base"] = api_base
            else:
                openai_sec.pop("api_base", None)
            config_utils.write_override_file(overrides, path)
            config_utils.merge_override_into_settings(s, overrides)
            actions.append(f"api_base={api_base or '<cleared>'}")
    except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
        return JSONResponse({"error": f"failed to persist LLM config: {e}"},
                            status_code=500)

    try:
        from pr_agent.log import get_logger
        get_logger().info("llm config updated: " + ", ".join(actions))
    except Exception:
        pass

    payload = _llm_payload()
    payload["ok"] = True
    return JSONResponse(payload)


# ---------- codebase scan + wiki (structural, GitNexus-ready) ----------

_SCAN_EXCLUDE_DIRS = {
    ".git", "node_modules", "venv", ".venv", "env", ".env", "__pycache__",
    "dist", "build", ".next", ".nuxt", "target", "out", ".idea", ".vscode",
    ".harness-core", ".agents", "tmp", "coverage", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "vendor",
}
_SCAN_TEXT_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb",
    ".php", ".cs", ".cpp", ".c", ".h", ".hpp", ".swift", ".kt", ".scala",
    ".sh", ".bash", ".ps1", ".sql", ".html", ".css", ".scss", ".vue",
    ".svelte", ".lua", ".pl", ".r", ".m", ".mm", ".ex", ".exs", ".erl",
    ".hs", ".ml", ".fs", ".dart", ".proto", ".toml", ".yaml", ".yml",
    ".ini", ".cfg", ".conf", ".env.example", ".md",
}
_SCAN_MAX_FILE = 512 * 1024
_SCAN_MAX_FILES = 20000

_SCAN_RULES = [
    # (rule_id, severity, compiled regex, languages-or-None)
    ("eval-call", "high",
     re.compile(r"\b(?:eval|exec)\s*\("), {".py", ".js", ".jsx", ".ts", ".tsx"}),
    ("sql-string-interp", "high",
     re.compile(r'(?:execute|executemany|raw|query)\s*\(\s*f["\']'
                r'|format\s*\(\s*["\'][^"\']*(?:SELECT|INSERT|UPDATE|DELETE)',
                re.IGNORECASE), None),
    ("shell-true", "medium",
     re.compile(r"\bshell\s*=\s*True\b"), {".py"}),
    ("pickle-load", "high",
     re.compile(r"\bpickle\.(?:loads?|Unpickler)\s*\("), None),
    ("md5-sha1", "medium",
     re.compile(r"hashlib\.(?:md5|sha1)\s*\("), {".py"}),
    ("hardcoded-secret", "high",
     re.compile(r'(?:api[_-]?key|secret|passwd|password|token)\s*[:=]\s*'
                r'["\'][A-Za-z0-9_\-+/=]{20,}["\']', re.IGNORECASE), None),
    ("innerhtml-xss", "medium",
     re.compile(r"\.innerHTML\s*=[^=]"), {".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".html"}),
    ("dangerously-set", "high",
     re.compile(r"dangerouslySetInnerHTML"), {".js", ".jsx", ".ts", ".tsx"}),
    ("console-log", "low",
     re.compile(r"\bconsole\.(?:log|debug|info)\s*\("),
     {".js", ".jsx", ".ts", ".tsx"}),
    ("bare-except", "medium",
     re.compile(r"^\s*except\s*:\s*(?:#.*)?$", re.MULTILINE), {".py"}),
    ("broad-except-pass", "low",
     re.compile(r"except\s+(?:Exception|BaseException)[^\n]*:\s*\n\s*pass\b"),
     {".py"}),
    ("todo-fixme", "low",
     re.compile(r"\b(?:TODO|FIXME|HACK|XXX)\b"),
     {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb"}),
    ("debug-print", "low",
     re.compile(r"^\s*print\s*\("), {".py"}),
    ("hardcoded-ip", "low",
     re.compile(r"""["'](?:\d{1,3}\.){3}\d{1,3}(?::\d+)?["']"""), None),
    ("http-url", "low",
     re.compile(r"""["']http://(?!localhost|127\.0\.0\.1)[^"']+["']"""), None),
]

_SCAN_CACHE = {"ts": 0.0, "payload": None}
_SCAN_CACHE_TTL = 300.0


def _scan_root() -> Path:
    env = os.environ.get("AI_REVIEW_SCAN_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return _REPO_ROOT


def _iter_scan_files(root: Path):
    stack = [root]
    seen = 0
    while stack and seen < _SCAN_MAX_FILES:
        d = stack.pop()
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for p in entries:
            try:
                if p.is_dir():
                    if p.name not in _SCAN_EXCLUDE_DIRS and not p.name.startswith(".git"):
                        stack.append(p)
                elif p.is_file():
                    seen += 1
                    yield p
            except OSError:
                continue


def _run_codebase_scan() -> dict:
    root = _scan_root()
    findings = []
    files_scanned = 0
    t0 = time.time()
    for p in _iter_scan_files(root):
        ext = p.suffix.lower()
        if ext not in _SCAN_TEXT_EXT and p.name.lower() not in ("dockerfile", "makefile"):
            continue
        try:
            if p.stat().st_size > _SCAN_MAX_FILE:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files_scanned += 1
        rel = str(p.relative_to(root)).replace("\\", "/")
        lines = text.splitlines()
        for rule_id, sev, rx, langs in _SCAN_RULES:
            if langs and ext not in langs:
                continue
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    findings.append({
                        "rule": rule_id, "severity": sev,
                        "file": rel, "line": i,
                        "snippet": line.strip()[:200],
                    })
    by_sev = Counter(f["severity"] for f in findings)
    by_rule = Counter(f["rule"] for f in findings)
    return {
        "root": str(root), "root_name": root.name,
        "files_scanned": files_scanned,
        "findings_total": len(findings),
        "by_severity": dict(by_sev),
        "by_rule": dict(by_rule.most_common()),
        "findings": findings[:5000],
        "duration_ms": int((time.time() - t0) * 1000),
        "generated_at": datetime.now(UTC).isoformat(),
    }


@router.get("/api/dashboard/scan")
async def codebase_scan(request: Request):
    fresh = request.query_params.get("fresh") == "1"
    now = time.time()
    if not fresh and _SCAN_CACHE["payload"] and now - _SCAN_CACHE["ts"] < _SCAN_CACHE_TTL:
        return JSONResponse(_SCAN_CACHE["payload"])
    payload = await asyncio.to_thread(_run_codebase_scan)
    _SCAN_CACHE["ts"] = now
    _SCAN_CACHE["payload"] = payload
    return JSONResponse(payload)


_WIKI_PAYLOAD_TTL_S = 60.0
_wiki_payload_cache: dict = {"ts": 0.0, "payload": None}


def _wiki_payload() -> dict:
    """Repo tree digest for wiki stats/context — TTL-cached; the walk is O(repo)."""
    now = time.time()
    if _wiki_payload_cache["payload"] and now - _wiki_payload_cache["ts"] < _WIKI_PAYLOAD_TTL_S:
        return _wiki_payload_cache["payload"]
    payload = _wiki_payload_uncached()
    _wiki_payload_cache["ts"] = now
    _wiki_payload_cache["payload"] = payload
    return payload


def _wiki_payload_uncached() -> dict:
    root = _scan_root()
    dirs = {}
    file_count = 0
    langs = Counter()
    readme = None
    for p in _iter_scan_files(root):
        try:
            rel = p.relative_to(root)
        except ValueError:
            continue
        file_count += 1
        if p.suffix:
            langs[p.suffix.lower()] += 1
        top = rel.parts[0] if len(rel.parts) > 1 else "(root)"
        dirs[top] = dirs.get(top, 0) + 1
        if readme is None and p.name.lower().startswith("readme") and p.suffix.lower() in (".md", ".markdown", ""):
            try:
                readme = p.read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                pass
    gitnexus_indexed = (root / ".gitnexus").exists()
    codegraph_indexed = (root / ".codegraph").exists()
    return {
        "root": str(root), "root_name": root.name,
        "file_count": file_count,
        "dir_count": len([d for d in dirs if d != "(root)"]),
        "top_dirs": sorted(dirs.items(), key=lambda kv: -kv[1])[:30],
        "top_langs": langs.most_common(12),
        "readme": readme,
        "gitnexus_indexed": gitnexus_indexed,
        "codegraph_indexed": codegraph_indexed,
        "generated_at": datetime.now(UTC).isoformat(),
    }


# ---------- wiki: persisted docs + on-demand generation ----------

_WIKI_MAX_TREE = 400
_WIKI_MANIFESTS = (
    "package.json", "pyproject.toml", "requirements.txt", "setup.py",
    "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "composer.json",
    "Gemfile", "Dockerfile", "docker-compose.yml",
)
_WIKI_LLM_TIMEOUT = 300.0


def _wiki_store_dir() -> Path:
    return _memory_root() / "wiki"


def _wiki_doc_path(repo_name: str) -> Path | None:
    try:
        from pr_agent.algo.repo_memory import safe_repo_stem
        stem = safe_repo_stem(repo_name)
    except Exception:
        stem = None
    if not stem:
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(repo_name)).strip(".") or None
    if not stem:
        return None
    return _wiki_store_dir() / f"{stem}.json"


def _wiki_load(repo_name: str) -> dict | None:
    path = _wiki_doc_path(repo_name)
    if not path or not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) and doc.get("pages") else None
    except Exception:
        return None


def _wiki_save(repo_name: str, doc: dict) -> bool:
    path = _wiki_doc_path(repo_name)
    if not path:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _wiki_index() -> dict[str, dict]:
    """repo name -> {updated_at, pages, generator} for every saved wiki."""
    out: dict[str, dict] = {}
    d = _wiki_store_dir()
    if not d.is_dir():
        return out
    for p in d.glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            name = str(doc.get("repo") or "")
            if name:
                out[name] = {
                    "updated_at": doc.get("updated_at") or doc.get("generated_at") or "",
                    "pages": len(doc.get("pages") or []),
                    "generator": doc.get("generator") or "",
                }
        except Exception:
            continue
    return out


def _wiki_repo_list() -> list[dict]:
    """Distinct repos seen in review runs, most recently active first."""
    agg: dict[str, dict] = {}
    for r in _read_review_runs():
        name = str(r.get("repo") or "").strip()
        if not name:
            continue
        a = agg.setdefault(name, {"name": name, "reviews": 0, "last_seen": ""})
        a["reviews"] += 1
        ts = str(r.get("ts") or r.get("run_at") or "")
        if ts > a["last_seen"]:
            a["last_seen"] = ts
    repos = sorted(agg.values(), key=lambda a: a["last_seen"], reverse=True)
    root = _scan_root()
    repos.insert(0, {
        "name": root.name, "local": True, "reviews": 0, "last_seen": "",
        "path": str(root),
    })
    idx = _wiki_index()
    for r in repos:
        meta = idx.get(r["name"])
        if meta:
            r.update({"has_wiki": True, "wiki_updated_at": meta["updated_at"],
                      "wiki_pages": meta["pages"], "wiki_generator": meta["generator"]})
        else:
            r["has_wiki"] = False
    return repos[:200]


def _wiki_context(root: Path) -> dict:
    """Cheap repo digest fed to the wiki generator: tree + README + manifests."""
    tree, readme, manifests = [], None, {}
    for p in _iter_scan_files(root):
        try:
            rel = str(p.relative_to(root)).replace("\\", "/")
        except ValueError:
            continue
        name = p.name.lower()
        if len(tree) < _WIKI_MAX_TREE and (p.suffix.lower() in _SCAN_TEXT_EXT
                                           or name in _WIKI_MANIFESTS
                                           or name.startswith("readme")):
            tree.append(rel)
        if readme is None and name.startswith("readme") and p.suffix.lower() in (".md", ".markdown", ""):
            try:
                readme = p.read_text(encoding="utf-8", errors="replace")[:8000]
            except OSError:
                pass
        if name in _WIKI_MANIFESTS and name not in manifests and len(manifests) < 8:
            try:
                if p.stat().st_size <= 20000:
                    manifests[name] = p.read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                pass
    stats = _wiki_payload()
    return {"tree": tree, "readme": readme, "manifests": manifests, "stats": stats}


def _slugify_heading(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return s or "page"


def _parse_wiki_markdown(text: str, repo_name: str) -> list[dict]:
    """Split an LLM markdown wiki into pages on '## ' headings."""
    text = (text or "").strip()
    if not text:
        return []
    pages: list[dict] = []
    # Everything before the first '## ' is the intro/overview page.
    parts = re.split(r"(?m)^##\s+", text)
    intro = parts[0].strip()
    if intro:
        # Drop a leading '# Title' line — it duplicates the repo name.
        intro = re.sub(r"\A#\s+[^\n]*\n?", "", intro).strip()
        if len(intro) > 40:
            pages.append({"id": "overview", "title": "Overview", "content": intro[:16000]})
    for part in parts[1:]:
        nl = part.find("\n")
        title = (part[:nl] if nl >= 0 else part).strip()[:120] or "Section"
        body = part[nl + 1:].strip() if nl >= 0 else ""
        if not body:
            continue
        pages.append({"id": _slugify_heading(title), "title": title,
                      "content": body[:16000]})
        if len(pages) >= 24:
            break
    # De-dupe ids.
    seen: dict[str, int] = {}
    for pg in pages:
        n = seen.get(pg["id"], 0)
        seen[pg["id"]] = n + 1
        if n:
            pg["id"] = f"{pg['id']}-{n + 1}"
    return pages


def _wiki_structural_pages(ctx: dict) -> list[dict]:
    """Deterministic fallback wiki when no LLM is reachable."""
    st = ctx["stats"]
    pages = []
    readme = (ctx.get("readme") or "").strip()
    overview = []
    if readme:
        overview.append(readme[:6000])
    overview.append(
        f"Repository `{st['root_name']}` contains {st['file_count']} files across "
        f"{st['dir_count']} directories. Primary languages: "
        + ", ".join(l for l, _ in st["top_langs"][:6] or [("—", 0)]) + ".")
    pages.append({"id": "overview", "title": "Overview",
                  "content": "\n\n".join(overview)})
    dirs = st["top_dirs"]
    if dirs:
        rows = "\n".join(f"| `{n}` | {c} |" for n, c in dirs[:25])
        pages.append({"id": "structure", "title": "Repository structure",
                      "content": "| Directory | Files |\n|---|---|\n" + rows})
    langs = st["top_langs"]
    if langs:
        rows = "\n".join(f"| {l} | {c} |" for l, c in langs[:15])
        pages.append({"id": "languages", "title": "Languages & components",
                      "content": "| Extension | Files |\n|---|---|\n" + rows})
    return pages


async def _wiki_llm_pages(ctx: dict, repo_name: str) -> list[dict]:
    from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
    from pr_agent.algo.utils import get_model

    st = ctx["stats"]
    manifests = "\n\n".join(f"### {k}\n```\n{v[:3000]}\n```"
                             for k, v in list(ctx["manifests"].items())[:6])
    user = (
        f"Repository: {repo_name}\n"
        f"Root name: {st['root_name']}\n"
        f"Files: {st['file_count']} · Directories: {st['dir_count']}\n"
        f"Top languages: {', '.join(l for l, _ in st['top_langs'][:10])}\n"
        f"Top directories: {', '.join(n for n, _ in st['top_dirs'][:20])}\n\n"
        f"README:\n{(ctx.get('readme') or '(none)')[:6000]}\n\n"
        f"Manifests:\n{manifests or '(none)'}\n\n"
        f"File tree (first {len(ctx['tree'])} entries):\n"
        + "\n".join(ctx["tree"][:_WIKI_MAX_TREE])
    )
    system = (
        "You are a documentation engine writing a codebase wiki. Output GitHub-"
        "flavoured markdown only — no preamble, no commentary. Structure the wiki "
        "as pages: start every page with a '## <Page Title>' heading (H2). Cover "
        "the sections that fit THIS repository — typically: Overview & purpose, "
        "Architecture & directory layout, Core features/modules, Data & state, "
        "APIs / backend systems, Frontend / UI, Security, Testing, Deployment & "
        "infrastructure, Extensibility. Adapt titles and coverage to what the "
        "tree actually contains; skip sections with no evidence. Each page: "
        "concise prose (2-4 short paragraphs), markdown tables for structured "
        "facts (stacks, env vars, commands), fenced code blocks for examples. "
        "Cite sources inline as 'Sources: path:line-range' when referencing "
        "specific files. Never invent files, APIs, or features not evidenced by "
        "the tree, README, or manifests. Aim for ~8-14 pages."
    )
    handler = LiteLLMAIHandler()
    response, _fr = await asyncio.wait_for(
        handler.chat_completion(
            model=get_model("model"), system=system, user=user,
            temperature=0.2),
        timeout=_WIKI_LLM_TIMEOUT)
    pages = _parse_wiki_markdown(response or "", repo_name)
    if len(pages) < 2:
        return []
    return pages


async def _wiki_generate_doc(repo_name: str) -> dict:
    """Build (LLM) or fall back to (structural) wiki pages for the local repo."""
    root = _scan_root()
    ctx = await asyncio.to_thread(_wiki_context, root)
    stats = ctx["stats"]
    now = datetime.now(UTC).isoformat()
    generator, model = "structural", ""
    try:
        pages = await _wiki_llm_pages(ctx, repo_name)
        if pages:
            generator = "llm"
            try:
                from pr_agent.algo.utils import get_model
                model = get_model("model")
            except Exception:
                pass
    except Exception:
        pages = []
    if not pages:
        pages = _wiki_structural_pages(ctx)
    doc = {
        "version": 1,
        "repo": repo_name,
        "root": str(root),
        "root_name": stats["root_name"],
        "generator": generator,
        "model": model,
        "generated_at": now,
        "updated_at": now,
        "stats": {
            "file_count": stats["file_count"],
            "dir_count": stats["dir_count"],
            "top_langs": stats["top_langs"],
            "top_dirs": stats["top_dirs"],
            "readme": ctx.get("readme"),
        },
        "gitnexus_indexed": stats["gitnexus_indexed"],
        "codegraph_indexed": stats["codegraph_indexed"],
        "pages": pages,
    }
    _wiki_save(repo_name, doc)
    return doc


def _wiki_local_names() -> set[str]:
    root = _scan_root()
    return {root.name, "local", str(root)}


@router.get("/api/dashboard/wiki")
async def wiki_view(request: Request):
    repo = request.query_params.get("repo")
    if repo:
        if repo in _wiki_local_names():
            name = _scan_root().name
            doc = await asyncio.to_thread(_wiki_load, name)
            if doc:
                # Refresh index badges so a fresh GitNexus/CodeGraph index shows up.
                try:
                    fresh = await asyncio.to_thread(_wiki_payload)
                    doc["gitnexus_indexed"] = fresh["gitnexus_indexed"]
                    doc["codegraph_indexed"] = fresh["codegraph_indexed"]
                except Exception:
                    pass
                return JSONResponse({**doc, "available": True, "generated": True})
            stats = await asyncio.to_thread(_wiki_payload)
            return JSONResponse({
                "repo": name, "available": True, "generated": False,
                "stats": stats,
            })
        doc = await asyncio.to_thread(_wiki_load, repo)
        if doc:
            return JSONResponse({**doc, "available": True, "generated": True})
        # Remote repos need a GitNexus index — not set up yet.
        return JSONResponse({
            "repo": repo, "available": False,
            "reason": "gitnexus_required",
        })
    return JSONResponse({
        "repos": await asyncio.to_thread(_wiki_repo_list),
        "generated_at": datetime.now(UTC).isoformat(),
    })


@router.post("/api/dashboard/wiki/generate")
async def wiki_generate(request: Request):
    """Generate (or regenerate = sync) the wiki for the local repo and persist
    it under ``repo_memory/wiki/``. Remote repos require a GitNexus index."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    repo = str((body or {}).get("repo") or "")
    if repo and repo not in _wiki_local_names():
        return JSONResponse({"ok": False, "repo": repo,
                             "error": "gitnexus_required"})
    name = _scan_root().name
    doc = await _wiki_generate_doc(name)
    return JSONResponse({**doc, "ok": True, "generated": True})
