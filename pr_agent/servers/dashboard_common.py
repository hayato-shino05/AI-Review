"""Shared dashboard state: paths, caches, and read helpers (single owner).

The root ``dashboard`` module binds these names into its own namespace and the
sibling ``dashboard_*`` modules read them through ``dashboard.<name>`` at call
time, so ``monkeypatch.setattr(dashboard, ...)`` stays effective everywhere.
Helpers here therefore resolve cache state via ``dashboard`` (never their local
globals), which keeps a single dict object per process.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from pr_agent.servers import dashboard as _dash

_REPO_ROOT = Path(__file__).resolve().parents[2]
_LOG_CANDIDATES = [
    "/opt/devbox/opt/AI-Review/pr-agent.log",
    "/opt/AI-Review/pr-agent.log",
]
_ACTIVITY_TAIL_BYTES = 512 * 1024
_ACTIVITY_LIMIT = 150
_STARTED_AT = time.time()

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
_DASH_TTL = 5.0
_ANALYTICS_TTL_S = 30.0
_TTL_CACHE_MAX = 512
_TTL_CACHE: dict = {}
_FILE_CACHE: dict = {}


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


def _ttl_get(key):
    cache = _dash._TTL_CACHE
    ent = cache.get(key)
    if ent is None:
        return None
    expires, payload = ent
    if expires <= time.time():
        cache.pop(key, None)
        return None
    return payload


def _ttl_set(key, payload, ttl_s: float | None = None):
    cache = _dash._TTL_CACHE
    if len(cache) >= _dash._TTL_CACHE_MAX:
        now = time.time()
        for k in [k for k, v in cache.items() if v[0] <= now]:
            cache.pop(k, None)
        if len(cache) >= _dash._TTL_CACHE_MAX:
            oldest = min(cache, key=lambda k: cache[k][0])
            cache.pop(oldest, None)
    cache[key] = (time.time() + (ttl_s if ttl_s is not None else _dash._DASH_TTL),
                  payload)


def _file_cached(path: Path, extra, fn):
    """Memoize ``fn()`` on ``path``'s (size, mtime_ns); reparse when it changes."""
    cache = _dash._FILE_CACHE
    try:
        st = path.stat()
        sig = (st.st_size, st.st_mtime_ns)
    except OSError:
        sig = None
    path_key = str(path)
    for k in [k for k in cache
              if k[0] == path_key and k[2] == extra and k[1] != sig]:
        cache.pop(k, None)
    key = (path_key, sig, extra)
    if key not in cache:
        cache[key] = fn()
    return cache[key]
