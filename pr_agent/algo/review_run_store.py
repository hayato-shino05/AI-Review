"""Structured per-run review records and repeated-failure alert state.

Two repo_memory artifacts back the dashboard's structured run view and the
repeated-failure notice throttle:

* ``repo_memory/review_runs.jsonl`` — one JSON object per completed or failed
  command run, appended atomically (single ``write`` under ``O_APPEND``) and
  capped at ``MAX_RUN_LINES``; when the cap is exceeded the oldest half is
  dropped via an atomic temp-file rewrite.
* ``repo_memory/failure_alerts.json`` — per repo+PR consecutive-failure
  counters. Review-family failures increment the streak; a success resets it.
  ``alert_status`` reports whether the aggregate "review keeps failing"
  notice is due (streak >= ``FAILURE_ALERT_THRESHOLD`` and the last posted
  alert is older than ``FAILURE_ALERT_INTERVAL_S``).

Every public entry point is exception-safe: a store failure logs a warning
and never interrupts a review.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from pr_agent.algo.inline_comment_dedup import key_issue_fingerprint
from pr_agent.algo.repo_memory import repo_memory_root
from pr_agent.algo.severity import classify_issue_severity
from pr_agent.algo.utils import _as_line
from pr_agent.log import get_logger

RUNS_FILENAME = "review_runs.jsonl"
ALERTS_FILENAME = "failure_alerts.json"

MAX_RUN_LINES = 2000
_TRUNCATE_KEEP_LINES = MAX_RUN_LINES // 2

FAILURE_ALERT_THRESHOLD = 3
FAILURE_ALERT_INTERVAL_S = 6 * 3600

# Bounds for failure_alerts.json: entries for repo#pr pairs not seen within
# ALERTS_MAX_AGE_S are dropped, and the dict is capped at ALERTS_MAX_ENTRIES
# with the stalest entries evicted first.
ALERTS_MAX_AGE_S = 30 * 24 * 3600
ALERTS_MAX_ENTRIES = 500

# Commands whose failures count toward the repeated-failure streak. Other
# commands (ask/describe/config/...) still get a run record but must not
# trigger a "review keeps failing" notice.
REVIEW_ACTIONS = frozenset({"review", "review_pr", "auto_review", "answer"})

# Synthetic command token for pull_request ``closed`` webhook records. The
# JSONL store is append-only, so a PR closing is recorded as its own line
# (``outcome`` is "merged" or "closed") instead of mutating the last review
# run. Analytics separates these from real review runs by this token.
PR_CLOSE_COMMAND = "__close__"

# Bounds for the per-run findings payload: enough for a detail view to show
# WHAT was flagged without letting one JSONL line grow unbounded.
MAX_FINDING_ITEMS = 20
MAX_FINDING_TITLE_CHARS = 140
MAX_FINDING_CONTENT_CHARS = 600
MAX_FINDING_REASONING_CHARS = 400
MAX_FINDING_SUGGESTION_CHARS = 800
MAX_RUN_LINE_BYTES = 32 * 1024
_MAX_TEXT_FIELD_CHARS = 200

# Optional suggestion-ish fields some issue sources may carry (the review
# schema itself has no suggestion field — extra="forbid" — but state records
# and other producers can add one).
_SUGGESTION_FIELD_KEYS = (
    "suggestion",
    "improvement",
    "suggested_change",
    "issue_suggestion",
    "fix_suggestion",
    "code_suggestion",
)

_WS_RE = re.compile(r"\s+")
_BOLD_LINE_RE = re.compile(r"^\*\*(?P<title>[^*\n]+)\*\*\s*$")

# --- Merge-readiness score (0-5, deterministic — no LLM) ---------------------
# Formula: start at 5.0 and subtract, per surviving finding,
# ``severity_penalty * (0.5 + 0.5 * confidence)``. Confidence defaults to
# 0.75 when the finding carries none, so an uncalibrated finding still costs
# ~87.5% of its severity weight. The result is clamped to [0, 5] and rounded
# to one decimal. Only findings that survive into the published review
# (post-verifier) should be passed in — callers feed the same issue list the
# review summary renders.
SCORE_BASE = 5.0
SCORE_SEVERITY_PENALTY = {"P0": 1.5, "P1": 0.8, "P2": 0.3, "P3": 0.1}
SCORE_DEFAULT_CONFIDENCE = 0.75

# Token/cache usage fields persisted from the run's RunDetails collector.
# Omitted entirely when the caller has no usage to report.
TOKEN_USAGE_INT_FIELDS = ("prompt_tokens", "completion_tokens",
                          "cache_read_tokens", "cache_creation_tokens",
                          "total_tokens")

# ``token_usage["stage_tokens"]`` carries a per-stage breakdown
# ``{stage_name: {calls, prompt_tokens, ...}}`` lifted onto the run record as
# a dict. Whitelisted value keys keep the JSONL line predictable; stage count
# and name length are bounded like every other free-ish field.
STAGE_TOKEN_VALUE_KEYS = ("calls", "prompt_tokens", "completion_tokens",
                          "total_tokens", "cache_read_tokens",
                          "cache_creation_tokens")
MAX_STAGE_TOKEN_STAGES = 32

# Compact static-triage payload bounds for the run record.
TRIAGE_MAX_ITEMS = 10
TRIAGE_TITLE_CHARS = 140

_lock = threading.Lock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def runs_path(root: Path | None = None) -> Path:
    return (root or repo_memory_root()) / RUNS_FILENAME


def alerts_path(root: Path | None = None) -> Path:
    return (root or repo_memory_root()) / ALERTS_FILENAME


def parse_repo_pr(pr_url: str) -> tuple[str, int | None]:
    """Extract ``(owner/repo, pr_number)`` from a provider pull-request URL."""
    text = str(pr_url or "")
    marker = "/repos/"
    idx = text.find(marker)
    if idx == -1:
        return "", None
    rest = text[idx + len(marker):]
    parts = rest.split("/")
    if len(parts) < 4 or parts[2] != "pulls":
        return "", None
    repo = f"{parts[0]}/{parts[1]}"
    try:
        return repo, int(parts[3])
    except (TypeError, ValueError):
        return repo, None


def _issue_header_content(issue: dict) -> tuple[str, str]:
    """Pull (header, content) out of a structured issue or state finding.

    Structured ``key_issues_to_review`` entries carry ``issue_header`` /
    ``issue_content``; persisted finding-state records carry ``body`` (which
    embeds the ``**Header**`` lead) instead.
    """
    header = str(
        issue.get("issue_header")
        or issue.get("header")
        or issue.get("title")
        or ""
    )
    content = str(
        issue.get("issue_content")
        or issue.get("body")
        or issue.get("description")
        or issue.get("content")
        or ""
    )
    return header, content


def _issue_path(issue: dict) -> str:
    return str(issue.get("relevant_file") or issue.get("path") or "").strip()


def _issue_start_line(issue: dict) -> int | None:
    return _as_line(
        issue.get("start_line")
        or issue.get("line_start")
        or issue.get("relevant_lines_start")
    )


def _issue_end_line(issue: dict) -> int | None:
    return _as_line(issue.get("end_line") or issue.get("line_end"))


def _clip_text(value, limit: int) -> str:
    """Whitespace-normalize and cap a free-text field; "" when absent."""
    if value is None or isinstance(value, bool):
        return ""
    return _WS_RE.sub(" ", str(value)).strip()[:limit]


def _issue_confidence(issue: dict) -> float | None:
    """Calibrated 0.0-1.0 confidence, or None when absent/out of range."""
    value = issue.get("confidence")
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None
    text = str(value).strip()
    if text.endswith("%") or (number > 1.0 and number == int(number)
                              and number <= 100.0):
        number /= 100.0
    return number if 0.0 <= number <= 1.0 else None


def _issue_suggestion(issue: dict) -> str:
    for key in _SUGGESTION_FIELD_KEYS:
        text = _clip_text(issue.get(key), MAX_FINDING_SUGGESTION_CHARS)
        if text:
            return text
    return ""


def _finding_title(header: str, content: str) -> str:
    """Display title: the explicit header, else the body's bold lead line."""
    title = header.strip()
    if not title:
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            match = _BOLD_LINE_RE.match(line)
            title = match.group("title") if match else line.lstrip("#").strip()
            break
    title = _WS_RE.sub(" ", title).strip(" *_#`")
    return title[:MAX_FINDING_TITLE_CHARS]


