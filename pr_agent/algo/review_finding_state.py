"""Persist review finding state across runs."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pr_agent.algo.fuzzy_dedup import findings_fuzzy_match
from pr_agent.algo.inline_comment_dedup import key_issue_fingerprint, key_issue_stable_fingerprint
from pr_agent.algo.utils import _as_line

STATE_SCHEMA_VERSION = 1
DEFAULT_MAX_RESOLVED_FINDINGS = 20
_STATE_MARKER_RE = re.compile(
    r"<!-- pr-agent-review-state:v(?P<version>\d+)\n(?P<payload>.*?)\n-->",
    re.DOTALL,
)
_STATE_MARKER_NAMESPACE = "<!-- pr-agent-review-state"
_WHITESPACE_RE = re.compile(r"\s+")
_VALID_STATES = {"ACTIVE", "RESOLVED", "ADDRESSSED"}
# ADDRESSSED: a previous ACTIVE finding the latest review stopped reporting
# while commits after its last-seen head touched its file+lines — likely
# fixed, surfaced separately from RESOLVED and eligible for thread resolution.
_STATE_ADDRESSED = "ADDRESSSED"
_FINDING_HEADER_RE = re.compile(r"\*\*(?P<header>[^*\n]+)\*\*\n\n(?P<content>.*)", re.DOTALL)


@dataclass(frozen=True)
class ParsedReviewState:
    state: dict[str, Any] | None
    present: bool
    valid: bool


@dataclass(frozen=True)
class ReconciliationResult:
    state: dict[str, Any]
    changed: bool
    resolved_ids: tuple[str, ...]
    reopened_ids: tuple[str, ...]
    addressed_ids: tuple[str, ...] = ()


def _timestamp(value: str | None) -> str:
    if value:
        return value
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def normalize_finding(finding: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the stable, display-oriented fields needed for reconciliation."""
    if not isinstance(finding, Mapping):
        return None

    path = str(finding.get("path") or finding.get("relevant_file") or "").strip()
    path = path.strip().strip(chr(96)).lstrip("/")
    body = str(
        finding.get("body")
        or finding.get("issue_content")
        or finding.get("description")
        or ""
    ).strip()
    if not path or not body:
        return None

    # The fingerprint ignores whitespace so re-wrapped prose stays the same finding, but the
    # body is what the resolved section renders, so it keeps the line breaks the reviewer used.
    finding_id = key_issue_fingerprint(path, _WHITESPACE_RE.sub(" ", body).lower())
    start = _as_line(
        finding.get("line_start")
        or finding.get("relevant_lines_start")
        or finding.get("start_line")
    )
    end = _as_line(
        finding.get("line_end")
        or finding.get("relevant_lines_end")
        or finding.get("end_line")
    )
    if start is not None and end is None:
        end = start
    if start is not None and end is not None and end < start:
        end = start

    normalized = {
        "finding_id": finding_id,
        "state": "ACTIVE",
        "body": body,
        "path": path,
    }
    if start is not None:
        normalized["line_start"] = start
    if end is not None:
        normalized["line_end"] = end
    return normalized


