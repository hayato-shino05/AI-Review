"""Review fingerprint and the skip-unchanged gate (port of owlet-lens ADR-0015).

Every push — including a merge-from-target commit that leaves the PR's own
diff untouched — otherwise triggers a full LLM review: wasted spend and
nondeterministic new findings on unchanged code. The fingerprint hashes only
what a review pass's outcome depends on:

- per changed file: path, previous path (renames), and the *content* of added
  and removed lines, in order. Hunk headers (``@@``) and context lines are
  dropped on purpose: a merge from the target branch shifts both without
  changing what the PR itself changed (same approach as owlet-lens
  ``review-fingerprint.js`` ``normalizePatch``).
- a caller-supplied mapping of review-relevant, non-secret config bits
  (model choice, prompt-affecting flags). Secret-looking keys are stripped
  recursively so a rotated token does not force a review.

Traced-import / surrounding-file context is deliberately left out: hashing it
would stop the skip firing in exactly the merge-from-target case it exists for.

Persistence: the fingerprint rides inside the existing hidden review-state
marker as ``state["review_fingerprint"]`` — an additive schema-v1 field.
Markers written before this field existed simply have no fingerprint, which
``should_skip_review`` treats as "unknown -> review", never "skip".
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

FINGERPRINT_VERSION = 1
FINGERPRINT_HEX_LENGTH = 32
_STATE_FINGERPRINT_KEY = "review_fingerprint"

# Real hunk headers look like "@@ -12,4 +12,7 @@"; requiring the "-<digit>"
# keeps a stray context/content line starting with "@@" from opening a hunk.
_HUNK_HEADER_RE = re.compile(r"^@@ -\d")
# Full ``@@ -a,b +c,d @@`` header; captures the head-side start and count.
_HUNK_RANGE_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
# Bound the ranges one patch can contribute; a pathological hunk count must
# not turn addressed-detection into unbounded work.
_MAX_PATCH_LINE_RANGES = 4096
_FILE_HEADER_RE = re.compile(
    r"^(diff --git |index |new file mode|deleted file mode|old mode|new mode|"
    r"similarity index|dissimilarity index|rename from|rename to|copy from|"
    r"copy to|--- |\+\+\+ |Binary files )"
)
# Key names that must never influence the fingerprint: a rotated credential
# should not by itself force a fresh review.
_SECRET_KEY_RE = re.compile(
    r"secret|token|passw|api[_-]?key|credential|private[_-]?key|auth", re.IGNORECASE
)


def _normalize_patch(patch: str) -> tuple[list[str], list[str], bool]:
    """Split a unified-diff patch into (added, removed) content lines.

    Only lines inside hunks count; hunk headers and context lines are skipped.
    Everything before the first ``@@`` is file header and is ignored, so a
    removed line that happens to start with ``--`` is still counted after it.
    The third return value reports whether any hunk was seen; callers use it
    to fall back for hunks-less patch bodies.
    """
    added: list[str] = []
    removed: list[str] = []
    in_hunk = False
    saw_hunk = False
    for line in str(patch or "").split("\n"):
        if _HUNK_HEADER_RE.match(line):
            in_hunk = True
            saw_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            added.append(line[1:])
        elif line.startswith("-"):
            removed.append(line[1:])
    return added, removed, saw_hunk


def _patch_entry_lines(patch: str) -> tuple[list[str], list[str]]:
    """(added, removed) for a patch, with a hunks-less fallback.

    Some providers hand over patch bodies without ``@@`` markers (truncated or
    non-unified payloads). Rather than hashing nothing and making the file
    invisible to the fingerprint, the whole body minus git file headers is
    treated as removed+added content — still deterministic, still content-only.
    """
    added, removed, saw_hunk = _normalize_patch(patch)
    if saw_hunk or not str(patch or "").strip():
        return added, removed
    body_lines = [
        line for line in str(patch).split("\n")
        if line.strip() and not _FILE_HEADER_RE.match(line)
    ]
    return body_lines, []


def parse_patch_new_line_ranges(patch: str) -> list[tuple[int, int]]:
    """Head-side (``+``) line ranges a unified-diff patch touches, inclusive.

    Each ``+start,count`` hunk header contributes ``(start, start+count-1)``;
    a pure-deletion hunk (``count`` 0, or the position-only ``+c`` form)
    collapses to the single line the deletion sits at so findings anchored
    there still intersect. Returns ``[]`` when the patch has no hunks —
    callers treat that as "no line data", never as "nothing changed".
    """
    ranges: list[tuple[int, int]] = []
    for line in str(patch or "").split("\n"):
        if len(ranges) >= _MAX_PATCH_LINE_RANGES:
            break
        match = _HUNK_RANGE_RE.match(line)
        if match is None:
            continue
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        if count <= 0:
            # Deletion-only hunk: ``+c,0`` means "after head line c".
            anchor = max(1, start)
            ranges.append((anchor, anchor))
        else:
            ranges.append((max(1, start), start + count - 1))
    return ranges


def _file_field(file: Any, *names: str) -> str:
    for name in names:
        if isinstance(file, Mapping):
            value = file.get(name)
        else:
            value = getattr(file, name, None)
        if value:
            return str(value)
    return ""


def _diff_entry(file: Any) -> dict[str, Any]:
    """One fingerprint input: accepts FilePatchInfo-like objects or mappings."""
    path = _file_field(file, "filename", "path", "head_file") or "<unknown>"
    old_path = _file_field(file, "old_filename", "old_path", "oldPath", "base_file")
    patch = _file_field(file, "patch")
    added, removed = _patch_entry_lines(patch)
    entry: dict[str, Any] = {"path": path, "added": added, "removed": removed}
    if old_path and old_path != path:
        entry["old_path"] = old_path
    return entry


def _strip_secret_keys(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _strip_secret_keys(val)
            for key, val in value.items()
            if not _SECRET_KEY_RE.search(str(key))
        }
    if isinstance(value, (list, tuple)):
        return [_strip_secret_keys(item) for item in value]
    return value


def compute_review_fingerprint(
    diffs: Iterable[Any],
    config: Mapping[str, Any] | None = None,
) -> str:
    """SHA-256 (32 hex chars) over the PR's own added/removed lines + safe config.

    ``diffs`` accepts ``FilePatchInfo`` objects (``filename``/``patch``/
    ``old_filename`` attributes) or plain mappings with the same keys. Pass the
    *raw* provider diff files — not the token-budget-rendered prompt diff — so
    line-number decoration and extra context lines cannot perturb the hash.
    ``config`` is an optional mapping of review-relevant settings; secret-looking
    keys are dropped recursively before hashing.
    """
    files = [_diff_entry(file) for file in (diffs or [])]
    files.sort(key=lambda entry: entry["path"])
    payload = {
        "v": FINGERPRINT_VERSION,
        "files": files,
        "config": _strip_secret_keys(dict(config or {})),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:FINGERPRINT_HEX_LENGTH]


def should_skip_review(
    previous_fingerprint: str | None,
    new_fingerprint: str | None,
    is_manual_run: bool = False,
) -> bool:
    """True only when a stored fingerprint provably matches the new one.

    Conservative by construction: manual runs never skip, and any missing or
    empty fingerprint on either side means "unknown -> review".
    """
    if is_manual_run:
        return False
    if not previous_fingerprint or not new_fingerprint:
        return False
    return previous_fingerprint == new_fingerprint


def state_review_fingerprint(state: Mapping[str, Any] | None) -> str | None:
    """Read the fingerprint persisted in a review-state marker, or None."""
    if not isinstance(state, Mapping):
        return None
    value = state.get(_STATE_FINGERPRINT_KEY)
    return value if isinstance(value, str) and value else None


# Config keys that change what a review pass produces. Anything credential- or
# endpoint-shaped is deliberately absent; _strip_secret_keys is the second
# line of defence for keys added here later.
_CONFIG_FIELD_KEYS = {
    "config": (
        "model", "model_weak", "fallback_models", "enable_ai_metadata",
        "patch_extra_lines_before", "patch_extra_lines_after",
    ),
    "pr_reviewer": (
        "num_max_findings", "enable_large_pr_chunking",
        "persistent_comment", "persistent_finding_state",
    ),
}


def default_config_fields(settings: Any) -> dict[str, Any]:
    """Best-effort extraction of review-relevant, non-secret config for the fingerprint.

    ``settings`` is the loaded settings object (``get_settings()``). Missing
    sections or keys are skipped; the result is safe to pass as ``config`` to
    :func:`compute_review_fingerprint`.
    """
    fields: dict[str, Any] = {}
    for section_name, keys in _CONFIG_FIELD_KEYS.items():
        section = getattr(settings, section_name, None)
        if section is None and isinstance(settings, Mapping):
            section = settings.get(section_name)
        if section is None:
            continue
        for key in keys:
            try:
                value = section.get(key) if hasattr(section, "get") else getattr(section, key, None)
            except Exception:
                continue
            if value is None:
                continue
            fields[f"{section_name}.{key}"] = value
    return fields