def _finding_id(issue: dict, header: str, content: str, path: str) -> str:
    """Stable id matching review_finding_state when one is already persisted."""
    existing = str(issue.get("finding_id") or "").strip()
    if existing:
        return existing
    if not path:
        return ""
    # Rebuild the ``**Header**\n\ncontent`` body pr_reviewer persists so the
    # fingerprint agrees with the lifecycle state's id for the same finding.
    body = f"**{header}**\n\n{content}" if header else content
    return str(key_issue_fingerprint(path, _WS_RE.sub(" ", body).lower()))


def summarize_finding_details(
    issues: Iterable[Any] | None,
    max_items: int = MAX_FINDING_ITEMS,
) -> list[dict]:
    """Compact per-finding payload for the run record.

    Each item carries severity/file/line/title/id plus, when present on the
    source issue, the finding body (``content``), ``reasoning``,
    ``confidence``, ``end_line`` and a ``suggestion`` text — enough for the
    dashboard detail view to render full findings. Capped at ``max_items``
    and field-truncated so a run line stays small; ``_bound_record_size``
    sheds findings from the tail if the line still exceeds the byte cap.
    Best-effort: malformed entries are skipped, never raised.
    """
    details: list[dict] = []
    for issue in issues or []:
        if len(details) >= max_items:
            break
        if not isinstance(issue, dict):
            continue
        try:
            header, content = _issue_header_content(issue)
            if not header and not content:
                continue
            path = _issue_path(issue)
            try:
                severity = classify_issue_severity(header, content).p_code
            except Exception:
                severity = "P2"
            item = {
                "severity": severity,
                "file": path,
                "line": _issue_start_line(issue),
                "title": _finding_title(header, content),
                "finding_id": _finding_id(issue, header, content, path),
                "content": _clip_text(content, MAX_FINDING_CONTENT_CHARS),
                "reasoning": _clip_text(
                    issue.get("reasoning"), MAX_FINDING_REASONING_CHARS),
                "reproduction": _clip_text(
                    issue.get("reproduction"), MAX_FINDING_REASONING_CHARS),
                "fix_prompt": _clip_text(
                    issue.get("fix_prompt"), MAX_FINDING_SUGGESTION_CHARS),
                "category": _clip_text(issue.get("category"), 24).lower(),
                "confidence": _issue_confidence(issue),
                "end_line": _issue_end_line(issue),
                "suggestion": _issue_suggestion(issue),
            }
            details.append({k: v for k, v in item.items() if v not in (None, "")})
        except Exception:
            continue
    return details