def normalize_findings(findings: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Normalize and de-duplicate current structured findings deterministically."""
    by_id: dict[str, dict[str, Any]] = {}
    for finding in findings or []:
        normalized = normalize_finding(finding)
        if normalized is not None:
            by_id.setdefault(normalized["finding_id"], normalized)
    return [by_id[finding_id] for finding_id in sorted(by_id)]


def _is_valid_state(state: Any) -> bool:
    if not isinstance(state, dict):
        return False
    if state.get("schema_version") != STATE_SCHEMA_VERSION:
        return False
    if not isinstance(state.get("findings"), list) or not isinstance(state.get("last_run"), dict):
        return False
    finding_ids = set()
    for finding in state["findings"]:
        if not isinstance(finding, dict):
            return False
        if finding.get("state") not in _VALID_STATES:
            return False
        finding_id = finding.get("finding_id")
        if not isinstance(finding_id, str) or not finding_id or finding_id in finding_ids:
            return False
        finding_ids.add(finding_id)
        reopened_count = finding.get("reopened_count", 0)
        if type(reopened_count) is not int or reopened_count < 0:
            return False
        for key in ("path", "body"):
            if not isinstance(finding.get(key), str) or not finding[key]:
                return False
    # Additive schema-v1 field: markers written before fingerprints existed
    # simply lack the key and stay valid; a present-but-wrong-typed value is
    # treated like any other malformed state.
    fingerprint = state.get("review_fingerprint")
    if fingerprint is not None and not isinstance(fingerprint, str):
        return False
    return True


def parse_review_state(comment_body: str) -> ParsedReviewState:
    """Parse the versioned state marker, treating malformed state as unsafe."""
    body = comment_body or ""
    namespace_count = body.count(_STATE_MARKER_NAMESPACE)
    if namespace_count == 0:
        return ParsedReviewState(None, present=False, valid=True)
    if namespace_count != 1:
        return ParsedReviewState(None, present=True, valid=False)
    matches = list(_STATE_MARKER_RE.finditer(body))
    if len(matches) != 1:
        return ParsedReviewState(None, present=True, valid=False)
    match = matches[0]
    try:
        version = int(match.group("version"))
        state = json.loads(match.group("payload"))
    except (TypeError, ValueError, json.JSONDecodeError):
        return ParsedReviewState(None, present=True, valid=False)
    if version != STATE_SCHEMA_VERSION or not _is_valid_state(state):
        return ParsedReviewState(None, present=True, valid=False)
    return ParsedReviewState(state, present=True, valid=True)


def split_review_state_marker(comment_body: str) -> tuple[str, str]:
    """Split a comment into its human text and its hidden state marker.

    Returns ``(body, marker)``; ``marker`` is ``""`` when the comment carries no
    complete marker. Providers that cap comment length use this to keep the
    marker intact while truncating only the human text.
    """
    raw = comment_body or ""
    match = _STATE_MARKER_RE.search(raw)
    if match is None:
        return raw, ""
    body = (raw[: match.start()] + raw[match.end():]).rstrip()
    return body, match.group(0)


def serialize_review_state(state: Mapping[str, Any]) -> str:
    """Serialize state deterministically so repeated updates are diffable."""
    if not _is_valid_state(state):
        raise ValueError("Invalid review finding state")
    payload = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    # An HTML comment ends at the first "-->" or "--!>", and a finding quotes whatever the
    # diff contains. Escaping the ">" keeps the marker one comment; json.loads decodes the
    # escape, so the finding round-trips unchanged.
    payload = payload.replace("-->", "--\\u003e").replace("--!>", "--!\\u003e")
    return f"<!-- pr-agent-review-state:v{STATE_SCHEMA_VERSION}\n{payload}\n-->"


def _stable_finding_key(finding: Mapping[str, Any]) -> str:
    """Severity-insensitive identity for a normalized or stored finding.

    Uses the same whitespace/case normalisation as ``finding_id`` so the two
    keys always describe the same body; only the severity stripping differs.
    """
    path = str(finding.get("path") or "").strip()
    body = _WHITESPACE_RE.sub(" ", str(finding.get("body") or "")).lower()
    return key_issue_stable_fingerprint(path, body)


def _fuzzy_previous_match(
    current: Mapping[str, Any],
    previous_by_id: Mapping[str, dict[str, Any]],
    current_ids: set,
    consumed: set,
) -> dict[str, Any] | None:
    """Find the previous finding a reworded current finding most likely is.

    Exact and stable ids are tried first; this is the last resort for prose
    the model rewrote between runs. Candidates already claimed by an exact
    current finding or consumed by an earlier fuzzy match are skipped, so the
    match stays deterministic.
    """
    for previous in previous_by_id.values():
        previous_id = previous["finding_id"]
        if previous_id in consumed or previous_id in current_ids:
            continue
        if findings_fuzzy_match(
            current.get("path"), current.get("line_start"), current.get("line_end"),
            current.get("body"),
            previous.get("path"), previous.get("line_start"), previous.get("line_end"),
            previous.get("body"),
        ):
            return previous
    return None


def _retained_findings(
    findings: Iterable[dict[str, Any]],
    max_resolved_findings: int,
) -> list[dict[str, Any]]:
    active = [finding for finding in findings if finding["state"] == "ACTIVE"]
    resolved = [finding for finding in findings if finding["state"] in ("RESOLVED", _STATE_ADDRESSED)]
    resolved.sort(
        key=lambda finding: (
            str(finding.get("resolved_at") or finding.get("addressed_at") or ""),
            str(finding["finding_id"]),
        ),
        reverse=True,
    )
    return sorted(
        active + resolved[:max(0, max_resolved_findings)],
        key=lambda finding: finding["finding_id"],
    )


def _state_path_key(path: Any) -> str:
    return str(path or "").strip().strip(chr(96)).lstrip("/")


def _finding_lines_addressed(finding: Mapping[str, Any], changed_lines: Mapping[str, Any]) -> bool:
    """True when a stored finding's file+lines intersect post-review changes.

    ``changed_lines`` maps repo-relative path -> iterable of ``(start, end)``
    inclusive head-side ranges (see ``GitProvider.get_changed_lines_since``).
    A file present with no usable ranges counts as touched at file level —
    the v1 fallback for providers whose delta compare carries no per-line
    data. A file absent from the map, or malformed entries throughout, means
    "no evidence" and returns False. Advisory only: nothing here raises.
    """
    if not isinstance(changed_lines, Mapping):
        return False
    path = _state_path_key(finding.get("path"))
    if not path:
        return False
    ranges = None
    for key, value in changed_lines.items():
        if _state_path_key(key) == path:
            ranges = value
            break
    if ranges is None:
        return False
    if not ranges:
        # File changed since the last review but no line granularity: count
        # the file-level touch as addressed evidence.
        return True
    start = _as_line(finding.get("line_start"))
    end = _as_line(finding.get("line_end"))
    if start is None:
        return True
    if end is None or end < start:
        end = start
    for item in ranges:
        try:
            lo, hi = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError, KeyError):
            continue
        if lo <= hi and start <= hi and lo <= end:
            return True
    return False


def reconcile_review_findings(
    previous_state: Mapping[str, Any] | None,
    current_findings: Iterable[Mapping[str, Any]],
    *,
    allow_resolution: bool,
    excluded_files: Iterable[str] | None = None,
    head_sha: str = "",
    run_id: str = "",
    timestamp: str | None = None,
    max_resolved_findings: int = DEFAULT_MAX_RESOLVED_FINDINGS,
    review_fingerprint: str | None = None,
    changed_lines: Mapping[str, Any] | None = None,
) -> ReconciliationResult:
    """Reconcile current structured findings against the previous state.

    Resolution is deliberately conservative. The caller must only pass
    allow_resolution=True for a successful, complete full review, and the
    previous and current reviewed HEADs must both be known and different.

    ``review_fingerprint`` records the diff fingerprint the review ran against
    (see ``review_fingerprint.compute_review_fingerprint``) so a later push
    whose own changes are identical can skip the LLM call. Callers must only
    pass it after a *complete* successful review; when omitted the previous
    fingerprint is preserved rather than cleared, so partial/blocked updates
    never erase skip-unchanged information.

    ``changed_lines`` optionally maps repo-relative path -> iterable of
    ``(start, end)`` inclusive head-side line ranges changed by commits after
    the previous review head (see ``GitProvider.get_changed_lines_since``).
    When supplied, an ACTIVE finding absent from this review whose file+lines
    intersect those ranges is marked ADDRESSSED instead of RESOLVED; when
    omitted or detection data is unusable every absent finding resolves as
    before (fail-open).
    """
    now = _timestamp(timestamp)
    current = normalize_findings(current_findings)
    previous_findings = list((previous_state or {}).get("findings", []))
    previous_last_run = (previous_state or {}).get("last_run", {})
    previous_head_sha = (
        previous_last_run.get("head_sha", "")
        if isinstance(previous_last_run, Mapping)
        else ""
    )
    resolution_allowed = (
        allow_resolution
        and isinstance(previous_head_sha, str)
        and bool(previous_head_sha.strip())
        and isinstance(head_sha, str)
        and bool(head_sha.strip())
        and previous_head_sha != head_sha
    )
    previous_by_id = {finding["finding_id"]: finding for finding in previous_findings}
    current_by_id = {finding["finding_id"]: finding for finding in current}
    # Secondary identities let a re-graded (stable id) or reworded (fuzzy)
    # finding keep its previous record instead of resolving and re-opening.
    previous_by_stable: dict[str, dict[str, Any]] = {}
    for finding in previous_findings:
        previous_by_stable.setdefault(_stable_finding_key(finding), finding)
    current_stable_keys = {finding["finding_id"]: _stable_finding_key(finding) for finding in current}
    reconciled: dict[str, dict[str, Any]] = {}
    resolved_ids: list[str] = []
    reopened_ids: list[str] = []
    addressed_ids: list[str] = []
    consumed_previous: set[str] = set()
    changed = previous_state is None and bool(current)

    for finding_id, current_finding in current_by_id.items():
        previous = previous_by_id.get(finding_id)
        effective_id = finding_id
        if previous is None:
            stable_candidate = previous_by_stable.get(current_stable_keys[finding_id])
            if (stable_candidate is not None
                    and stable_candidate["finding_id"] not in current_by_id
                    and stable_candidate["finding_id"] not in consumed_previous):
                previous = stable_candidate
            if previous is None:
                previous = _fuzzy_previous_match(
                    current_finding, previous_by_id,
                    set(current_by_id), consumed_previous)
            if previous is not None:
                effective_id = previous["finding_id"]
        if previous is not None and effective_id in reconciled:
            # Another current finding already claimed this record key. Keeping
            # the matched record would silently drop one of the two current
            # findings, so this one falls back to its own identity instead.
            previous = None
            effective_id = finding_id
        if previous is None:
            record = dict(current_finding)
            record.update(first_seen=now, last_seen=now)
            changed = True
            reconciled[finding_id] = record
        else:
            consumed_previous.add(effective_id)
            record = copy.deepcopy(previous)
            old_state = record.get("state")
            update = dict(current_finding)
            update.pop("finding_id", None)
            record.update(update)
            record["state"] = "ACTIVE"
            record["last_seen"] = now
            if old_state == "RESOLVED":
                record["reopened_at"] = now
                record["reopened_count"] = int(record.get("reopened_count", 0)) + 1
                reopened_ids.append(effective_id)
            if record != previous:
                changed = True
            if head_sha:
                record["last_seen_head_sha"] = head_sha
            reconciled[effective_id] = record

    for finding_id, previous in previous_by_id.items():
        if finding_id in current_by_id or finding_id in consumed_previous:
            continue
        record = copy.deepcopy(previous)
        if record.get("state") == "ACTIVE" and resolution_allowed:
            if changed_lines is not None and _finding_lines_addressed(record, changed_lines):
                record["state"] = _STATE_ADDRESSED
                record["addressed_at"] = now
                if head_sha:
                    record["addressed_head_sha"] = head_sha
                if run_id:
                    record["addressed_run_id"] = run_id
                addressed_ids.append(finding_id)
            else:
                record["state"] = "RESOLVED"
                record["resolved_at"] = now
                if head_sha:
                    record["resolved_head_sha"] = head_sha
                if run_id:
                    record["resolution_run_id"] = run_id
                resolved_ids.append(finding_id)
            changed = True
        reconciled[finding_id] = record

    excluded = sorted({str(path) for path in (excluded_files or []) if path})
    state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "findings": _retained_findings(reconciled.values(), max_resolved_findings),
        "last_run": {
            "complete": bool(allow_resolution),
            "excluded_files": excluded,
            "head_sha": head_sha,
            "kind": "full" if allow_resolution else "partial",
            "run_id": run_id,
        },
    }
    previous_fingerprint = (
        (previous_state or {}).get("review_fingerprint")
        if isinstance(previous_state, Mapping)
        else None
    )
    fingerprint = review_fingerprint or previous_fingerprint
    if isinstance(fingerprint, str) and fingerprint:
        state["review_fingerprint"] = fingerprint
    if previous_state is not None and state["findings"] != previous_state.get("findings", []):
        changed = True
    previous_marker_fingerprint = (
        previous_state.get("review_fingerprint") if previous_state is not None else None
    )
    if state.get("review_fingerprint") != previous_marker_fingerprint:
        # A newly recorded (or rotated) fingerprint must reach the marker even
        # when no finding changed, otherwise the skip-unchanged gate could
        # never observe it.
        changed = True
    return ReconciliationResult(
        state=state,
        changed=changed,
        resolved_ids=tuple(sorted(resolved_ids)),
        reopened_ids=tuple(sorted(reopened_ids)),
        addressed_ids=tuple(sorted(addressed_ids)),
    )


def _previous_finding_entry(finding: Mapping[str, Any]) -> dict[str, Any]:
    match = _FINDING_HEADER_RE.fullmatch(finding["body"])
    entry = {
        "state": finding["state"].lower(),
        "relevant_file": finding["path"],
        "start_line": finding.get("line_start"),
        "end_line": finding.get("line_end"),
        "issue_header": match.group("header") if match else "",
        "issue_content": match.group("content") if match else finding["body"],
    }
    if finding.get("reply"):
        entry["reply"] = finding["reply"]
    return entry


def render_previous_findings(
    state: Mapping[str, Any] | None,
    max_chars: int,
    dismissed: Iterable[Mapping[str, Any]] = (),
) -> str:
    """Return the stored findings as a JSON block for the /review prompt, empty when none fit.

    Active findings come first, then dismissed ones (inline threads a human resolved without a fix, given as
    findings with an optional `reply`), then resolved ones, each newest first. A dismissed finding replaces
    the stored finding with the same id, and neither is rendered when the dismissed entry does not fit.
    Each finding is split back into the `issue_header` and `issue_content` the model emitted, so it can
    repeat a still-valid finding verbatim and keep its identity across runs. The block stays within
    `max_chars` (0 disables it).
    """
    if max_chars <= 0:
        return ""
    dismissed_by_id = {}
    for finding in dismissed:
        normalized = normalize_finding(finding)
        if normalized is not None:
            normalized["state"] = "DISMISSED"
            if finding.get("reply"):
                normalized["reply"] = finding["reply"]
            dismissed_by_id.setdefault(normalized["finding_id"], normalized)
    findings = [finding for finding in (state or {}).get("findings", [])
                if finding.get("finding_id") not in dismissed_by_id]
    active = [finding for finding in findings if finding.get("state") == "ACTIVE"]
    active.sort(key=lambda finding: str(finding.get("last_seen") or ""), reverse=True)
    resolved = [finding for finding in findings if finding.get("state") in ("RESOLVED", _STATE_ADDRESSED)]
    resolved.sort(
        key=lambda finding: str(finding.get("resolved_at") or finding.get("addressed_at") or ""),
        reverse=True,
    )
    entries = []
    context_chars = 2  # JSON array brackets.
    for finding in active + list(dismissed_by_id.values()) + resolved:
        entry = _previous_finding_entry(finding)
        entry_chars = len(json.dumps([entry], ensure_ascii=False, indent=2)) - 2
        if context_chars + entry_chars <= max_chars:
            entries.append(entry)
            context_chars += entry_chars
    return json.dumps(entries, ensure_ascii=False, indent=2) if entries else ""


_RESOLVED_SECTION_MAX_ITEMS = 10


def _render_resolved_section(
    state: Mapping[str, Any],
    max_items: int | None = _RESOLVED_SECTION_MAX_ITEMS,
    extra_findings: Iterable[Mapping[str, Any]] = (),
) -> str:
    """Collapsed "Resolved findings" block for the review comment.

    ``extra_findings`` are normalized finding dicts from outside the state
    store (e.g. DISMISSED inline threads); ids already present are skipped.
    The list is capped at ``max_items`` (None = no cap) with a "+N more" tail.
    """
    resolved = [
        finding for finding in state.get("findings", [])
        if finding.get("state") in ("RESOLVED", _STATE_ADDRESSED)
    ]
    seen = {finding.get("finding_id") for finding in resolved}
    for finding in extra_findings or []:
        if not isinstance(finding, Mapping):
            continue
        if not finding.get("path") or not finding.get("body"):
            continue
        finding_id = finding.get("finding_id")
        if finding_id and finding_id in seen:
            continue
        resolved.append(finding)
        if finding_id:
            seen.add(finding_id)
    if not resolved:
        return ""
    resolved.sort(
        key=lambda finding: (
            str(finding.get("resolved_at") or finding.get("addressed_at") or ""),
            str(finding.get("finding_id") or ""),
        ),
        reverse=True,
    )
    shown = resolved if max_items is None else resolved[:max(0, int(max_items))]
    lines = [
        "<details>",
        "<summary>✅ Resolved findings</summary>",
        "",
    ]
    for finding in shown:
        location = finding["path"]
        if finding.get("line_start"):
            location += f":{finding['line_start']}"
            if finding.get("line_end") and finding["line_end"] != finding["line_start"]:
                location += f"-{finding['line_end']}"
        lines.extend([f"### {location}", "", finding["body"], ""])
        if finding.get("state") == _STATE_ADDRESSED:
            lines.extend(["<sub>_Likely addressed — later commits touched this code._</sub>", ""])
    overflow = len(resolved) - len(shown)
    if overflow > 0:
        lines.append(f"_…and {overflow} more resolved finding{'s' if overflow != 1 else ''}._")
        lines.append("")
    lines.extend(["</details>", ""])
    return "\n".join(lines).rstrip()


def append_review_state(
    review_body: str,
    state: Mapping[str, Any],
    max_chars: int | None = None,
    include_resolved: bool = True,
    extra_resolved: Iterable[Mapping[str, Any]] = (),
) -> str:
    """Append the resolved section and hidden marker within an optional limit.

    The optional limit is reserved for the complete hidden marker.
    ``include_resolved=False`` suppresses only the visible resolved-findings
    section (the state marker is still appended); ``extra_resolved`` merges
    additional resolved/dismissed findings into that section.
    """
    raw_body = review_body or ""
    namespace_count = raw_body.count(_STATE_MARKER_NAMESPACE)
    if namespace_count == 1:
        body = _STATE_MARKER_RE.sub("", raw_body).rstrip()
        if _STATE_MARKER_NAMESPACE in body:
            body = body.split(_STATE_MARKER_NAMESPACE, 1)[0].rstrip()
    elif namespace_count > 1:
        body = raw_body.split(_STATE_MARKER_NAMESPACE, 1)[0].rstrip()
    else:
        body = raw_body.rstrip()
    resolved_section = (
        _render_resolved_section(state, extra_findings=extra_resolved)
        if include_resolved else ""
    )
    human_body = "\n\n".join(
        section
        for section in (body, resolved_section)
        if section
    )
    marker = serialize_review_state(state)
    if max_chars is not None:
        if not isinstance(max_chars, int) or max_chars < len(marker) + 1:
            raise ValueError(
                "Comment limit is too small for the persistent "
                "review state marker"
            )
        human_budget = max_chars - len(marker) - 3
        if len(human_body) > human_budget:
            if human_budget <= 0:
                human_body = ""
            elif human_budget < 3:
                human_body = human_body[:human_budget]
            else:
                human_body = human_body[: human_budget - 3] + "..."
    sections = [section for section in (human_body, marker) if section]
    return "\n\n".join(sections).rstrip() + "\n"
