"""Optional file-backed persistence for the per-model circuit breaker.

Each `pr-agent` CLI invocation is a new process, so the in-memory breakers in
``rust_accel`` (and the native .so's own state) forget every open circuit
between runs: a rate-limited or timing-out model gets retried on the very next
review. This module mirrors each ``circuit_report`` outcome into a small JSON
state file that ``rust_accel.circuit_check`` consults *before* the
native/in-memory path, so an open circuit survives process restarts.

State file: ``$SHINO_CIRCUIT_STATE_FILE``, else
``<repo_memory>/.circuit_state.json`` (tempdir fallback if repo_memory is
unresolvable). Kill switch: ``SHINO_CIRCUIT_PERSIST=0`` (or "false"/"no"/"off")
disables both reads and writes; the default is enabled.

Concurrency: multiple pr-agent processes may run against the same file.
Writes are atomic (temp file + ``os.replace``), so readers never see a torn
file; the load-modify-save cycle is last-writer-wins, which is acceptable —
a lost update only means one process re-learns a circuit the other just
recorded, never a stuck-open breaker (entries expire by cooldown anyway).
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

PERSIST_ENV = "SHINO_CIRCUIT_PERSIST"
STATE_FILE_ENV = "SHINO_CIRCUIT_STATE_FILE"

COOLDOWNS = {"rate_limit": 180, "auth": 600, "timeout": 90,
             "empty": 60, "server": 120}
DEFAULT_COOLDOWN = 30
STATE_VERSION = 1


def persist_enabled() -> bool:
    return os.environ.get(PERSIST_ENV, "").strip().lower() not in (
        "0", "false", "no", "off",
    )


def state_path() -> Path:
    override = os.environ.get(STATE_FILE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    try:
        return repo_memory_root() / ".circuit_state.json"
    except Exception:
        return Path(tempfile.gettempdir()) / "shino_circuit_state.json"


def _empty_state() -> dict[str, Any]:
    return {"version": STATE_VERSION, "models": {}}


def load_state() -> dict[str, Any]:
    """Read persisted breaker state; missing/corrupt files degrade to empty."""
    try:
        path = state_path()
        if not path.is_file():
            return _empty_state()
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
            return _empty_state()
        data.setdefault("version", STATE_VERSION)
        return data
    except Exception:
        return _empty_state()


def _save_state(state: dict[str, Any]) -> None:
    """Atomically persist breaker state (temp file + rename)."""
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # pid alone is not unique: record() can run on the event loop and in a
    # worker thread of the same process, and two writers sharing one tmp name
    # would interleave bytes into a torn JSON file. pid + thread id +
    # time_ns keeps every writer's temp file distinct.
    tmp = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.{time.time_ns()}.tmp"
    )
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _entry_open(entry: Any, now: float) -> bool:
    try:
        opened_at = float(entry.get("opened_at", 0))
        cooldown = float(entry.get("cooldown", 0))
    except (TypeError, ValueError, AttributeError):
        return False
    return (now - opened_at) < cooldown


def is_open(model) -> bool:
    """True while a persisted circuit for ``model`` is still inside its cooldown."""
    entry = load_state().get("models", {}).get(str(model))
    return isinstance(entry, dict) and _entry_open(entry, time.time())


def record(model, kind) -> None:
    """Mirror a circuit_report outcome into the state file (best-effort)."""
    try:
        state = load_state()
        models = state.setdefault("models", {})
        key = str(model)
        if kind is None or str(kind) == "ok":
            models.pop(key, None)
        else:
            kind_str = str(kind)
            cooldown = COOLDOWNS.get(kind_str, DEFAULT_COOLDOWN)
            existing = models.get(key)
            # Same convention as the in-memory fallback: re-reporting the same
            # failure kind keeps the original open time so the cooldown does
            # not slide forward on every retry.
            opened_at = (
                float(existing.get("opened_at", 0))
                if isinstance(existing, dict) and existing.get("cooldown") == cooldown
                else time.time()
            )
            models[key] = {
                "kind": kind_str,
                "opened_at": opened_at,
                "cooldown": cooldown,
            }
        _save_state(state)
    except Exception:
        pass  # persistence is best-effort; the in-run breaker still applies