def compute_review_score(issues: Iterable[Any] | None) -> float:
    """Deterministic 0-5 merge-readiness score from the surviving findings.

    See the module constants for the formula. ``issues`` is the same list
    ``summarize_findings`` consumes (structured ``key_issues_to_review``
    entries or persisted finding-state records); malformed entries are
    skipped exactly like the counters do, so the score always agrees with
    the recorded severity counts.
    """
    score = SCORE_BASE
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        header, content = _issue_header_content(issue)
        if not header and not content:
            continue
        try:
            p_code = classify_issue_severity(header, content).p_code
        except Exception:
            p_code = "P2"
        penalty = SCORE_SEVERITY_PENALTY.get(
            str(p_code).upper(), SCORE_SEVERITY_PENALTY["P2"])
        confidence = _issue_confidence(issue)
        if confidence is None:
            confidence = SCORE_DEFAULT_CONFIDENCE
        score -= penalty * (0.5 + 0.5 * confidence)
    return round(max(0.0, min(SCORE_BASE, score)), 1)


# Verdict bands shared with the dashboard artifact panel (web/app.js
# artifactVerdict): request_changes on any P0 or score < 1.5, then
# changes_suggested < 3.0, approve_comments < 4.25, else approve.
SCORE_VERDICT_BANDS = ((1.5, "request_changes"), (3.0, "changes_suggested"),
                       (4.25, "approve_comments"))


def score_verdict(score: Any, p0_count: int = 0) -> str | None:
    """Artifact verdict label for a 0-5 score; None when score is unusable."""
    if score is None or isinstance(score, bool):
        return None
    try:
        value = float(score)
    except (TypeError, ValueError):
        return None
    if not 0.0 <= value <= SCORE_BASE:
        return None
    if (p0_count or 0) > 0 or value < SCORE_VERDICT_BANDS[0][0]:
        return "request_changes"
    if value < SCORE_VERDICT_BANDS[1][0]:
        return "changes_suggested"
    if value < SCORE_VERDICT_BANDS[2][0]:
        return "approve_comments"
    return "approve"


