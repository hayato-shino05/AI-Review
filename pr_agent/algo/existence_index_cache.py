"""Repo-index disk cache (TTL) and shared clone cache (P3.8).

Cache root and settings resolve through the orchestrator module at call time
so ``monkeypatch.setattr(existence_check, ...)`` keeps applying.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
from pathlib import Path

from .existence_rules import (
    DEFAULT_INDEX_CACHE_TTL_SECONDS,
    SETTING_INDEX_CACHE_TTL,
    _INDEX_CACHE_DIRNAME,
    _setting_int,
)

def _index_cache_ttl() -> int:
    """``existence_check_index_cache_ttl_seconds`` â€” 0 disables caching."""
    from pr_agent.algo import existence_check as _ec
    try:
        return _setting_int(_ec.get_settings().pr_reviewer, SETTING_INDEX_CACHE_TTL,
                           DEFAULT_INDEX_CACHE_TTL_SECONDS)
    except Exception:
        return DEFAULT_INDEX_CACHE_TTL_SECONDS

def _index_cache_root() -> Path:
    return Path(tempfile.gettempdir()) / _INDEX_CACHE_DIRNAME

def _strip_url_credentials(url: str) -> str:
    try:
        from pr_agent.git_providers.git_provider import _URL_USERINFO_RE
        return _URL_USERINFO_RE.sub(lambda m: m.group("scheme"), url)
    except Exception:
        return url

def _prune_cache_root(ttl_seconds: int) -> None:
    """Best-effort removal of cache entries older than the TTL."""
    try:
        from pr_agent.algo import existence_check as _ec
        root = _ec._index_cache_root()
        if not root.is_dir():
            return
        cutoff = time.time() - max(int(ttl_seconds), 3600)
        for child in root.iterdir():
            try:
                if not child.is_dir():
                    continue
                meta = child / "index.json"
                if not meta.exists():
                    meta = child / "clone.json"
                if not meta.exists() or meta.stat().st_mtime >= cutoff:
                    continue
                shutil.rmtree(child, ignore_errors=True)
            except OSError:
                continue
    except Exception:
        pass


def _clone_cache_dir(clone_url: str, branch: str | None) -> Path:
    """Persistent clone dir keyed by credential-free URL + branch."""
    from pr_agent.algo import existence_check as _ec
    clean = _strip_url_credentials(clone_url)
    key = hashlib.sha1(f"{clean}\n{branch or ''}".encode("utf-8", "replace")).hexdigest()
    return _ec._index_cache_root() / f"clone-{key}"


def _clone_cache_fresh(cache_dir: Path, ttl_seconds: int) -> bool:
    try:
        meta = json.loads((cache_dir / "clone.json").read_text(encoding="utf-8"))
        if time.time() - float(meta.get("ts") or 0) > ttl_seconds:
            return False
        return (cache_dir / ".git").exists()
    except Exception:
        return False
