"""Static-analysis triage for PR reviews (standalone, opt-in, fail-open).

WHY
===
LLM reviewers produce style-nit false positives that configured linters already
cover (unused imports, undefined names, trailing whitespace, etc.).  The
industry pattern this module implements is: run configured linters on the
changed files *before/parallel to* the LLM, inject the results into the prompt
as "already-covered" context, and auto-suppress LLM findings that merely
restate linter output.

OWNERSHIP / INTEGRATION CONTRACT
================================
This module is NEW and intentionally has NO integration edits.  The deferred
integration point is ``pr_agent/tools/pr_reviewer.py``:

1. In ``PRReviewer.run`` / wherever ``self.patches_diff`` is built, call::

       from pr_agent.algo.static_triage import triage_changed_files, \
           StaticTriageConfig, format_for_prompt

       self._static_triage_result = triage_changed_files(
           self.git_provider.get_diff_files(), StaticTriageConfig.from_env())
       self.vars["static_analysis_findings"] = format_for_prompt(
           self._static_triage_result)

   ``get_diff_files()`` returns ``list[FilePatchInfo]`` (see
   ``pr_agent/algo/types.py``): ``filename``, ``head_file`` (new content,
   may be truncated when ``head_file_is_complete`` is False), ``base_file``,
   ``patch``, ``language``.  Plain dicts or any duck-typed object with
   ``filename``/``path`` + one of ``head_file``/``content``/``new_file``/
   ``file_content`` are also accepted.

2. Add ``{{static_analysis_findings}}`` (or reuse an existing placeholder in
   ``pr_agent/settings/review_prompt_pr_reviewer.txt``-style templates) to the
   review prompt template so the formatted block reaches the model.

3. After the LLM returns structured findings (``key_issues_to_review``),
   filter/suppress before publishing::

       suppressed = [f for f in findings
                     if match_llm_finding(f, triage_result.findings)]

   Only *high-confidence* matches are suppressed; everything ambiguous is
   kept (fail-open toward reporting).

FAIL-OPEN GUARANTEES
====================
* ``SHINO_STATIC_TRIAGE`` defaults to ``off`` — zero behaviour change unless
  explicitly enabled.
* Any linter missing, crashing, timing out, or emitting unparseable output
  contributes a warning string to ``TriageResult.warnings`` and is skipped;
  ``triage_changed_files`` itself NEVER raises for linter problems.
* ``triage_changed_files`` only raises for programmer error (bad config
  object); wrap the call site in try/except anyway.
* Files with no complete content are skipped and recorded in
  ``TriageResult.skipped_files`` — linters only ever run on real, complete
  files written to a private temp dir.

ENVIRONMENT
===========
SHINO_STATIC_TRIAGE            off|on        default "off"
SHINO_STATIC_TRIAGE_TOOLS       comma list   default "auto" (all detected)
                                 e.g. "ruff,bandit,eslint"
SHINO_STATIC_TRIAGE_TIMEOUT     float sec     default 30  (per file per linter)
SHINO_STATIC_TRIAGE_BUDGET      float sec     default 120 (total wall clock)
SHINO_STATIC_TRIAGE_MAX_FILES   int           default 50
SHINO_STATIC_TRIAGE_MAX_FINDINGS int          default 200 (global cap)
SHINO_STATIC_TRIAGE_PROMPT_CHARS int          default 4000 (prompt block cap)
SHINO_STATIC_TRIAGE_LINE_TOLERANCE int        default 3
SHINO_STATIC_TRIAGE_OVERLAP     float 0..1    default 0.5 (token overlap)
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Optional

try:  # pragma: no cover - trivial fallback
    from pr_agent.log import get_logger as _plog
    log = _plog()
except Exception:  # standalone use outside the repo package
    log = logging.getLogger("static_triage")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

_SEVERITY_ORDER = {"error": 3, "high": 3, "warning": 2, "medium": 2,
                   "info": 1, "low": 1, "note": 1}


@dataclass
class StaticFinding:
    """One normalized linter finding."""

    path: str            # repo-relative posix path
    line: int            # 1-based; 0 when unknown
    column: int          # 1-based; 0 when unknown
    severity: str        # normalized: error|warning|info
    rule_id: str         # linter rule/code id, may be ""
    message: str         # human-readable message
    source_tool: str     # e.g. "ruff", "bandit", "fake-linter"

    def one_line(self) -> str:
        loc = f"{self.path}:{self.line}:{self.column}" if self.line else self.path
        rule = f"{self.source_tool}/{self.rule_id}" if self.rule_id else self.source_tool
        return f"{loc} [{self.severity}] ({rule}) {self.message}"


@dataclass
class TriageResult:
    """Outcome of ``triage_changed_files``.  Always safe to inspect."""

    enabled: bool = False
    findings: list[StaticFinding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tools_available: list[str] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    files_linted: int = 0
    skipped_files: list[str] = field(default_factory=list)
    truncated: bool = False       # max_findings cap hit
    budget_exhausted: bool = False
    elapsed_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.enabled


@dataclass
class StaticTriageConfig:
    enabled: bool = False
    tools: Optional[list[str]] = None        # None/[] -> auto-detect all
    timeout_per_file_s: float = 30.0
    total_budget_s: float = 120.0
    max_files: int = 50
    max_findings: int = 200
    prompt_max_chars: int = 4000
    line_tolerance: int = 3
    token_overlap: float = 0.5
    workdir: Optional[str] = None            # repo root for relative paths

    # ------------------------------------------------------------------ env
    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "StaticTriageConfig":
        env = os.environ if env is None else env

        def _bool(name: str, default: bool) -> bool:
            v = env.get(name, "").strip().lower()
            if not v:
                return default
            return v in ("1", "on", "true", "yes", "enabled")

        def _float(name: str, default: float) -> float:
            try:
                return float(env.get(name, "") or default)
            except ValueError:
                return default

        def _int(name: str, default: int) -> int:
            try:
                return int(float(env.get(name, "") or default))
            except ValueError:
                return default

        raw_tools = env.get("SHINO_STATIC_TRIAGE_TOOLS", "").strip()
        tools = None
        if raw_tools and raw_tools.lower() not in ("auto", "all", "*"):
            tools = [t.strip() for t in raw_tools.split(",") if t.strip()]

        return cls(
            enabled=_bool("SHINO_STATIC_TRIAGE", False),
            tools=tools,
            timeout_per_file_s=_float("SHINO_STATIC_TRIAGE_TIMEOUT", 30.0),
            total_budget_s=_float("SHINO_STATIC_TRIAGE_BUDGET", 120.0),
            max_files=_int("SHINO_STATIC_TRIAGE_MAX_FILES", 50),
            max_findings=_int("SHINO_STATIC_TRIAGE_MAX_FINDINGS", 200),
            prompt_max_chars=_int("SHINO_STATIC_TRIAGE_PROMPT_CHARS", 4000),
            line_tolerance=_int("SHINO_STATIC_TRIAGE_LINE_TOLERANCE", 3),
            token_overlap=_float("SHINO_STATIC_TRIAGE_OVERLAP", 0.5),
        )


# ---------------------------------------------------------------------------
# Linter registry
# ---------------------------------------------------------------------------

# Extensions each built-in tool can handle (lowercase, no dot).
_TOOL_EXTENSIONS: dict[str, set[str]] = {
    "ruff":     {"py", "pyi"},
    "bandit":   {"py"},
    "flake8":   {"py"},
    "pylint":   {"py"},
    "mypy":     {"py", "pyi"},
    "eslint":   {"js", "jsx", "ts", "tsx", "mjs", "cjs"},
    "tsc":      {"ts", "tsx"},
    "semgrep":  set(),          # generic — config decides
    "phpcs":    {"php"},
    "phpstan":  {"php"},
    "shellcheck": {"sh", "bash"},
    "rubocop":  {"rb"},
    "golangci-lint": {"go"},
    "clang-tidy": {"c", "cc", "cpp", "cxx", "h", "hpp"},
    "clang-format": set(),
}


def _resolve_tool_exe(exe: str) -> Optional[str]:
    """Resolve a linter executable: PATH first, then the venv bin dir next to
    ``sys.executable`` (systemd services often run without venv on PATH)."""
    found = shutil.which(exe)
    if found:
        return found
    # Do NOT .resolve() sys.executable: venv pythons are symlinks to the system
    # interpreter, and resolving would point at /usr/bin instead of venv/bin.
    sibling = Path(sys.executable).absolute().parent / exe
    if sibling.exists():
        return str(sibling)
    return None


def _detect_tools(requested: Optional[Iterable[str]] = None) -> list[str]:
    """Return names of linters available on PATH.  ``requested`` narrows the
    set; unknown names are kept (they may be user-provided scripts that
    emit the generic JSON format). ``None`` means auto-detect all; an empty
    iterable means "no tools" (an explicit repo-config disable)."""
    if requested is not None:
        candidates = list(requested)
    else:
        candidates = sorted(_TOOL_EXTENSIONS)
    found = []
    for name in candidates:
        # Accept "python -m ruff" style entries too.
        exe = name.split()[0]
        if _resolve_tool_exe(exe):
            found.append(name)
    return found


def _tool_base_name(name: str) -> str:
    """First token of a tool request, lowercased (``"python -m ruff"`` -> ``ruff``)."""
    return str(name or "").split()[0].lower() if str(name or "").split() else ""


def enabled_tools_override(repo_cfg: Optional[Mapping[str, Any]]) -> Optional[set]:
    """Per-repo ``tools`` toggles -> the set of tool names to request, or None.

    ``.shino-review.json`` ``tools`` is a ``{name: bool}`` map consumed by
    ``PRReviewer._static_triage_config``: ``false`` disables that tool for the
    repo, ``true`` explicitly enables it (a no-op under auto-detection unless
    it is a custom tool). The base set is every built-in tool — matching the
    auto-detect default — minus disabled names, plus explicitly enabled custom
    names. Returns ``None`` when the repo config has no usable ``tools`` key,
    which leaves env/default selection untouched. An empty set is meaningful:
    the repo disabled every tool.
    """
    tools = (repo_cfg or {}).get("tools")
    if not isinstance(tools, Mapping) or not tools:
        return None
    disabled: set[str] = set()
    enabled_names: list[str] = []
    for raw, value in tools.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        name = " ".join(raw.split())
        if value is True:
            enabled_names.append(name)
        elif value is False:
            disabled.add(_tool_base_name(name))
    enabled = {name for name in _TOOL_EXTENSIONS
               if _tool_base_name(name) not in disabled}
    for name in enabled_names:
        if _tool_base_name(name) not in disabled:
            enabled.add(name)
    return enabled


def _argv_for(tool: str, target: Path) -> list[str]:
    """Build the command line for one tool on one file, with argv[0] resolved
    to an absolute path so the subprocess works when venv/bin is not on PATH."""
    argv = _argv_for_unresolved(tool, target)
    resolved = _resolve_tool_exe(argv[0])
    if resolved:
        argv[0] = resolved
    return argv


def _argv_for_unresolved(tool: str, target: Path) -> list[str]:
    t = tool.strip()
    if t == "ruff":
        return ["ruff", "check", "--output-format=json", "--no-cache", str(target)]
    if t == "flake8":
        return ["flake8", "--format=json", str(target)]
    if t == "bandit":
        return ["bandit", "-f", "json", "-q", str(target)]
    if t == "pylint":
        return ["pylint", "--output-format=json", str(target)]
    if t == "mypy":
        return ["mypy", "--output=json", str(target)]
    if t == "eslint":
        return ["eslint", "-f", "json", str(target)]
    if t == "semgrep":
        return ["semgrep", "--json", "--quiet", "--no-git-ignore", str(target)]
    if t == "phpcs":
        return ["phpcs", "--report=json", str(target)]
    if t == "phpstan":
        return ["phpstan", "analyse", "--error-format=json", str(target)]
    if t == "shellcheck":
        return ["shellcheck", "-f", "json", str(target)]
    if t == "rubocop":
        return ["rubocop", "--format", "json", str(target)]
    if t == "golangci-lint":
        return ["golangci-lint", "run", "--out-format=json", str(target)]
    if t == "clang-tidy":
        return ["clang-tidy", str(target)]
    if t == "clang-format":
        return ["clang-format", "--dry-run", "--Werror", str(target)]
    # Unknown/custom tool: pass the file as the sole positional argument and
    # expect JSON on stdout (array or {"findings": [...]} or JSON-lines).
    return t.split() + [str(target)]


def _norm_severity(raw: Any) -> str:
    s = str(raw or "warning").strip().lower()
    if s in _SEVERITY_ORDER and _SEVERITY_ORDER[s] >= 3:
        return "error"
    if s in _SEVERITY_ORDER and _SEVERITY_ORDER[s] == 2:
        return "warning"
    # treat anything else as info-level
    return "info"


def _as_int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Output parsers — each takes (stdout_text, repo_rel_path) -> list[StaticFinding]
# ---------------------------------------------------------------------------

def _parse_generic_json(text: str, path: str, tool: str) -> list[StaticFinding]:
    """Parse JSON array / {"findings":[...]} / JSON-lines of finding dicts.

    Accepted keys (any subset): path, file, line, column/col, severity,
    rule_id/rule/code/check_id, message/msg/body/description.
    """
    findings: list[StaticFinding] = []
    if not text or not text.strip():
        return findings

    def _emit(obj: Mapping[str, Any]) -> None:
        msg = (obj.get("message") or obj.get("msg") or obj.get("body")
               or obj.get("description") or "")
        findings.append(StaticFinding(
            path=str(obj.get("path") or obj.get("file") or path),
            line=_as_int(obj.get("line") or obj.get("row") or obj.get("start_line")),
            column=_as_int(obj.get("column") or obj.get("col") or obj.get("start_column")),
            severity=_norm_severity(obj.get("severity") or obj.get("level")),
            rule_id=str(obj.get("rule_id") or obj.get("rule") or obj.get("code")
                        or obj.get("check_id") or ""),
            message=str(msg)[:500],
            source_tool=tool,
        ))

    stripped = text.strip()
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, list):
        for obj in data:
            if isinstance(obj, Mapping):
                _emit(obj)
        return findings
    if isinstance(data, dict):
        # eslint: [{filePath, messages:[...]}]; bandit: {results:[...]};
        # phpcs: {files: {path: {messages:[...]}}}; semgrep: {results:[...]}
        for key in ("findings", "results", "issues", "messages", "diagnostics"):
            if isinstance(data.get(key), list):
                for obj in data[key]:
                    if isinstance(obj, Mapping):
                        _emit(obj)
                return findings
        if isinstance(data.get("files"), dict):          # phpcs
            for fpath, fdata in data["files"].items():
                msgs = (fdata or {}).get("messages") or []
                for m in msgs:
                    if isinstance(m, Mapping):
                        _emit({**m, "path": m.get("file") or fpath})
            return findings
        _emit(data)
        return findings
    # JSON-lines fallback
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, Mapping):
            _emit(obj)
    return findings


def _parse_eslint(text: str, path: str) -> list[StaticFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    findings = []
    for entry in data if isinstance(data, list) else []:
        for m in (entry.get("messages") or []):
            findings.append(StaticFinding(
                path=str(entry.get("filePath") or path),
                line=_as_int(m.get("line")),
                column=_as_int(m.get("column")),
                severity="error" if m.get("severity") == 2 else "warning",
                rule_id=str(m.get("ruleId") or ""),
                message=str(m.get("message") or "")[:500],
                source_tool="eslint",
            ))
    return findings


def _parse_bandit(text: str, path: str) -> list[StaticFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    sev_map = {"HIGH": "error", "MEDIUM": "warning", "LOW": "info"}
    findings = []
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        findings.append(StaticFinding(
            path=str(r.get("filename") or path),
            line=_as_int(r.get("line_number")),
            column=0,
            severity=sev_map.get(str(r.get("issue_severity", "")).upper(), "warning"),
            rule_id=str(r.get("test_id") or ""),
            message=str(r.get("issue_text") or "")[:500],
            source_tool="bandit",
        ))
    return findings


def _parse_semgrep(text: str, path: str) -> list[StaticFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    findings = []
    for r in (data.get("results") or []) if isinstance(data, dict) else []:
        extra = r.get("extra") or {}
        sev = str(extra.get("severity") or "").lower()
        sev = {"error": "error", "warning": "warning", "info": "info"}.get(sev, "warning")
        start = r.get("start") or {}
        findings.append(StaticFinding(
            path=str(r.get("path") or path),
            line=_as_int(start.get("line")),
            column=_as_int(start.get("col")),
            severity=sev,
            rule_id=str(r.get("check_id") or extra.get("metadata", {}).get("id") or ""),
            message=str(extra.get("message") or "")[:500],
            source_tool="semgrep",
        ))
    return findings


def _parse_ruff(text: str, path: str) -> list[StaticFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    findings = []
    for r in data if isinstance(data, list) else []:
        loc = r.get("location") or {}
        findings.append(StaticFinding(
            path=str(r.get("filename") or path),
            line=_as_int(loc.get("row")),
            column=_as_int(loc.get("column")),
            severity="error" if str(r.get("code", "")).startswith(("E", "F")) else "warning",
            rule_id=str(r.get("code") or ""),
            message=str(r.get("message") or "")[:500],
            source_tool="ruff",
        ))
    return findings


def _parse_pylint(text: str, path: str) -> list[StaticFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    findings = []
    for r in data if isinstance(data, list) else []:
        findings.append(StaticFinding(
            path=path,
            line=_as_int(r.get("line")),
            column=0,
            severity="error" if str(r.get("type", "")).lower() in ("error", "fatal") else "warning",
            rule_id=str(r.get("symbol") or r.get("message-id") or ""),
            message=str(r.get("message") or "")[:500],
            source_tool="pylint",
        ))
    return findings


def _parse_phpcs(text: str, path: str) -> list[StaticFinding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    findings = []
    files = data.get("files") if isinstance(data, dict) else None
    for fpath, fdata in (files or {}).items():
        for m in (fdata.get("messages") or []):
            findings.append(StaticFinding(
                path=str(fpath),
                line=_as_int(m.get("line")),
                column=_as_int(m.get("column")),
                severity="error" if m.get("type") == "ERROR" else "warning",
                rule_id=str(m.get("source") or m.get("code") or ""),
                message=str(m.get("message") or "")[:500],
                source_tool="phpcs",
            ))
    return findings


_PARSERS = {
    "ruff": _parse_ruff,
    "eslint": _parse_eslint,
    "bandit": _parse_bandit,
    "semgrep": _parse_semgrep,
    "pylint": _parse_pylint,
    "phpcs": _parse_phpcs,
}


def _parse_output(tool: str, stdout: str, path: str) -> list[StaticFinding]:
    parser = _PARSERS.get(tool.split()[0])
    if parser:
        return parser(stdout, path)
    return _parse_generic_json(stdout, path, tool.split()[0])


# ---------------------------------------------------------------------------
# Changed-file extraction
# ---------------------------------------------------------------------------

def _first(d: Any, *names: str) -> Any:
    """Read the first present attribute/key from an object or mapping."""
    for n in names:
        if isinstance(d, Mapping):
            if n in d and d[n] not in (None, ""):
                return d[n]
        else:
            v = getattr(d, n, None)
            if v not in (None, ""):
                return v
    return None


def _normalize_repo_path(raw: str, workdir: Optional[str]) -> str:
    # strip(): provider/LLM fields are often YAML block scalars with a
    # trailing newline (e.g. relevant_file: | -> "app/x.py\n")
    p = str(raw or "").strip().replace("\\", "/").lstrip("/")
    if workdir:
        wd = str(workdir).replace("\\", "/").rstrip("/") + "/"
        if p.startswith(wd):
            p = p[len(wd):]
    return PurePosixPath(p).as_posix()


def _extract_changed_files(files: Iterable[Any]) -> list[dict]:
    """Normalize FilePatchInfo / dict / duck-typed objects into dicts with
    keys: path, content (full new-file text or None), language, edit_type."""
    out = []
    for f in files or []:
        path = _first(f, "filename", "path", "file", "new_path")
        if not path:
            # bitbucket-style nested path
            nested = _first(f, "path")
            if isinstance(nested, Mapping):
                path = nested.get("toString") or nested.get("path")
        if not path:
            continue
        path = _normalize_repo_path(str(path), None)

        content = _first(f, "head_file", "new_file_content", "content",
                         "new_file", "file_content", "text")
        complete = _first(f, "head_file_is_complete", "is_complete", "complete")
        if complete is None:
            complete = True
        edit_type = _first(f, "edit_type", "status", "change_type")
        et = getattr(edit_type, "name", edit_type)
        language = _first(f, "language", "lang")
        patch = _first(f, "patch", "diff") or ""

        out.append({
            "path": path,
            "content": content if isinstance(content, str) else None,
            "content_complete": bool(complete) and isinstance(content, str),
            "language": str(language) if language else None,
            "edit_type": str(et) if et else None,
            "patch": patch if isinstance(patch, str) else "",
            "raw": f,
        })
    return out


# ---------------------------------------------------------------------------
# Core entry point
# ---------------------------------------------------------------------------

def triage_changed_files(files: Iterable[Any],
                          config: Optional[StaticTriageConfig] = None,
                          ) -> TriageResult:
    """Run configured linters on the changed files of a PR.

    Parameters
    ----------
    files:
        ``list[FilePatchInfo]`` from ``git_provider.get_diff_files()`` or any
        iterable of dicts/objects exposing ``filename``/``path`` plus file
        content (``head_file``, ``content``, ``new_file``, ...).  Files with
        no complete content are skipped (they are still linted if the path
        exists on disk under ``config.workdir``).
    config:
        ``StaticTriageConfig``; defaults to ``StaticTriageConfig.from_env()``.

    Returns
    -------
    ``TriageResult`` — never raises for linter/tool problems (fail-open).
    """
    started = time.monotonic()
    cfg = config or StaticTriageConfig.from_env()
    result = TriageResult(enabled=cfg.enabled)

    if not cfg.enabled:
        result.elapsed_s = time.monotonic() - started
        return result

    deadline = started + max(0.0, cfg.total_budget_s)

    # 1. Detect tools -------------------------------------------------------
    available = _detect_tools(cfg.tools)
    result.tools_available = available
    if not available:
        result.warnings.append("static_triage: no linters found on PATH; skipping")
        result.elapsed_s = time.monotonic() - started
        return result

    # extension -> tool lookup
    def _tools_for(path: str, language: Optional[str]) -> list[str]:
        ext = PurePosixPath(path).suffix.lstrip(".").lower()
        lang = (language or "").lower()
        chosen = []
        for tool in available:
            exts = _TOOL_EXTENSIONS.get(tool.split()[0], set())
            if not exts:                      # generic tool: try everything
                chosen.append(tool)
            elif ext in exts or lang in exts:
                chosen.append(tool)
        return chosen

    # 2. Iterate changed files ----------------------------------------------
    changed = _extract_changed_files(files)
    linted = 0
    findings: list[StaticFinding] = []

    with tempfile.TemporaryDirectory(prefix="shino_triage_") as tmp:
        tmp_root = Path(tmp)
        for entry in changed:
            if linted >= cfg.max_files:
                result.skipped_files.append(entry["path"])
                continue
            if time.monotonic() >= deadline:
                result.budget_exhausted = True
                result.skipped_files.append(entry["path"])
                continue
            if len(findings) >= cfg.max_findings:
                result.truncated = True
                break

            path = entry["path"]
            tools = _tools_for(path, entry["language"])
            if not tools:
                continue

            # Resolve file content: prefer provided content, else on-disk file.
            content = entry["content"] if entry["content_complete"] else None
            target: Optional[Path] = None
            if content is not None:
                # materialize under tmp dir preserving relative path
                target = tmp_root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    target.write_text(content, encoding="utf-8", errors="replace")
                except OSError as e:
                    result.warnings.append(f"{path}: cannot stage file: {e}")
                    result.skipped_files.append(path)
                    continue
            else:
                # fall back to real file on disk (workdir-relative or absolute)
                disk = Path(path)
                if not disk.is_absolute():
                    base = Path(cfg.workdir) if cfg.workdir else Path.cwd()
                    disk = base / path
                if disk.is_file():
                    target = disk
                else:
                    result.skipped_files.append(path)
                    continue

            for tool in tools:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    result.budget_exhausted = True
                    break
                timeout = min(cfg.timeout_per_file_s, remaining)
                argv = _argv_for(tool, target)
                try:
                    proc = subprocess.run(
                        argv,
                        capture_output=True, text=True,
                        timeout=timeout,
                        cwd=str(target.parent),
                    )
                    out = proc.stdout or ""
                    # many linters print findings on stdout; some on stderr
                    if not out.strip() and proc.stderr:
                        out = proc.stderr
                except subprocess.TimeoutExpired:
                    result.warnings.append(
                        f"{path}: tool '{tool}' timed out after {timeout:.1f}s")
                    continue
                except FileNotFoundError:
                    result.warnings.append(f"tool '{tool}' disappeared; skipping")
                    continue
                except Exception as e:  # noqa: BLE001 — fail-open by contract
                    result.warnings.append(f"{path}: tool '{tool}' error: {e}")
                    continue

                try:
                    parsed = _parse_output(tool, out, path)
                except Exception as e:  # noqa: BLE001
                    result.warnings.append(f"{path}: parse error for '{tool}': {e}")
                    parsed = []

                # Keep only findings belonging to this file (some tools report
                # absolute tmp paths; remap them to repo-relative).  NOTE:
                # _normalize_repo_path strips the leading "/", so tmp paths must
                # be compared in normalized (relative) form — comparing against
                # the absolute tmp_root never matches.
                tmp_root_rel = _normalize_repo_path(str(tmp_root), None) + "/"
                target_rel = _normalize_repo_path(str(target), None)
                for f in parsed:
                    f.path = _normalize_repo_path(f.path, None)
                    if f.path.startswith(tmp_root_rel):
                        # staged file under the tmp dir -> repo-relative path
                        f.path = f.path[len(tmp_root_rel):]
                    elif f.path == target_rel or (
                            "/" not in f.path
                            and f.path == PurePosixPath(path).name):
                        # tool reported the staged file by absolute or bare name
                        f.path = path
                findings.extend(parsed)
                if tool.split()[0] not in result.tools_used:
                    result.tools_used.append(tool.split()[0])

            linted += 1
            result.files_linted = linted

        # cap findings
        if len(findings) > cfg.max_findings:
            findings = findings[:cfg.max_findings]
            result.truncated = True

    result.findings = findings
    result.elapsed_s = time.monotonic() - started
    if result.budget_exhausted:
        result.warnings.append("static_triage: total time budget exhausted")
    return result


# ---------------------------------------------------------------------------
# Suppression matcher
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "on", "for", "with", "and", "or", "but", "not", "no",
    "this", "that", "it", "its", "as", "at", "by", "from", "has", "have",
    "had", "do", "does", "did", "will", "would", "can", "could", "should",
    "may", "might", "must", "you", "your", "we", "our", "they", "their",
    "i", "he", "she", "them", "us", "me", "him", "her",
}


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text or "") if t.lower() not in _STOPWORDS}


def _norm_find_path(p: Any) -> str:
    return _normalize_repo_path(str(p or ""), None)


def _find_path(f: Any) -> str:
    # "relevant_file" is the field name used by pr_reviewer key_issues_to_review.
    return _norm_find_path(_first(f, "path", "filename", "file", "filePath",
                                  "relevant_file") or "")


def _find_line(f: Any) -> int:
    v = _first(f, "line", "start_line", "lineno", "row")
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _find_line_end(f: Any) -> int:
    """End line of a ranged finding (pr_reviewer uses ``end_line``); 0 if absent."""
    v = _first(f, "end_line", "line_end", "end")
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _find_message(f: Any) -> str:
    # "issue_content"/"issue_header" are the pr_reviewer finding fields.
    return str(_first(f, "message", "body", "description", "msg", "title",
                      "issue_content", "issue_header") or "")


def _find_rule(f: Any) -> str:
    return str(_first(f, "rule_id", "rule", "code", "check_id", "ruleId") or "")


def _token_overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = a & b
    # containment of the smaller set — robust to verbose LLM phrasing
    return len(inter) / min(len(a), len(b))


def match_llm_finding(llm_finding: Any,
                      triage_findings: Iterable[StaticFinding],
                      config: Optional[StaticTriageConfig] = None,
                      ) -> bool:
    """Decide whether an LLM finding merely restates a linter finding.

    Conservative by design — returns True (suppress) ONLY when ALL of:
      * same repo-relative file path, AND
      * the LLM finding's line RANGE (``start_line``..``end_line``; a single
        ``line`` counts as a point) comes within ``config.line_tolerance``
        (default ±3) of the linter line; if either side lacks a line number we
        require stronger message overlap instead, AND
      * token overlap between (message + rule id) >= ``config.token_overlap``
        (default 0.5, containment metric), OR rule-id agreement with overlap
        >= 0.3, OR — when the lines match — overlap >= 0.3 with at least 3
        shared tokens (catches linter boilerplate like bandit's
        "subprocess call with shell=True identified, security issue" whose
        verbose phrasing dilutes the containment score).

    Ambiguous cases return False → the finding is kept (fail-open toward
    reporting, never toward hiding).
    """
    cfg = config or StaticTriageConfig.from_env()
    llm_path = _find_path(llm_finding)
    if not llm_path:
        return False
    llm_line = _find_line(llm_finding)
    llm_end = _find_line_end(llm_finding)
    if llm_end and (not llm_line or llm_end < llm_line):
        llm_end = llm_line
    llm_text = f"{_find_message(llm_finding)} {_find_rule(llm_finding)}"
    # pr_reviewer findings keep the title in issue_header; fold it in so a
    # terse issue_content still overlaps the linter message.
    llm_header = _first(llm_finding, "issue_header")
    if llm_header:
        llm_text += f" {llm_header}"
    llm_tokens = _tokens(llm_text)
    llm_rule = _find_rule(llm_finding).strip().lower()

    for tf in triage_findings or []:
        tp = _find_path(tf)
        # exact match, or one is a suffix of the other (provider path quirks)
        if not (tp == llm_path or tp.endswith("/" + llm_path)
                or llm_path.endswith("/" + tp)):
            continue

        tf_line = tf.line if isinstance(tf, StaticFinding) else _find_line(tf)
        tf_text = f"{_find_message(tf) if not isinstance(tf, StaticFinding) else tf.message} " \
                  f"{_find_rule(tf) if not isinstance(tf, StaticFinding) else tf.rule_id}"
        tf_tokens = _tokens(tf_text)
        shared = llm_tokens & tf_tokens
        overlap = _token_overlap(llm_tokens, tf_tokens)

        # rule-id agreement is strong evidence even with weak phrasing overlap
        tf_rule = (tf.rule_id if isinstance(tf, StaticFinding) else _find_rule(tf)).strip().lower()
        rule_hit = bool(llm_rule and tf_rule and (llm_rule == tf_rule
                                                  or llm_rule in tf_rule
                                                  or tf_rule in llm_rule))

        if llm_line and tf_line:
            # interval match: the linter line must fall within the LLM
            # finding's [start_line, end_line] range ± tolerance (a point
            # range reduces to the old ±tolerance check)
            lo = llm_line - cfg.line_tolerance
            hi = (llm_end or llm_line) + cfg.line_tolerance
            if tf_line < lo or tf_line > hi:
                continue
            if overlap >= cfg.token_overlap or (rule_hit and overlap >= 0.3):
                return True
            # Boilerplate-heavy linter messages (e.g. bandit) dilute the
            # containment score; accept a weaker overlap only when the lines
            # match AND at least 3 tokens are shared, one of them specific
            # (>=5 chars) so generic words cannot carry the match alone.
            if (overlap >= 0.3 and len(shared) >= 3
                    and any(len(t) >= 5 for t in shared)):
                return True
        else:
            # line unknown: demand high confidence
            if overlap >= max(cfg.token_overlap, 0.7) or (rule_hit and overlap >= 0.5):
                return True
    return False


# ---------------------------------------------------------------------------
# Prompt formatter
# ---------------------------------------------------------------------------

_OPEN = "<STATIC_ANALYSIS_FINDINGS>"
_CLOSE = "</STATIC_ANALYSIS_FINDINGS>"


def _sanitize_for_delimiter(text: str) -> str:
    """Remove delimiter-like tokens so linter messages can't break out of the
    prompt block."""
    t = str(text)
    for tok in (_OPEN, _CLOSE, "<STATIC_ANALYSIS_FINDINGS>", "</STATIC_ANALYSIS_FINDINGS>"):
        t = t.replace(tok, "")
    # also neutralize any stray angle-bracket tag resembling our delimiters
    t = re.sub(r"</?STATIC_ANALYSIS_FINDINGS[^>]*>", "", t, flags=re.IGNORECASE)
    return t


def format_for_prompt(result: TriageResult,
                      max_chars: Optional[int] = None) -> str:
    """Render a compact 'already-covered' block for prompt injection.

    Returns "" when the feature is disabled or produced no findings, so the
    caller can inject unconditionally.  Output is delimiter-safe and capped
    at ``max_chars`` (default from config.prompt_max_chars).
    """
    if result is None or not result.enabled or not result.findings:
        return ""
    cap = max_chars if max_chars is not None else 4000

    lines = [
        _OPEN,
        "The following issues in the changed files were ALREADY DETECTED by "
        "static analysis tools. Do NOT repeat them as new findings; only "
        "report problems not covered below.",
        "",
    ]
    # sort: errors first, then by path/line for determinism
    ordered = sorted(result.findings,
                     key=lambda f: (-_SEVERITY_ORDER.get(f.severity, 0),
                                    f.path, f.line))
    for f in ordered:
        lines.append(_sanitize_for_delimiter(f.one_line()))
    lines.append(_CLOSE)

    text = "\n".join(lines)
    if len(text) <= cap:
        return text

    # truncate on a line boundary, keep closing delimiter
    budget = cap - len(_CLOSE) - 60  # room for notice + close
    head = "\n".join(lines[:-1])
    cut = head[:max(0, budget)]
    last_nl = cut.rfind("\n")
    if last_nl > 0:
        cut = cut[:last_nl]
    notice = f"\n... ({len(ordered)} findings total; truncated for token budget)"
    return cut + notice + "\n" + _CLOSE


def format_context_block(result: TriageResult,
                         max_findings: int = 10,
                         max_chars: Optional[int] = 1500) -> str:
    """Render the top-N linter findings as a bounded pre-review context block.

    Same delimiter-safe ``<STATIC_ANALYSIS_FINDINGS>`` block as
    ``format_for_prompt`` but limited to ``max_findings`` entries (errors
    first, then path/line) and a smaller char budget, sized for injection
    into ``repo_context`` before the LLM call.  Returns "" when the feature
    is disabled or produced no findings so callers can inject unconditionally.
    """
    if result is None or not result.enabled or not result.findings:
        return ""
    ordered = sorted(result.findings,
                     key=lambda f: (-_SEVERITY_ORDER.get(f.severity, 0),
                                    f.path, f.line))
    trimmed = TriageResult(enabled=True, findings=ordered[:max_findings])
    return format_for_prompt(trimmed, max_chars=max_chars)


__all__ = [
    "StaticFinding",
    "TriageResult",
    "StaticTriageConfig",
    "triage_changed_files",
    "match_llm_finding",
    "enabled_tools_override",
    "format_for_prompt",
    "format_context_block",
]