def summarize_static_triage(result, max_items: int = TRIAGE_MAX_ITEMS) -> dict | None:
    """Compact ``triage`` payload for the run record; None when absent.

    ``result`` is the ``static_triage.TriageResult`` cached on the reviewer
    tool (``_static_triage_result``). Duck-typed so this module never imports
    the triage module. Best-effort: any malformed shape yields None rather
    than breaking run recording.
    """
    try:
        if result is None or not getattr(result, "enabled", False):
            return None
        findings = getattr(result, "findings", None) or []
        items = []
        for finding in list(findings)[:max_items]:
            try:
                item = {
                    "severity": str(getattr(finding, "severity", "") or ""),
                    "file": str(getattr(finding, "path", "") or ""),
                    "title": _clip_text(
                        getattr(finding, "message", ""), TRIAGE_TITLE_CHARS),
                }
            except Exception:
                continue
            if item["title"] or item["file"]:
                items.append(item)
        return {"count": len(findings), "items": items}
    except Exception:
        return None


def summarize_findings(issues: Iterable[Any] | None) -> dict[str, int]:
    """Count findings and bucket them by classified severity (P0-P3)."""
    counts = {
        "findings_count": 0,
        "p0_count": 0,
        "p1_count": 0,
        "p2_count": 0,
        "p3_count": 0,
    }
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        header, content = _issue_header_content(issue)
        if not header and not content:
            continue
        counts["findings_count"] += 1
        try:
            p_code = classify_issue_severity(header, content).p_code
        except Exception:
            p_code = "P2"
        key = f"{str(p_code).lower()}_count"
        if key in counts:
            counts[key] += 1
    return counts


def _append_run_line(path: Path, record: dict) -> None:
    line = json.dumps(record, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 'a' mode maps to O_APPEND: a single write() lands contiguously even when
    # another process appends concurrently.
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)


def _file_line_count(path: Path) -> int:
    """Count lines in ``path`` without materializing them; -1 on read error.

    Scans raw bytes in 1MiB chunks (``bytes.count`` stays in C) so the per-append
    cap check does not decode the whole file into a list of strings. A
    trailing unterminated line still counts.
    """
    try:
        with open(path, "rb") as fh:
            count = 0
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                count += chunk.count(b"\n")
            if fh.tell() > 0:
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    count += 1
            return count
    except OSError:
        return -1


def _cap_runs_file(path: Path) -> None:
    """Keep only the newest half of the file once it exceeds MAX_RUN_LINES."""
    # Cheap byte scan first: the file is append-only and capped, but a full
    # readlines() on every append would decode tens of MB under _lock.
    if _file_line_count(path) <= MAX_RUN_LINES:
        return
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return
    if len(lines) <= MAX_RUN_LINES:
        return
    keep = lines[-_TRUNCATE_KEEP_LINES:]
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            tmp.writelines(keep)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def iter_runs(path: Path | None = None, max_lines: int | None = None) -> Iterator[dict]:
    """Yield parsed run records, tolerating blank and corrupt lines."""
    path = path or runs_path()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(record, dict):
                    yield record
    except OSError:
        return


def _alert_key(repo: str, pr) -> str:
    return f"{repo}#{pr}"


def _load_alerts(path: Path | None = None) -> dict:
    path = path or alerts_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _alert_last_seen(entry: dict) -> float:
    """Latest timestamp recorded on an alert entry, or 0 when unparseable."""
    latest = 0.0
    for field in ("last_failure_ts", "last_success_ts", "last_alert_ts"):
        ts = _parse_ts(entry.get(field))
        if ts is not None and ts > latest:
            latest = ts
    return latest


def _prune_alerts(state: dict) -> dict:
    """Drop stale alert entries and cap the dict size before persisting."""
    now = datetime.now(timezone.utc).timestamp()
    pruned = {
        key: entry for key, entry in state.items()
        if isinstance(entry, dict)
        and (now - _alert_last_seen(entry)) <= ALERTS_MAX_AGE_S
    }
    if len(pruned) > ALERTS_MAX_ENTRIES:
        ordered = sorted(pruned.items(), key=lambda kv: _alert_last_seen(kv[1]))
        pruned = dict(ordered[-ALERTS_MAX_ENTRIES:])
    return pruned


def _save_alerts(state: dict, path: Path | None = None) -> None:
    path = path or alerts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            json.dump(_prune_alerts(state), tmp, ensure_ascii=False, indent=1)
            tmp.write("\n")
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _parse_ts(value) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


