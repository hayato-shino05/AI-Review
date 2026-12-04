"""Helpers for the dashboard settings override file.

``repo_memory/dashboard_overrides.toml`` is a last-precedence user override
layer applied on top of the merged Dynaconf settings at process start (see
``pr_agent.config_loader``) and re-applied live by
``POST /api/dashboard/settings``. It only ever contains whitelisted,
non-secret keys; secret-shaped field names are rejected both at the API
boundary and here at merge time (defense in depth).

This module is deliberately dependency-light (stdlib only, plus a lazy
``repo_memory_root`` import) so ``config_loader`` can use it without import
cycles.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path

OVERRIDE_FILENAME = "dashboard_overrides.toml"
MAX_OVERRIDE_SIZE_BYTES = 64 * 1024

# Field names that look like credentials are never allowed in the override
# file. The pattern matches delimited segments so count-style settings such
# as ``max_output_tokens`` (``_tokens`` plural) and ``inline_key_issues``
# (``key`` not at a credential position) still pass, while ``key``,
# ``api_key``, ``private_key``, ``user_token``, ``webhook_secret``,
# ``client_secret``, ``credentials`` etc. are rejected.
_SECRET_FIELD_RE = re.compile(
    r"(^|[_.\-])(secrets?|passwords?|passwd|credentials?|private|apikey)"
    r"([_.\-]|$)"
    r"|(^|[_.\-])keys?$"
    # Singular ``token`` only: plural ``*_tokens`` names are token-count
    # settings (max_output_tokens etc.), not credentials.
    r"|(^|[_.\-])token([_.\-]|$)",
    re.IGNORECASE,
)


def is_secret_field_name(name: str) -> bool:
    """Return True when ``name`` looks like a credential/secret field."""
    return bool(_SECRET_FIELD_RE.search(str(name)))


def overrides_path() -> Path:
    """Return ``<repo_memory>/dashboard_overrides.toml``.

    Resolution delegates to ``pr_agent.algo.repo_memory.repo_memory_root``
    (env override -> repo-relative -> legacy paths) so the override file
    lives next to the other runtime state. Imported lazily to keep this
    module importable before ``pr_agent.algo`` is initialized.
    """
    from pr_agent.algo.repo_memory import repo_memory_root

    return repo_memory_root() / OVERRIDE_FILENAME


def load_override_file(path: Path | None = None) -> dict:
    """Parse the override TOML tolerantly.

    Returns ``{section: {field: value}}``. A missing file, oversized file,
    malformed TOML, or non-table content yields ``{}`` — callers treat the
    override layer as best-effort and never crash config loading on it.
    """
    path = Path(path) if path is not None else overrides_path()
    try:
        if not path.is_file():
            return {}
        if path.stat().st_size > MAX_OVERRIDE_SIZE_BYTES:
            return {}
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        section: fields
        for section, fields in data.items()
        if isinstance(fields, dict)
    }


def _is_writable_value(value) -> bool:
    # TOML has no null, so None is not representable.
    if isinstance(value, (str, int, float, bool)):
        return True
    if isinstance(value, (list, tuple)):
        return all(isinstance(v, (str, int, float, bool)) for v in value)
    return False


def _toml_literal(value) -> str:
    """Serialize a scalar or flat list of scalars as a TOML literal."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        # JSON string escaping is a subset of TOML basic-string escaping.
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_literal(v) for v in value) + "]"
    raise ValueError(f"value of type {type(value).__name__} is not TOML-writable")


def write_override_file(overrides: dict, path: Path | None = None) -> Path:
    """Atomically write ``overrides`` as TOML with 0600 permissions.

    Writes go to a temp file in the same directory followed by ``os.replace``
    so a crash mid-write cannot leave a truncated override file.
    """
    path = Path(path) if path is not None else overrides_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    # Never persist secret-shaped names or non-scalar values even if a caller
    # hands us a dirty dict (e.g. re-writing a hand-edited file).
    clean = {}
    for section, fields in (overrides or {}).items():
        if not isinstance(fields, dict) or is_secret_field_name(section):
            continue
        kept = {}
        for k, v in fields.items():
            if is_secret_field_name(k) or not _is_writable_value(v):
                continue
            kept[k] = v
        if kept:
            clean[section] = kept

    lines = [
        "# Dashboard settings overrides — written by POST /api/dashboard/settings.",
        "# Applied as the last-precedence layer over pr_agent/settings/*.toml.",
        "# Secret-shaped keys are rejected at both the API and the loader.",
        "",
    ]
    for section in sorted(clean):
        fields = clean[section]
        if not fields:
            continue
        lines.append(f"[{section}]")
        for key in sorted(fields):
            lines.append(f"{key} = {_toml_literal(fields[key])}")
        lines.append("")

    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path


def merge_override_into_settings(settings_obj, overrides: dict) -> list[str]:
    """Merge ``{section: {field: value}}`` into a Dynaconf-like settings object.

    ``settings_obj.set(section, dict)`` replaces the whole section, so each
    section is first read and merged field-wise — the same contract
    ``custom_merge_loader`` relies on. Secret-shaped section or field names
    are skipped (returns the list of rejected names). Returns rejected names.
    """
    rejected = []
    for section, fields in (overrides or {}).items():
        if not isinstance(fields, dict) or not fields:
            continue
        if is_secret_field_name(section):
            rejected.append(str(section))
            continue
        current = settings_obj.get(section)
        merged = dict(current) if current else {}
        for field, value in fields.items():
            if is_secret_field_name(field):
                rejected.append(f"{section}.{field}")
                continue
            if isinstance(value, dict) and isinstance(merged.get(field), dict):
                sub = dict(merged[field])
                sub.update(value)
                merged[field] = sub
            else:
                merged[field] = value
        settings_obj.set(section, merged)
    return rejected
