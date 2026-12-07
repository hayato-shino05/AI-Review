"""Per-PR auto-review pause state (CodeRabbit ``/pause`` parity).

A single JSON file ``repo_memory/paused_prs.json`` maps
``"{owner}/{repo}#{pr_number}"`` to ``{"paused_at": <epoch>, "paused_by": <login>}``.
``/pause`` and ``/ignore`` add the entry, ``/resume`` removes it, and the
auto-command dispatcher skips paused PRs. Manual ``/review`` comments never
consult this store.

Every public function is fail-open: a missing, corrupt, or unwritable file
degrades to "not paused" for reads and a logged warning + ``False`` for
writes — pause state must never break webhook dispatch.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from pr_agent.algo.repo_memory import repo_memory_root
from pr_agent.log import get_logger

STATE_FILENAME = "paused_prs.json"

_lock = threading.Lock()


def paused_prs_path(root: Path | None = None) -> Path:
    return (root or repo_memory_root()) / STATE_FILENAME


def _pause_key(repo: str, pr) -> str | None:
    """Normalize ``repo`` + ``pr`` into the ``owner/repo#N`` store key."""
    repo_text = str(repo or "").strip().strip("/")
    try:
        pr_num = int(pr)
    except (TypeError, ValueError):
        return None
    if not repo_text or "/" not in repo_text or pr_num <= 0:
        return None
    return f"{repo_text}#{pr_num}"


def _load_state(root: Path | None = None) -> dict[str, Any]:
    """Read the pause map; any error yields ``{}`` (fail-open)."""
    try:
        path = paused_prs_path(root)
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception as e:
        get_logger().warning(
            f"Paused-PR state read failed: {type(e).__name__}: {e}")
        return {}


def _save_state(state: dict[str, Any], root: Path | None = None) -> bool:
    """Atomically persist the pause map (temp file + rename)."""
    try:
        path = paused_prs_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        # pid + thread id + time_ns keeps concurrent writers' temp files
        # distinct (same convention as circuit_state._save_state).
        fd, tmp_name = tempfile.mkstemp(
            prefix=f"{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, sort_keys=True)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
    except Exception as e:
        get_logger().warning(
            f"Paused-PR state write failed: {type(e).__name__}: {e}")
        return False


def is_paused(repo: str, pr) -> bool:
    """True when auto reviews are paused for ``repo#pr``; False on any error."""
    key = _pause_key(repo, pr)
    if not key:
        return False
    try:
        return key in _load_state()
    except Exception as e:
        get_logger().warning(
            f"Paused-PR check failed for {key}: {type(e).__name__}: {e}")
        return False


def pause(repo: str, pr, by: str = "", root: Path | None = None) -> bool:
    """Mark ``repo#pr`` paused. Returns True when the entry was persisted."""
    key = _pause_key(repo, pr)
    if not key:
        return False
    try:
        with _lock:
            state = _load_state(root)
            state[key] = {
                "paused_at": time.time(),
                "paused_by": str(by or ""),
            }
            return _save_state(state, root)
    except Exception as e:
        get_logger().warning(
            f"Failed to pause auto reviews for {key}: {type(e).__name__}: {e}")
        return False


def resume(repo: str, pr, root: Path | None = None) -> bool:
    """Clear the pause entry for ``repo#pr``. True when nothing blocked it."""
    key = _pause_key(repo, pr)
    if not key:
        return False
    try:
        with _lock:
            state = _load_state(root)
            if key not in state:
                return True  # already resumed — idempotent success
            state.pop(key, None)
            return _save_state(state, root)
    except Exception as e:
        get_logger().warning(
            f"Failed to resume auto reviews for {key}: {type(e).__name__}: {e}")
        return False


def list_paused(root: Path | None = None) -> dict[str, dict]:
    """Return the full pause map (``{}`` on any error)."""
    try:
        return _load_state(root)
    except Exception as e:
        get_logger().warning(
            f"Paused-PR list failed: {type(e).__name__}: {e}")
        return {}