def _note_alert_outcome(
    repo: str,
    pr,
    command: str,
    outcome: str,
    error: str | None,
    path: Path | None = None,
) -> None:
    """Update the consecutive-failure streak for review-family commands."""
    if not repo or pr is None or command not in REVIEW_ACTIONS:
        return
    state = _load_alerts(path)
    key = _alert_key(repo, pr)
    entry = state.get(key)
    if not isinstance(entry, dict):
        entry = {"consecutive_failures": 0}
    now = _now_iso()
    if outcome == "success":
        entry["consecutive_failures"] = 0
        entry["last_error"] = None
        entry["last_alert_ts"] = None
        entry["last_success_ts"] = now
    elif outcome == "failure":
        entry["consecutive_failures"] = int(entry.get("consecutive_failures") or 0) + 1
        entry["last_error"] = (error or "unknown error")[:200]
        entry["last_failure_ts"] = now
    else:
        return
    state[key] = entry
    _save_alerts(state, path)


def alert_status(repo: str, pr, path: Path | None = None) -> dict:
    """Return the throttled-alert verdict for a repo+PR failure streak.

    ``alert_due`` is True only when the streak reached the threshold and no
    aggregate notice was posted within ``FAILURE_ALERT_INTERVAL_S``.
    """
    status = {
        "consecutive_failures": 0,
        "alert_due": False,
        "last_error": None,
        "last_alert_ts": None,
    }
    if not repo or pr is None:
        return status
    entry = _load_alerts(path).get(_alert_key(repo, pr))
    if not isinstance(entry, dict):
        return status
    consecutive = int(entry.get("consecutive_failures") or 0)
    last_alert_ts = _parse_ts(entry.get("last_alert_ts"))
    throttled = (
        last_alert_ts is not None
        and (datetime.now(timezone.utc).timestamp() - last_alert_ts) < FAILURE_ALERT_INTERVAL_S
    )
    status.update(
        consecutive_failures=consecutive,
        alert_due=consecutive >= FAILURE_ALERT_THRESHOLD and not throttled,
        last_error=entry.get("last_error"),
        last_alert_ts=entry.get("last_alert_ts"),
    )
    return status


def mark_alert_posted(repo: str, pr, path: Path | None = None) -> None:
    """Record that the aggregate notice was posted, starting the throttle window."""
    if not repo or pr is None:
        return
    state = _load_alerts(path)
    key = _alert_key(repo, pr)
    entry = state.get(key)
    if not isinstance(entry, dict):
        entry = {"consecutive_failures": 0}
    entry["last_alert_ts"] = _now_iso()
    state[key] = entry
    _save_alerts(state, path)


def _coerce_finding_details(finding_details: Any) -> list[dict]:
    """Keep only well-formed detail dicts, capped at MAX_FINDING_ITEMS."""
    if not isinstance(finding_details, list):
        return []
    return [
        item for item in finding_details[:MAX_FINDING_ITEMS]
        if isinstance(item, dict)
    ]


def _record_line_size(record: dict) -> int:
    return len(json.dumps(record, ensure_ascii=False).encode("utf-8"))


def _bound_record_size(record: dict) -> None:
    """Shedding order: findings tail first, then long text fields.

    The JSONL line must stay under MAX_RUN_LINE_BYTES so a single pathological
    finding set cannot bloat the file the dashboard tails.
    """
    findings = record.get("findings")
    while isinstance(findings, list) and findings and _record_line_size(record) > MAX_RUN_LINE_BYTES:
        findings.pop()
    for key in ("model", "head_sha", "repo", "command", "level", "trigger"):
        if _record_line_size(record) <= MAX_RUN_LINE_BYTES:
            break
        record[key] = str(record.get(key) or "")[:_MAX_TEXT_FIELD_CHARS]
    if _record_line_size(record) > MAX_RUN_LINE_BYTES and isinstance(record.get("pr"), str):
        record["pr"] = record["pr"][:_MAX_TEXT_FIELD_CHARS]


def _coerce_stage_token_entry(entry) -> dict:
    """Keep only whitelisted int-coercible counters from a stage bucket."""
    if not isinstance(entry, dict):
        return {}
    out = {}
    for key in STAGE_TOKEN_VALUE_KEYS:
        value = entry.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            out[key] = int(value)
        except (TypeError, ValueError):
            continue
    return out


