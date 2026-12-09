"""Poll GitHub reactions on PR-Agent review comments into repo learnings.

GitHub emits no webhook for reactions, so this module polls: it lists the
bot's recent inline review comments on the bound PR, fetches each comment's
reactions, and appends a ``kind="reaction"`` record to the same JSONL store
``repo_learnings`` uses whenever the net 👍/👎 signal changes. A small state
file maps ``comment_id`` -> last seen reaction signature so an unchanged
signal is never recorded twice.

Everything is fail-open: missing provider methods, API errors, and corrupt
state all degrade to "record nothing" — this runs inside webhook handling
and must never raise.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pr_agent.algo import repo_learnings as rl
from pr_agent.algo.feedback_store import append_jsonl
from pr_agent.algo.inline_comment_dedup import strip_markers
from pr_agent.algo.repo_memory import repo_memory_path, safe_repo_stem
from pr_agent.log import get_logger

DEFAULT_MAX_COMMENTS = 30     # inline comments scanned per invocation
MAX_COMMENT_LOOKUPS = 30      # hard cap on reaction API calls per invocation
EXCERPT_MAX_CHARS = 300
STATE_MAX_ENTRIES = 2000      # bound the dedupe state file

_THUMBS_UP = "+1"
_THUMBS_DOWN = "-1"

_WS_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")
_PR_NUMBER_RE = re.compile(r"/pulls/(\d+)|/pull/(\d+)")


def _state_file(repo_slug: str, state_path: str | Path | None) -> Path | None:
    if state_path is not None:
        return Path(state_path)
    stem = safe_repo_stem(repo_slug, joiner="__")
    if stem is None:
        return None
    return repo_memory_path(rl.STORE_DIRNAME, f"reaction_state_{stem}.json")


def _load_state(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(path: Path | None, state: dict[str, Any]) -> None:
    if path is None:
        return
    try:
        while len(state) > STATE_MAX_ENTRIES:
            state.pop(next(iter(state)))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        get_logger().warning(f"Failed to persist reaction state: {e}")


def _thumb_counts(reactions: Any) -> tuple[int, int]:
    """Count 👍 (+1) and 👎 (-1) entries in a reactions payload."""
    up = down = 0
    if not isinstance(reactions, list):
        return up, down
    for item in reactions:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip().casefold()
        if content == _THUMBS_UP:
            up += 1
        elif content == _THUMBS_DOWN:
            down += 1
    return up, down


def _excerpt(body: str) -> str:
    """One-line excerpt of the finding text, markers and tags stripped."""
    try:
        text = strip_markers(body or "")
        text = _TAG_RE.sub(" ", text)
        text = _WS_RE.sub(" ", text).strip()
        if len(text) > EXCERPT_MAX_CHARS:
            text = text[: EXCERPT_MAX_CHARS - 1].rstrip() + "…"
        return text
    except Exception:
        return ""


def _pr_number(api_url: str, comment: dict) -> int | None:
    candidate = comment.get("pr_number")
    if isinstance(candidate, int):
        return candidate
    match = _PR_NUMBER_RE.search(api_url or "")
    if match:
        try:
            return int(match.group(1) or match.group(2))
        except (TypeError, ValueError):
            return None
    return None


def _record_signal(repo_slug: str, store: Path, comment: dict, api_url: str,
                   up: int, down: int) -> bool:
    """Append one kind="reaction" learning record; True when written."""
    body = str(comment.get("body") or "")
    excerpt = rl.comment_summary(body) or _excerpt(body)
    if not excerpt:
        return False
    sentiment = "positive" if up > down else "negative"
    record = {
        "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "pr": _pr_number(api_url, comment),
        "pr_url": api_url or "",
        "path": str(comment.get("path") or "")[:400],
        "fingerprint": rl.comment_fingerprint(body),
        "comment_id": comment.get("id"),
        "reply_text": excerpt[: rl.REPLY_MAX_CHARS],
        "sentiment": sentiment,
        "author": "",
        "kind": "reaction",
        "reactions": {"up": up, "down": down},
    }
    summary = rl.comment_summary(body)
    if summary and summary != excerpt:
        record["summary"] = summary
    try:
        append_jsonl(store, record)
        rl._trim_store(store)
        return True
    except Exception as e:
        get_logger().warning(f"Failed to record reaction learning: {e}")
        return False


def collect_reaction_signals(provider: Any, api_url: str, repo_slug: str,
                             state_path: str | Path | None = None) -> int:
    """Poll reactions on the bot's recent review comments; return records added.

    Scans up to ``DEFAULT_MAX_COMMENTS`` inline comments and makes at most
    ``MAX_COMMENT_LOOKUPS`` reaction API calls. A record is appended only
    when a comment's 👍/👎 signature is new or changed since the last poll;
    equal counts are neutral and never recorded. Never raises.
    """
    try:
        if provider is None or not repo_slug:
            return 0
        list_comments = getattr(provider, "list_agent_review_comments", None)
        list_reactions = getattr(provider, "list_review_comment_reactions", None)
        if not callable(list_comments) or not callable(list_reactions):
            return 0
        store = rl.learnings_path(repo_slug)
        if store is None:
            return 0
        comments = list_comments(limit=DEFAULT_MAX_COMMENTS)
        if not isinstance(comments, list):
            return 0
        state_file = _state_file(repo_slug, state_path)
        state = _load_state(state_file)
        appended = 0
        lookups = 0
        for comment in comments:
            if lookups >= MAX_COMMENT_LOOKUPS:
                break
            if not isinstance(comment, dict):
                continue
            raw_id = comment.get("id")
            try:
                comment_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            lookups += 1
            try:
                reactions = list_reactions(comment_id)
            except Exception as e:
                get_logger().warning(
                    f"Failed to fetch reactions for comment {comment_id}: {e}")
                reactions = []
            up, down = _thumb_counts(reactions)
            signature = f"{up}:{down}"
            key = str(comment_id)
            previous = state.get(key)
            previous_sig = (previous.get("sig") if isinstance(previous, dict)
                            else previous)
            state[key] = {"sig": signature,
                          "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z")}
            if signature == previous_sig or up == down:
                continue
            comment = dict(comment)
            comment["id"] = comment_id
            if _record_signal(repo_slug, store, comment, api_url, up, down):
                appended += 1
        _save_state(state_file, state)
        return appended
    except Exception as e:
        get_logger().warning(f"collect_reaction_signals failed: {type(e).__name__}: {e}")
        return 0
