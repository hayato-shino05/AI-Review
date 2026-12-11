"""P1-3 conservative auto-approve persistent state (repo_memory file I/O).
One approval per repo per hour, shared by every review on this host."""

import datetime
import json


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


# --- P1-3 conservative auto-approve -----------------------------------------
# One approval per repo per hour, persisted in repo_memory/auto_approve_state.json
# (gitignored) so the limit survives restarts and is shared by every review on
# this host. The file maps "owner/repo" -> {"last_approved_at", "pr_url"}.
_AUTO_APPROVE_STATE_FILE = "auto_approve_state.json"
_AUTO_APPROVE_MIN_INTERVAL_SECONDS = 3600.0
_AUTO_APPROVE_SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_AUTO_APPROVE_VERDICT_CONFIRMED = "CONFIRMED"


def _auto_approve_state_path():
    from pr_agent.algo.repo_memory import repo_memory_root

    return repo_memory_root() / _AUTO_APPROVE_STATE_FILE


def _read_auto_approve_state() -> dict:
    try:
        path = _auto_approve_state_path()
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        _pr().get_logger().warning(f"Auto-approve state unreadable; treating as empty: {e}")
        return {}


def _auto_approve_last_approved_at(state: dict, repo: str):
    entry = state.get(repo)
    raw = entry.get("last_approved_at") if isinstance(entry, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _auto_approve_rate_limited(state: dict, repo: str, now) -> bool:
    last = _auto_approve_last_approved_at(state, repo)
    if last is None:
        return False
    return (now - last).total_seconds() < _AUTO_APPROVE_MIN_INTERVAL_SECONDS


def _record_auto_approve(repo: str, now, pr_url: str = "") -> bool:
    try:
        state = _read_auto_approve_state()
        state[repo] = {
            "last_approved_at": now.isoformat().replace("+00:00", "Z"),
            "pr_url": pr_url,
        }
        path = _auto_approve_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return True
    except Exception as e:
        _pr().get_logger().warning(f"Failed to persist auto-approve state: {e}")
        return False