def _build_run_record(
    repo: str,
    pr,
    *,
    command: str,
    level: str = "",
    trigger: str = "command",
    outcome: str,
    findings: dict | None = None,
    finding_details: list | None = None,
    duration_s: float = 0.0,
    model: str = "",
    error: str | None = None,
    head_sha: str = "",
    score: float | None = None,
    author: str = "",
    triage: dict | None = None,
    outdated: dict | None = None,
    token_usage: dict | None = None,
    gate: dict | None = None,
    ratings: dict | None = None,
) -> dict:
    """Build the run-record dict shared by the sync and async entry points.

    Pure CPU work (no file I/O); callers own persistence and error handling.
    """
    findings = findings or {}
    record = {
        "ts": _now_iso(),
        "repo": repo or "",
        "pr": pr,
        "command": command or "",
        "level": level or "",
        "trigger": trigger or "command",
        "outcome": outcome,
        "findings_count": int(findings.get("findings_count") or 0),
        "p0_count": int(findings.get("p0_count") or 0),
        "p1_count": int(findings.get("p1_count") or 0),
        "p2_count": int(findings.get("p2_count") or 0),
        "p3_count": int(findings.get("p3_count") or 0),
        "duration_s": round(float(duration_s or 0.0), 3),
        "model": model or "",
        "error": (error or None) and str(error)[:200] or None,
        "head_sha": head_sha or "",
        "findings": _coerce_finding_details(finding_details),
    }
    # Optional enrichment fields: omitted entirely when absent so older
    # records and non-review commands keep their shape.
    if score is not None:
        try:
            record["score"] = round(
                max(0.0, min(SCORE_BASE, float(score))), 1)
        except (TypeError, ValueError):
            pass
    verdict = score_verdict(record.get("score"),
                            int(findings.get("p0_count") or 0))
    if verdict:
        record["verdict"] = verdict
    author_text = _clip_text(author, _MAX_TEXT_FIELD_CHARS)
    if author_text:
        record["author"] = author_text
    if isinstance(triage, dict) and triage:
        record["triage"] = triage
    if isinstance(outdated, dict) and outdated:
        record["outdated"] = outdated
    if isinstance(token_usage, dict):
        for key in TOKEN_USAGE_INT_FIELDS:
            value = token_usage.get(key)
            if value is None or isinstance(value, bool):
                continue
            try:
                record[key] = int(value)
            except (TypeError, ValueError):
                continue
        cost = token_usage.get("cost_usd")
        if cost is not None and not isinstance(cost, bool):
            try:
                record["cost_usd"] = round(float(cost), 6)
            except (TypeError, ValueError):
                pass
        stage_tokens = token_usage.get("stage_tokens")
        if isinstance(stage_tokens, dict) and stage_tokens:
            coerced = {}
            for stage, entry in stage_tokens.items():
                if len(coerced) >= MAX_STAGE_TOKEN_STAGES:
                    break
                clean = _coerce_stage_token_entry(entry)
                if clean:
                    coerced[str(stage)[:_MAX_TEXT_FIELD_CHARS] or "unknown"] = clean
            if coerced:
                record["stage_tokens"] = coerced
    if isinstance(gate, dict) and gate.get("status"):
        record["gate_status"] = str(gate["status"])[:16]
        failed = gate.get("failed")
        if isinstance(failed, list) and failed:
            record["gate_failed_count"] = min(len(failed), 999)
    if isinstance(ratings, dict) and ratings:
        clean = {q: str(ratings[q])[:1].upper()
                 for q in ("security", "reliability", "maintainability")
                 if str(ratings.get(q) or "")[:1].upper() in {"A", "B", "C", "D", "E"}}
        if clean:
            record["ratings"] = clean
    _bound_record_size(record)
    return record


def _persist_run_record(target: Path, record: dict, repo: str, pr) -> None:
    """Locked append+cap, then the failure-alert state update.

    Runs entirely on the caller's thread. ``_lock`` is a ``threading.Lock``
    acquired inside whichever thread invokes this, so it still serializes the
    JSONL append/cap against synchronous callers when the async entry point
    offloads the call via ``asyncio.to_thread``. The alert update keeps its
    own fail-open guard: it must never turn a successful append into a
    reported failure.
    """
    with _lock:
        _append_run_line(target, record)
        _cap_runs_file(target)
    try:
        _note_alert_outcome(
            repo, pr, record["command"], record["outcome"], record["error"])
    except Exception as e:
        get_logger().warning(
            f"Failed to update review-failure alert state: {type(e).__name__}: {e}"
        )


def record_review_run(
    repo: str,
    pr,
    *,
    command: str,
    level: str = "",
    trigger: str = "command",
    outcome: str,
    findings: dict | None = None,
    finding_details: list | None = None,
    duration_s: float = 0.0,
    model: str = "",
    error: str | None = None,
    head_sha: str = "",
    score: float | None = None,
    author: str = "",
    triage: dict | None = None,
    outdated: dict | None = None,
    token_usage: dict | None = None,
    gate: dict | None = None,
    ratings: dict | None = None,
    path: Path | None = None,
) -> dict | None:
    """Append one run record and update the failure streak; never raises.

    ``findings`` is the dict returned by :func:`summarize_findings` (missing
    keys default to zero). ``finding_details`` is the compact list returned by
    :func:`summarize_finding_details`, stored under ``findings``; pass an empty
    list or None for non-review commands. ``score`` is the 0-5 merge-readiness
    score from :func:`compute_review_score` (clamped/rounded on store),
    ``author`` the PR author login, ``triage`` the compact dict from
    :func:`summarize_static_triage`, and ``outdated`` the resolved-fraction
    metric ``{"rate", "resolved", "total"}`` from
    ``pr_reviewer.compute_outdated_rate`` — all optional and omitted when
    empty. ``token_usage`` is an optional dict with the
    :data:`TOKEN_USAGE_INT_FIELDS` counters plus ``cost_usd`` and an optional
    ``stage_tokens`` mapping (``{stage: {calls, prompt_tokens, ...}}``) stored
    verbatim under ``record["stage_tokens"]``; only the keys present and
    coercible are stored, so records without usage keep their
    shape. ``path`` overrides the runs file location (tests). Returns the
    recorded dict, or None when the write failed.

    Synchronous callers (webhook handlers, tests) use this directly; callers
    already on the event loop should use :func:`record_review_run_async`.
    """
    try:
        record = _build_run_record(
            repo, pr, command=command, level=level, trigger=trigger,
            outcome=outcome, findings=findings,
            finding_details=finding_details, duration_s=duration_s,
            model=model, error=error, head_sha=head_sha, score=score,
            author=author, triage=triage, outdated=outdated,
            token_usage=token_usage, gate=gate, ratings=ratings)
        _persist_run_record(path or runs_path(), record, repo, pr)
        return record
    except Exception as e:
        get_logger().warning(
            f"Failed to record review run: {type(e).__name__}: {e}"
        )
        return None


async def record_review_run_async(
    repo: str,
    pr,
    *,
    command: str,
    level: str = "",
    trigger: str = "command",
    outcome: str,
    findings: dict | None = None,
    finding_details: list | None = None,
    duration_s: float = 0.0,
    model: str = "",
    error: str | None = None,
    head_sha: str = "",
    score: float | None = None,
    author: str = "",
    triage: dict | None = None,
    outdated: dict | None = None,
    token_usage: dict | None = None,
    gate: dict | None = None,
    ratings: dict | None = None,
    path: Path | None = None,
) -> dict | None:
    """Async twin of :func:`record_review_run` for callers on the event loop.

    Builds the identical record, then offloads the locked JSONL append/cap
    and the alert-state file update to a worker thread via
    ``asyncio.to_thread`` so review completion does not block the loop. Same
    never-raises contract and return value as the sync version.
    """
    try:
        record = _build_run_record(
            repo, pr, command=command, level=level, trigger=trigger,
            outcome=outcome, findings=findings,
            finding_details=finding_details, duration_s=duration_s,
            model=model, error=error, head_sha=head_sha, score=score,
            author=author, triage=triage, outdated=outdated,
            token_usage=token_usage, gate=gate, ratings=ratings)
        await asyncio.to_thread(
            _persist_run_record, path or runs_path(), record, repo, pr)
        return record
    except Exception as e:
        get_logger().warning(
            f"Failed to record review run: {type(e).__name__}: {e}"
        )
        return None


def record_pr_closure(repo: str, pr, *, merged: bool,
                      path: Path | None = None) -> dict | None:
    """Append a synthetic closure record for a ``pull_request closed`` event.

    ``outcome`` is ``"merged"`` or ``"closed"`` under ``command``
    ``PR_CLOSE_COMMAND`` with ``trigger="webhook"``; every other field is the
    record_review_run default (zero counts, empty findings). Never raises.
    """
    try:
        return record_review_run(
            repo, pr,
            command=PR_CLOSE_COMMAND,
            trigger="webhook",
            outcome="merged" if merged else "closed",
            path=path,
        )
    except Exception as e:
        get_logger().warning(
            f"Failed to record PR closure: {type(e).__name__}: {e}"
        )
        return None


_RUNS_SCAN_CHUNK_BYTES = 256 * 1024


def _iter_lines_reversed(path: Path) -> Iterator[str]:
    """Yield a file's non-blank lines newest-first without loading it all.

    Reads fixed-size chunks backwards and reassembles lines split across
    chunk boundaries (``\\n`` never occurs inside a UTF-8 multibyte
    sequence, so byte-level splitting is safe). Best-effort: a missing or
    unreadable file simply yields nothing.
    """
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            pos = fh.tell()
            # ``carry`` holds the right portion of a line whose left portion
            # lives in earlier (not yet read) bytes; it is bounded on the
            # right by a newline or EOF, so it completes once joined.
            carry = b""
            while pos > 0:
                start = max(0, pos - _RUNS_SCAN_CHUNK_BYTES)
                fh.seek(start)
                parts = (fh.read(pos - start) + carry).split(b"\n")
                pos = start
                if pos > 0:
                    carry = parts[0]
                    parts = parts[1:]
                for raw in reversed(parts):
                    line = raw.decode("utf-8", errors="replace").strip()
                    if line:
                        yield line
    except OSError:
        return


def _run_record_matches(record: dict, want_repo: str, want_pr: str,
                        want_outcome: str | None,
                        cmd_filter: set[str] | None) -> bool:
    """Shared repo+pr(+outcome/command) match for the tail-scan lookups."""
    if str(record.get("repo") or "").strip().lower() != want_repo:
        return False
    if str(record.get("pr") or "").strip() != want_pr:
        return False
    if want_outcome is not None and (
            str(record.get("outcome") or "").strip().lower()
            != want_outcome):
        return False
    if cmd_filter is not None and (
            str(record.get("command") or "").strip().lower()
            not in cmd_filter):
        return False
    return True


def _scan_match_args(repo, pr, outcome, commands):
    """Normalize the match arguments shared by the tail-scan lookups."""
    want_repo = str(repo or "").strip().lower()
    want_pr = str(pr).strip()
    if not want_repo or not want_pr or want_pr == "None":
        return None
    want_outcome = str(outcome).strip().lower() if outcome else None
    cmd_filter = (
        {str(c).strip().lower() for c in commands} if commands else None
    )
    return want_repo, want_pr, want_outcome, cmd_filter


def latest_run_for_pr(repo: str, pr, *, path: Path | None = None,
                      outcome: str | None = None,
                      commands: Iterable[str] | None = None) -> dict | None:
    """Return the newest run record for ``repo`` + ``pr``, or None.

    Scans the JSONL tail backwards and returns on the first match, so callers
    only pay for the lines newer than the hit. ``outcome`` compares
    case-insensitively; ``commands`` (when given) restricts to that set of
    command tokens, also case-insensitive. Repo matching is case-insensitive,
    PR matching is by string form (records may store int or str). Any read or
    parse problem yields None — callers must treat "no record" as
    "cannot prove a prior run", never as an error.
    """
    try:
        match_args = _scan_match_args(repo, pr, outcome, commands)
        if match_args is None:
            return None
        want_repo, want_pr, want_outcome, cmd_filter = match_args
        target = path or runs_path()
        for line in _iter_lines_reversed(target):
            # Cheap gate before json.loads: a matching record must contain
            # the repo slug verbatim (JSON keeps the string contiguous).
            if want_repo not in line.lower():
                continue
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(record, dict):
                continue
            if _run_record_matches(
                    record, want_repo, want_pr, want_outcome, cmd_filter):
                return record
        return None
    except Exception:
        return None


def recent_runs_for_pr(repo: str, pr, *, limit: int = 3,
                       path: Path | None = None,
                       outcome: str | None = None,
                       commands: Iterable[str] | None = None) -> list[dict]:
    """Return up to ``limit`` newest-first run records for ``repo`` + ``pr``.

    Same matching rules as :func:`latest_run_for_pr` (``outcome`` and
    ``commands`` filters included) but collects matches instead of stopping
    at the first. Any read or parse problem yields ``[]`` — callers must
    treat an empty list as "no provable history", never as an error.
    """
    try:
        match_args = _scan_match_args(repo, pr, outcome, commands)
        if match_args is None or limit <= 0:
            return []
        want_repo, want_pr, want_outcome, cmd_filter = match_args
        matches: list[dict] = []
        for line in _iter_lines_reversed(path or runs_path()):
            if want_repo not in line.lower():
                continue
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(record, dict):
                continue
            if _run_record_matches(
                    record, want_repo, want_pr, want_outcome, cmd_filter):
                matches.append(record)
                if len(matches) >= limit:
                    break
        return matches
    except Exception:
        return []
