"""Deterministic existence verification for PR reviews (P3.2).

WHY
===
Diff-only review cannot see the repository tree, so it misses the bug class
where added code references files, classes, tables, or route handlers that do
not exist (the library-management PR#270 pattern: ``require_once`` of a
missing model, a wrong column name, an unregistered route). This module checks
those references deterministically — no LLM, no tokens — against a local view
of the repository and injects high-confidence misses as engine-generated
``key_issues_to_review`` findings. It also re-checks published findings that
claim something is "undefined"/"missing"/"not registered" and drops the ones
the repository contradicts.

REPO ACCESS
===========
``resolve_repo_root`` resolves a local checkout in this order:

1. ``[pr_reviewer].existence_check_repo_path`` (or ``EXISTENCE_CHECK_REPO`` env).
2. ``git_provider.repo_path`` — providers that already run on a local clone
   (e.g. ``LocalGitProvider``).
3. A shallow ``git clone --depth 1`` of the PR repository into a temp dir,
   using the provider's ``_prepare_clone_url_with_token`` for credentials.
   The clone is removed when the check finishes.

Every failure path returns ``None`` and the check is skipped (fail-open).

PRECISION
=========
Only HIGH-confidence misses are reported:

* ``require``/``include`` paths that resolve to no file in the repo or the diff.
* Relative JS/TS imports (``./x``, ``../x``) with no matching file.
* ``use`` imports, ``new X(``, ``X::``, ``extends``/``implements`` and route
  handler classes — flagged only when the name resolves under a composer
  ``autoload.psr-4`` prefix (directly or via a ``use`` alias visible in the
  diff) AND the expected file is absent AND no ``class|interface|trait|enum``
  definition exists anywhere. Names outside autoload prefixes are treated as
  vendor/framework classes and skipped; bare short names are checked against
  repo-wide definitions only.
* SQL table names (``FROM``/``JOIN``/``INTO``/``UPDATE``/``TABLE``) that appear
  nowhere in the repository and nowhere in the diff — a new table created by
  the same PR is therefore not flagged.

POST-REVIEW VERIFICATION
========================
``verify_finding_claims`` inspects each finding for non-existence claims
("undefined", "does not exist", "not registered", "missing", ...), extracts
the identifier the claim is about, and returns ``verified`` (the missing thing
is indeed absent — keep), ``dropped`` (the thing verifiably exists — the claim
is refuted) or ``uncertain`` (no deterministic check — keep, never silently
dropped). Only file existence and symbol definitions count as positive
existence evidence; a mere text mention is not enough to refute a claim.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator

from pr_agent.algo.setting_utils import _as_bool_setting
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

ENV_REPO_OVERRIDE = "EXISTENCE_CHECK_REPO"
SETTING_REPO_PATH = "existence_check_repo_path"
SETTING_CLONE_TIMEOUT = "existence_check_clone_timeout_seconds"
SETTING_MAX_REFS = "existence_check_max_references"
SETTING_MAX_FINDINGS = "existence_check_max_findings"
SETTING_ANNOTATE_UNCERTAIN = "existence_check_uncertain_note"

DEFAULT_CLONE_TIMEOUT_SECONDS = 60
DEFAULT_MAX_REFERENCES = 60
DEFAULT_MAX_FINDINGS = 10
GIT_TIMEOUT_SECONDS = 20

FINDING_HEADER = "[P1] Missing file/symbol reference"
FINDING_SEVERITY = "P1"

_PHP_EXTS = {".php", ".inc", ".module", ".install", ".theme", ".engine", ".profile", ".test", ".php4", ".php5", ".phtml"}
_JS_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
_SQL_EXTS = {".sql", ".php", ".py", ".rb", ".go", ".java", ".kt", ".rs", ".cs", ".php", ".ts", ".js", ".prisma", ".graphql"}
_IMPORTABLE_EXTS = ("", ".php", ".inc", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json",
                    ".py", ".rb", ".go", ".java", ".kt", ".rs", ".cs", ".swift",
                    ".c", ".h", ".cpp", ".hpp", ".vue", ".svelte")
_INDEX_CANDIDATES = ("index.ts", "index.tsx", "index.js", "index.jsx", "index.mjs",
                     "index.cjs", "index.php", "index.py")
_SKIP_WALK_DIRS = {".git", "node_modules", "vendor", "__pycache__", ".venv", "venv", "dist", "build"}

_REQUIRE_RE = re.compile(
    r"\b(?:require|include)(?:_once|_require)?\s*\(?\s*"
    r"((?:__DIR__|dirname\s*\(\s*__FILE__\s*\)|\$_SERVER\[[^\]]*\])\s*\.\s*)?"
    r"['\"]([^'\"]+)['\"]")
_PHP_USE_RE = re.compile(r"^\s*use\s+(?!function\b|const\b)([A-Za-z_\\][\w\\]*)\s*;")
_GROUP_USE_RE = re.compile(r"^\s*use\s+(?!function\b|const\b)([A-Za-z_\\][\w\\]*)\\\{([^}]*)\}\s*;")
_NEW_RE = re.compile(r"\bnew\s+(\\?[A-Z][\w\\]*)\s*\(")
_STATIC_RE = re.compile(r"(?<![\w$>.-])(\\?[A-Z][\w]*(?:\\[A-Z][\w]*)*)::")
_EXTENDS_RE = re.compile(r"\bextends\s+(\\?[A-Z][\w\\]*)")
_IMPLEMENTS_RE = re.compile(r"\bimplements\s+([^\n{]+)")
_ROUTE_RE = re.compile(
    r"(?:\bRoute\s*::|\$router\s*->|\$app\s*->|\$route\s*->)"
    r"\s*(?:get|post|put|patch|delete|any|match|options|head)\s*"
    r"\(\s*['\"]([^'\"]+)['\"]([^)]*)\)",
    re.IGNORECASE)
_CLASS_REF_IN_ROUTE_RE = re.compile(r"(\\?[A-Z][\w\\]*)::class|'(\\?[A-Z][\w\\]+)@|\[\s*(\\?[A-Z][\w\\]*)::class")
_JS_IMPORT_RE = re.compile(
    r"(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)['\"](\.{1,2}/[^'\"]+)['\"]")
_SQL_TABLE_RE = re.compile(
    r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+([a-zA-Z_]\w*)(?![\w(.])", re.IGNORECASE)
_SQL_STATEMENT_RE = re.compile(
    r"\b(?:SELECT|INSERT|UPDATE|DELETE|REPLACE|CREATE\s+TABLE|ALTER\s+TABLE|"
    r"DROP\s+TABLE|TRUNCATE|MERGE|JOIN|WHERE|VALUES|SET)\b", re.IGNORECASE)
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_DEF_KEYWORDS = ("class", "interface", "trait", "enum", "struct", "def", "function", "func", "fn", "type", "record")
_DEF_TEMPLATE = r"\b(?:" + "|".join(_DEF_KEYWORDS) + r")\s+{name}\b"

# Strong non-existence claims — always treated as existence claims.
_CLAIM_STRONG_RE = re.compile(
    r"\b(?:undefined|not\s+defined|does\s+not\s+exist|doesn'?t\s+exist|do\s+not\s+exist|"
    r"not\s+found|not\s+registered|unregistered|no\s+such|not\s+present|absent|"
    r"cannot\s+be\s+found|can'?t\s+be\s+found|doesn'?t\s+exist)\b",
    re.IGNORECASE)
# Weak claims ("missing X", "X is missing") only count near an existence noun.
_CLAIM_WEAK_RE = re.compile(r"\b(?:missing|lacks?|lack(?:s|ing)?\s+of)\b", re.IGNORECASE)
_CLAIM_NOUN_RE = re.compile(
    r"\b(?:file|class|function|method|route|endpoint|handler|table|column|model|"
    r"import|symbol|definition|module|dependency|package|namespace|schema|index|"
    r"interface|trait|enum|migration|controller|service|component|hook|listener|"
    r"provider|middleware|job|command|config|setting|env(?:ironment)?\s+var)\b",
    re.IGNORECASE)

_SQL_BLOCKLIST = {
    "dual", "information_schema", "mysql", "pg_catalog", "sqlite_master", "sqlite_temp_master",
    "generate_series", "unnest", "json_each", "json_tree", "regexp_matches", "lateral",
    "the", "this", "that", "and", "or", "not", "null", "true", "false", "select", "where",
    "set", "values", "table", "from", "join", "into", "update", "on", "as", "by", "in", "is",
}

_PHP_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([A-Za-z_\\][\w\\]*)\s*;", re.MULTILINE)

# Framework globals/facades (Laravel, Symfony, CI helpers). When a bare
# ``X::``/``new X(`` reference has no visible ``use`` alias and no namespace
# context, these names must not be flagged — they resolve through framework
# aliases that a diff-only view cannot see.
_PHP_FRAMEWORK_GLOBALS = {
    "route", "cache", "db", "auth", "log", "session", "cookie", "gate", "bus",
    "event", "notification", "mail", "queue", "storage", "url", "view",
    "config", "app", "request", "response", "validator", "hash", "crypt",
    "schema", "artisan", "str", "arr", "collection", "collect", "carbon",
    "facade", "kernel", "pipeline", "broadcast", "echo", "reverb", "pulse",
    "telescope", "horizon", "sanctum", "passport", "socialite", "cashier",
    "invoice", "excel", "dompdf", "snappy", "tcpdf", "mpdf", "image",
    "filesystem", "translation", "lang", "blade", "csrf", "cors", "http",
    "https", "dns", "ip", "mac", "uuid", "ulid", "ordered", "lazy",
    "once", "rescue", "retry", "report", "throw_if", "throw_unless",
    "value", "env", "base_path", "storage_path", "public_path", "app_path",
    "config_path", "database_path", "resource_path", "route_path",
}

_PHP_BUILTINS = {
    "self", "static", "parent", "stdclass", "closure", "exception", "error", "throwable",
    "arrayobject", "iterator", "serializable", "stringable", "arrayaccess", "countable",
    "datetime", "datetimeimmutable", "dateinterval", "dateperiod", "timezone", "generator",
}

_FILE_TOKEN_RE = re.compile(
    r"(?<![\w/.-])([\w@.+-]+(?:/[\w@.+-]+)*\.(?:php\d?|phtml|inc|module|install|theme|engine|"
    r"profile|test|py|js|jsx|ts|tsx|mjs|cjs|rb|go|java|kt|rs|cs|swift|c|h|cpp|hpp|sql|"
    r"vue|svelte|prisma|graphql|proto|toml|ya?ml|json|md|txt|sh|ps1|html|css|scss|xml|"
    r"env|lock|mod|sum|gradle|cmake|mk))\b")
_IDENT_RE = re.compile(r"\b[A-Za-z_][\w]*(?:\\[A-Za-z_][\w]*)*\b")
_BACKTICK_RE = re.compile(r"`([^`\n]{1,160})`")


def _setting_int(config: Any, name: str, default: int) -> int:
    try:
        value = int(config.get(name, default))
    except (TypeError, ValueError, AttributeError):
        return default
    return max(0, value)


def _setting_bool(config: Any, name: str, default: bool) -> bool:
    try:
        value = config.get(name, default)
    except AttributeError:
        value = default
    return _as_bool_setting(value, default)


def is_enabled(config: Any = None) -> bool:
    """``[pr_reviewer].existence_check_enabled`` — default TRUE."""
    if config is None:
        try:
            config = get_settings().pr_reviewer
        except Exception:
            config = {}
    return _setting_bool(config, "existence_check_enabled", True)


# ---------------------------------------------------------------------------
# Patch parsing
# ---------------------------------------------------------------------------

def _file_attr(file_patch: Any, *names: str) -> Any:
    for name in names:
        try:
            value = file_patch.get(name) if isinstance(file_patch, dict) else getattr(file_patch, name, None)
        except Exception:
            value = None
        if value is not None and value != "":
            return value
    return None


def _iter_added_lines(patch: str) -> Iterator[tuple[int, str]]:
    """Yield ``(new_lineno, text)`` for every added (``+``) line in a patch."""
    new_line = 0
    for raw in (patch or "").splitlines():
        if raw.startswith(("+++", "---")):
            continue
        m = _HUNK_RE.match(raw)
        if m:
            new_line = int(m.group(1))
            continue
        if new_line <= 0:
            continue
        if raw.startswith("+"):
            yield new_line, raw[1:]
            new_line += 1
        elif raw.startswith(" "):
            new_line += 1
        # '-' lines consume no new-file line number


def _file_ext(filename: str) -> str:
    return PurePosixPath(filename).suffix.lower()


# ---------------------------------------------------------------------------
# Repository view
# ---------------------------------------------------------------------------

class _RepoIndex:
    """Read-only view over a local checkout: file set, composer PSR-4 map,
    symbol-definition grep and whole-repo mention grep. All probes are bounded
    and fail soft — a failed grep reports 'not found', which callers must
    treat as unverifiable rather than proof of absence for borderline kinds."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self._files: set[str] | None = None
        self._psr4: list[tuple[str, str]] | None = None
        self._psr4_loaded = False
        self._def_cache: dict[str, bool] = {}
        self._mention_cache: dict[str, bool] = {}

    # -- file set ---------------------------------------------------------
    def _load_files(self) -> set[str]:
        if self._files is not None:
            return self._files
        files: set[str] = set()
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.root), "ls-files", "-z"],
                capture_output=True, timeout=GIT_TIMEOUT_SECONDS)
            if proc.returncode == 0:
                for entry in proc.stdout.decode("utf-8", "replace").split("\0"):
                    entry = entry.strip()
                    if entry:
                        files.add(entry)
        except Exception as e:
            get_logger().debug(f"existence_check: git ls-files failed: {e}")
        if not files:
            try:
                for dirpath, dirnames, filenames in os.walk(self.root):
                    dirnames[:] = [d for d in dirnames if d not in _SKIP_WALK_DIRS]
                    for name in filenames:
                        rel = os.path.relpath(os.path.join(dirpath, name), self.root)
                        files.add(rel.replace(os.sep, "/"))
            except Exception as e:
                get_logger().debug(f"existence_check: repo walk failed: {e}")
        self._files = files
        return files

    def file_paths(self) -> set[str]:
        return self._load_files()

    def add_files(self, paths: Iterable[str]) -> None:
        """Union extra repo-relative paths (e.g. files the PR itself adds)
        into the file set so references to them do not false-positive."""
        files = self._load_files()
        for p in paths:
            p = str(p or "").strip().lstrip("/")
            if p:
                files.add(p)

    @staticmethod
    def _normalize_rel(path: str, from_file: str = "") -> str:
        """Normalize a referenced path.

        ``./``/``../`` resolve against ``from_file``'s directory; everything
        else is repo-root relative. ``..`` escaping the root yields ``""``.
        """
        raw = str(path or "").strip().strip("'\"")
        if not raw or "://" in raw:
            return ""
        raw = raw.split("?", 1)[0].split("#", 1)[0]
        if raw.startswith("/"):
            base: list[str] = []
            parts = PurePosixPath(raw.lstrip("/")).parts
        elif raw.startswith(("./", "../")):
            base = [p for p in PurePosixPath(from_file).parent.parts if p not in ("", ".")]
            parts = PurePosixPath(raw).parts
        else:
            base = []
            parts = PurePosixPath(raw).parts
        out: list[str] = []
        for part in list(base) + list(parts):
            if part in ("", "."):
                continue
            if part == "..":
                if not out:
                    return ""
                out.pop()
            else:
                out.append(part)
        return "/".join(out)

    def file_exists(self, ref_path: str, from_file: str = "") -> bool:
        """True when ``ref_path`` resolves to a file in the repo/diff set."""
        raw = str(ref_path or "").strip()
        candidates: list[str] = []
        rel = self._normalize_rel(raw, from_file)
        if rel:
            candidates.append(rel)
        # Bare (non ./ ../ /) paths may also be relative to the referencing
        # file's directory — add that variant as a fallback.
        if rel and from_file and not raw.startswith(("/", "./", "../")) and "/" not in raw:
            alt = self._normalize_rel(str(PurePosixPath(from_file).parent / raw))
            if alt and alt != rel:
                candidates.append(alt)
        files = self._load_files()
        for cand in candidates:
            if cand in files:
                return True
            # Suffix match: docroot-style references ('app/Models/X.php') may
            # live under a subdirectory ('public/app/Models/X.php').
            suffix = "/" + cand
            for f in files:
                if f.endswith(suffix):
                    return True
            try:
                if (self.root / cand).is_file():
                    return True
            except OSError:
                pass
        return False

    # -- composer PSR-4 ----------------------------------------------------
    def _load_psr4(self) -> list[tuple[str, str]]:
        if self._psr4_loaded:
            return self._psr4 or []
        self._psr4_loaded = True
        self._psr4 = []
        try:
            data = json.loads((self.root / "composer.json").read_text(
                encoding="utf-8", errors="replace"))
        except Exception:
            return self._psr4 or []
        autoload = data.get("autoload") if isinstance(data, dict) else None
        if not isinstance(autoload, dict):
            return self._psr4 or []
        mappings: list[tuple[str, str]] = []
        for section in ("psr-4", "psr-0"):
            block = autoload.get(section)
            if not isinstance(block, dict):
                continue
            for prefix, targets in block.items():
                if not isinstance(prefix, str) or not prefix:
                    continue
                if isinstance(targets, str):
                    targets = [targets]
                if not isinstance(targets, list):
                    continue
                for target in targets:
                    if isinstance(target, str) and target:
                        mappings.append((prefix.rstrip("\\"), target.strip("/")))
        # Longest prefix first so 'App\Models\' beats 'App\'.
        self._psr4 = sorted(mappings, key=lambda kv: -len(kv[0]))
        return self._psr4

    def psr4_resolve(self, fqcn: str) -> list[str]:
        """Candidate repo-relative paths for a PHP FQCN under a composer
        autoload prefix. Empty when the FQCN is outside autoload prefixes
        (vendor/framework code) — callers treat that as unverifiable."""
        fqcn = fqcn.strip().lstrip("\\")
        parts = [p for p in fqcn.split("\\") if p]
        if not parts:
            return []
        for prefix, target in self._load_psr4():
            prefix_parts = [p for p in prefix.split("\\") if p]
            if parts[: len(prefix_parts)] != prefix_parts:
                continue
            remainder = parts[len(prefix_parts):]
            if not remainder:
                return []
            rel = "/".join(([target] if target else []) + remainder) + ".php"
            # Also accept the raw PSR-4-style path for repos whose layout
            # matches the namespace even without a composer mapping hit.
            return [rel, "/".join(parts) + ".php"]
        return []

    # -- greps ---------------------------------------------------------------
    def _git_grep_lines(self, pattern: str) -> list[str]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(self.root), "grep", "-n", "-E", pattern, "--"],
                capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        except Exception as e:
            get_logger().debug(f"existence_check: git grep failed: {e}")
            return []
        if proc.returncode != 0:  # 1 = no matches
            return []
        return (proc.stdout or "").splitlines()

    def defined_symbols(self, names: Iterable[str]) -> set[str]:
        """Subset of ``names`` having a definition (class/interface/trait/
        function/...) in the repo. Batched into chunked greps."""
        names = [n for n in dict.fromkeys(names) if n]
        found: set[str] = set()
        pending = [n for n in names if n not in self._def_cache]
        for name in names:
            if self._def_cache.get(name):
                found.add(name)
        for i in range(0, len(pending), 20):
            chunk = pending[i:i + 20]
            pattern = "|".join(_DEF_TEMPLATE.format(name=re.escape(n)) for n in chunk)
            lines = self._git_grep_lines(pattern)
            chunk_found: set[str] = set()
            for line in lines:
                text = line.split(":", 2)[-1]
                for n in chunk:
                    if n not in chunk_found and re.search(
                            _DEF_TEMPLATE.format(name=re.escape(n)), text):
                        chunk_found.add(n)
            for n in chunk:
                self._def_cache[n] = n in chunk_found
                if n in chunk_found:
                    found.add(n)
        return found

    def mentioned_symbols(self, names: Iterable[str]) -> set[str]:
        """Subset of ``names`` appearing as a whole word anywhere in the repo
        (migrations, schema, models, comments — any tracked file)."""
        names = [n for n in dict.fromkeys(names) if n]
        found: set[str] = set()
        pending = [n for n in names if n not in self._mention_cache]
        for name in names:
            if self._mention_cache.get(name):
                found.add(name)
        for i in range(0, len(pending), 30):
            chunk = pending[i:i + 30]
            pattern = r"\b(" + "|".join(re.escape(n) for n in chunk) + r")\b"
            lines = self._git_grep_lines(pattern)
            chunk_found: set[str] = set()
            for line in lines:
                text = line.split(":", 2)[-1]
                for n in chunk:
                    if n not in chunk_found and re.search(rf"\b{re.escape(n)}\b", text):
                        chunk_found.add(n)
            for n in chunk:
                self._mention_cache[n] = n in chunk_found
                if n in chunk_found:
                    found.add(n)
        return found


# ---------------------------------------------------------------------------
# Reference extraction
# ---------------------------------------------------------------------------

@dataclass
class _Reference:
    kind: str            # "file" | "class" | "table"
    value: str           # path / class ref ('use:FQCN' prefix for imports) / table name
    file: str
    line: int
    raw: str


def _extract_php_use_aliases(lines: Iterable[tuple[int, str]]) -> dict[str, str]:
    """alias -> FQCN from ``use`` statements in the given lines."""
    aliases: dict[str, str] = {}
    for _, text in lines:
        m = _GROUP_USE_RE.match(text)
        if m:
            prefix = m.group(1).rstrip("\\")
            for part in m.group(2).split(","):
                part = part.strip()
                if not part:
                    continue
                alias, _, target = part.partition(" as ")
                alias = alias.strip().lstrip("\\")
                target = (target or alias).strip().lstrip("\\")
                if alias:
                    aliases[alias] = (prefix + "\\" + target).lstrip("\\")
            continue
        m = _PHP_USE_RE.match(text)
        if m:
            fqcn = m.group(1).strip().lstrip("\\")
            if fqcn:
                aliases[fqcn.rsplit("\\", 1)[-1]] = fqcn
    return aliases


def _short_name(name: str) -> str:
    return name.strip().lstrip("\\").rsplit("\\", 1)[-1]


def _extract_references(diff_files: list) -> tuple[list[_Reference], str]:
    """Pull checkable references out of ADDED diff lines only."""
    refs: list[_Reference] = []
    added_text_parts: list[str] = []
    try:
        max_refs = _setting_int(get_settings().pr_reviewer, SETTING_MAX_REFS, 60)
    except Exception:
        max_refs = 60
    budget = max_refs
    if budget <= 0:
        return refs, ""

    for fp in diff_files or []:
        if budget <= 0:
            break
        filename = str(_file_attr(fp, "filename", "path") or "")
        if not filename:
            continue
        patch = str(_file_attr(fp, "patch", "diff") or "")
        added = list(_iter_added_lines(patch))
        if not added:
            continue
        added_text_parts.extend(t for _, t in added)
        ext = _file_ext(filename)
        is_php = ext in _PHP_EXTS
        is_js = ext in _JS_EXTS
        is_sqlish = ext in _SQL_EXTS

        for lineno, text in added:
            if budget <= 0:
                break
            stripped = text.strip()
            if not stripped or stripped.startswith(("//", "#", "*", "/*", "<!--", "*")):
                continue

            if is_php:
                m = _REQUIRE_RE.search(text)
                if m:
                    # Group 1 = optional __DIR__/dirname(__FILE__) prefix —
                    # encodes "relative to this file" into the reference.
                    prefix = "dir:" if m.group(1) else ""
                    refs.append(_Reference("file", prefix + m.group(2).strip(), filename, lineno, stripped[:160]))
                    budget -= 1
                    continue
                m = _PHP_USE_RE.match(text)
                if m:
                    refs.append(_Reference("class", "use:" + m.group(1).strip(), filename, lineno, stripped[:160]))
                    budget -= 1
                    continue
                class_hits = []
                for rx in (_NEW_RE, _STATIC_RE, _EXTENDS_RE):
                    m = rx.search(text)
                    if m:
                        class_hits.append(m.group(1).strip())
                im = _IMPLEMENTS_RE.search(text)
                if im:
                    class_hits.extend(
                        part.strip() for part in im.group(1).split(",")
                        if re.match(r"^\\?[A-Z]", part.strip()))
                if class_hits:
                    refs.append(_Reference("class", class_hits[0], filename, lineno, stripped[:160]))
                    budget -= 1
                    for extra in class_hits[1:]:
                        if budget <= 0:
                            break
                        refs.append(_Reference("class", extra, filename, lineno, stripped[:160]))
                        budget -= 1
                rm = _ROUTE_RE.search(text)
                if rm:
                    for cm in _CLASS_REF_IN_ROUTE_RE.finditer(rm.group(0)):
                        cls = next((g for g in cm.groups() if g), None)
                        if cls and budget > 0:
                            refs.append(_Reference("class", cls.strip(), filename, lineno, stripped[:160]))
                            budget -= 1
            elif is_js:
                for m in _JS_IMPORT_RE.finditer(text):
                    if budget <= 0:
                        break
                    refs.append(_Reference("file", m.group(1).strip(), filename, lineno, stripped[:160]))
                    budget -= 1

            if is_sqlish and budget > 0 and _SQL_STATEMENT_RE.search(text):
                for tm in _SQL_TABLE_RE.finditer(text):
                    if budget <= 0:
                        break
                    name = tm.group(1)
                    if name.lower() not in _SQL_BLOCKLIST and len(name) >= 3:
                        refs.append(_Reference("table", name, filename, lineno, stripped[:160]))
                        budget -= 1

    return refs, "\n".join(added_text_parts)


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def _php_file_context(file_patch: Any) -> dict:
    """Best-effort ``{"namespace", "aliases"}`` for a PHP file: head_file
    content when complete (covers pre-existing imports), else added lines."""
    ctx = {"namespace": "", "aliases": {}}
    head = _file_attr(file_patch, "head_file", "content", "new_file", "file_content")
    complete = _file_attr(file_patch, "head_file_is_complete")
    added_aliases: dict[str, str] = {}
    patch = str(_file_attr(file_patch, "patch", "diff") or "")
    added_aliases = _extract_php_use_aliases(_iter_added_lines(patch))
    ns = ""
    if isinstance(head, str) and head and complete is not False:
        m = _PHP_NAMESPACE_RE.search(head)
        if m:
            ns = m.group(1).strip().lstrip("\\")
        head_lines = [(i, l) for i, l in enumerate(head.splitlines(), 1)]
        ctx["aliases"] = _extract_php_use_aliases(head_lines)
    if not ns:
        for _, text in _iter_added_lines(patch):
            m = _PHP_NAMESPACE_RE.match(text)
            if m:
                ns = m.group(1).strip().lstrip("\\")
                break
    # Added-line aliases win: they reflect the PR's own imports.
    ctx["aliases"].update(added_aliases)
    ctx["namespace"] = ns
    return ctx


def _class_ref_exists(index: _RepoIndex, value: str, ctx: dict,
                      defined: set[str]) -> bool | None:
    """True/False for a class reference; None = unverifiable (vendor etc.).

    * FQCN / ``use:`` import / aliased short name resolving under a composer
      autoload prefix → expected file must exist AND a definition of the
      short name must exist; missing both is a finding.
    * Bare short name → repo-wide definition, ``<Name>.php`` file, or a
      namespace-relative autoload path counts as existing. Framework globals
      without visible context are unverifiable.
    """
    v = value[4:] if value.startswith("use:") else value
    v = v.strip().lstrip("\\")
    short = _short_name(v)
    if not short or len(short) < 2 or short[:1].islower() or short.lower() in _PHP_BUILTINS:
        return None
    aliases = ctx.get("aliases") or {}
    namespace = ctx.get("namespace") or ""

    fqcn = v if "\\" in v else aliases.get(short)
    if fqcn:
        fqcn = fqcn.lstrip("\\")
        paths = index.psr4_resolve(fqcn)
        if not paths:
            # Outside autoload prefixes: vendor/framework class — skip.
            return None
        if any(index.file_exists(p) for p in paths):
            return True
        return short in defined

    # Bare short name.
    if short in defined:
        return True
    suffix = "/" + short + ".php"
    for f in index.file_paths():
        if f.endswith(suffix) or f == short + ".php":
            return True
    # Framework facade/global with no visible import — unverifiable.
    if "\\" not in v and short.lower() in _PHP_FRAMEWORK_GLOBALS:
        return None
    # Namespace-relative candidate: 'new Ghost()' inside namespace
    # App\Http resolves to App\Http\Ghost when not imported.
    if namespace and "\\" not in v:
        ns_fqcn = namespace + "\\" + short
        paths = index.psr4_resolve(ns_fqcn)
        if paths:
            if any(index.file_exists(p) for p in paths):
                return True
            # Expected namespaced file absent and no definition anywhere —
            # could still be a same-namespace class defined unconventionally;
            # defined check already ran, so this is a miss.
            return False
    return False


_FS_ABS_PREFIXES = ("/var/", "/home/", "/tmp/", "/usr/", "/etc/", "/opt/", "/srv/",
                    "/proc/", "/sys/", "/dev/", "/root/", "/mnt/", "/media/", "/run/",
                    "/boot/", "/app/", "/data/", "/workspace/", "/repo/", "/code/")


def _file_ref_exists(index: _RepoIndex, ref: _Reference, diff_paths: set[str]) -> bool:
    value = ref.value.strip().strip("'\"")
    dir_relative = value.startswith("dir:")
    if dir_relative:
        value = value[4:]
    # Filesystem-absolute requires ('/var/www/...') are outside the repo —
    # unverifiable, assume ok rather than flag.
    if value.startswith("/") and value.startswith(_FS_ABS_PREFIXES):
        return True
    if value.startswith(("./", "../")) or dir_relative:
        # __DIR__.'/../x.php' captures '/../x.php' or '../x.php' — the slash
        # after __DIR__ is a separator, not a filesystem root. Resolve
        # against the referencing file's directory.
        rel_input = value.lstrip("/") if dir_relative else value
        base = index._normalize_rel("./" + rel_input if dir_relative else rel_input, ref.file)
        if not base:
            return True  # escapes the repo root — cannot verify, assume ok
        candidates = [base + ext for ext in _IMPORTABLE_EXTS]
        candidates += [base + "/" + idx for idx in _INDEX_CANDIDATES]
        files = index.file_paths()
        return any(c in files or c in diff_paths for c in candidates)
    return index.file_exists(value, ref.file)


_TABLE_DEF_IN_DIFF_RE = (
    r"(?:create\s+table(?:\s+if\s+not\s+exists)?|alter\s+table|drop\s+table|"
    r"truncate\s+table|->table\s*\(|\btable\s*\(|schema::create\s*\(|"
    r"\$table\s*=\s*)['\"]?{name}\b")


def _table_defined_in_diff(name: str, added_text: str) -> bool:
    """True when the added lines themselves define the table (CREATE TABLE,
    schema builder, ORM $table property) — a new table in this PR is not a
    missing reference."""
    return bool(re.search(
        _TABLE_DEF_IN_DIFF_RE.format(name=re.escape(name)), added_text, re.IGNORECASE))


def _check_with_index(diff_files: list, index: _RepoIndex) -> list[dict]:
    """Core scan against an already-built index (also used by tests)."""
    diff_paths = {str(_file_attr(fp, "filename", "path") or "") for fp in diff_files or []}
    diff_paths.discard("")
    index.add_files(diff_paths)

    refs, added_text = _extract_references(diff_files)
    if not refs:
        return []

    class_short_names = {
        _short_name(r.value[4:] if r.value.startswith("use:") else r.value)
        for r in refs if r.kind == "class"
    }
    defined = index.defined_symbols(class_short_names) if class_short_names else set()
    table_names = [r.value for r in refs if r.kind == "table"]
    mentioned = index.mentioned_symbols(table_names) if table_names else set()

    # Per-file PHP context (namespace + use-alias map) from head_file when
    # available, else added lines only.
    ctx_by_file: dict[str, dict] = {}
    for fp in diff_files or []:
        filename = str(_file_attr(fp, "filename", "path") or "")
        if filename and _file_ext(filename) in _PHP_EXTS:
            try:
                ctx_by_file[filename] = _php_file_context(fp)
            except Exception:
                ctx_by_file[filename] = {"namespace": "", "aliases": {}}

    try:
        max_findings = _setting_int(get_settings().pr_reviewer, SETTING_MAX_FINDINGS, 10)
    except Exception:
        max_findings = 10
    if max_findings <= 0:
        return []

    findings: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for ref in refs:
        if len(findings) >= max_findings:
            break
        key = (ref.kind, ref.value, ref.file)
        if key in seen:
            continue
        seen.add(key)

        if ref.kind == "file":
            if _file_ref_exists(index, ref, diff_paths):
                continue
            display = ref.value[4:] if ref.value.startswith("dir:") else ref.value
            how = ("import" if display.startswith(("./", "../"))
                   else "require/include (relative to file)" if ref.value.startswith("dir:")
                   else "require/include")
            content = (
                f"The added code references `{display}` via {how}, but no such file "
                "exists in the repository. This fails at runtime (e.g. a fatal "
                "\"failed opening required\" error or a module-resolution error)."
            )
        elif ref.kind == "table":
            name = ref.value
            if name in mentioned or _table_defined_in_diff(name, added_text):
                continue  # referenced by the repo or created by this same PR
            content = (
                f"The added SQL references table `{name}`, but that identifier does not "
                "appear anywhere in the repository — no migration, model, schema, or "
                "other query defines it. Verify the table name."
            )
        else:  # class
            exists = _class_ref_exists(
                index, ref.value, ctx_by_file.get(ref.file, {"namespace": "", "aliases": {}}), defined)
            if exists is not False:
                continue  # True or unverifiable (vendor/outside autoload) → skip
            label = ref.value[4:] if ref.value.startswith("use:") else ref.value
            content = (
                f"The added code references `{label}`, but no matching class/interface/"
                "trait definition or autoloadable file exists in the repository. "
                "Verify the import or class name."
            )

        findings.append({
            "relevant_file": ref.file,
            "issue_header": FINDING_HEADER,
            "issue_content": content,
            "severity": FINDING_SEVERITY,
            "start_line": ref.line,
            "end_line": ref.line,
        })
    return findings


def check_diff_references(diff_files: list, repo_root: str | Path | _RepoIndex) -> list[dict]:
    """Scan ADDED diff lines for references missing from the repo.

    ``repo_root`` may be a local checkout path or a pre-built ``_RepoIndex``.
    Returns finding dicts in ``key_issues_to_review`` shape. Deterministic —
    no LLM, no network beyond local git/FS probes.
    """
    index = repo_root if isinstance(repo_root, _RepoIndex) else _RepoIndex(repo_root)
    return _check_with_index(diff_files or [], index)


# ---------------------------------------------------------------------------
# Post-review claim verification
# ---------------------------------------------------------------------------

_VERDICT_VERIFIED = "verified"       # claim confirmed: the thing is absent
_VERDICT_DROPPED = "dropped"         # claim refuted: the thing exists
_VERDICT_UNCERTAIN = "uncertain"     # cannot check deterministically


def _finding_text(finding: Any) -> str:
    keys = ("issue_header", "issue_content", "body", "content", "title", "description")
    if isinstance(finding, dict):
        return "\n".join(str(finding.get(k) or "") for k in keys)
    return "\n".join(str(getattr(finding, k, "") or "") for k in keys)


def _has_existence_claim(text: str) -> bool:
    if _CLAIM_STRONG_RE.search(text):
        return True
    for m in _CLAIM_WEAK_RE.finditer(text):
        window = text[max(0, m.start() - 80):m.end() + 80]
        if _CLAIM_NOUN_RE.search(window):
            return True
    return False


def _extract_claim_target(text: str) -> str | None:
    """Identifier nearest to the non-existence claim — prefers backticked
    spans and file paths; falls back to the closest plausible identifier in
    a window around the claim."""
    claim = _CLAIM_STRONG_RE.search(text)
    if claim is None:
        for m in _CLAIM_WEAK_RE.finditer(text):
            window = text[max(0, m.start() - 80):m.end() + 80]
            if _CLAIM_NOUN_RE.search(window):
                claim = m
                break
    if claim is None:
        return None
    center = claim.start()
    window = text[max(0, center - 140):center + 200]
    offset = max(0, center - 140)

    candidates: list[tuple[int, str]] = []
    for bm in _BACKTICK_RE.finditer(window):
        candidates.append((abs(bm.start() + offset - center), bm.group(1).strip()))
    for fm in _FILE_TOKEN_RE.finditer(window):
        candidates.append((abs(fm.start() + offset - center), fm.group(1)))
    if not candidates:
        for im in _IDENT_RE.finditer(window):
            tok = im.group(0)
            if tok.lower() in _SQL_BLOCKLIST or len(tok) < 2:
                continue
            candidates.append((abs(im.start() + offset - center), tok))
    if not candidates:
        return None
    candidates.sort(key=lambda c: c[0])
    target = candidates[0][1].strip().strip("`'\"")
    # Strip method/property tails: `Foo::bar`, `foo.bar` column refs.
    target = target.split("::", 1)[0].split("->", 1)[0]
    return target or None


def _target_exists(index: _RepoIndex, target: str) -> bool | None:
    """True when the claimed-missing target verifiably exists, False when it
    verifiably does not, None when not deterministically checkable.

    Only positive evidence counts: a file on disk / in the index, or a
    definition (class/function/...). A mere text mention is NOT enough —
    a wrong column name still appears in the buggy query's siblings.
    """
    t = target.strip().strip("`'\"").strip()
    if not t:
        return None
    t = t.lstrip("\\")
    if t.startswith("/"):
        return None  # URL/route path — not repo-checkable
    t = t.split("::", 1)[0].split("->", 1)[0].strip()
    if not t:
        return None

    # File-path-shaped target (contains '/' or a known extension).
    if "/" in t or re.search(r"\.[A-Za-z0-9]{1,8}$", t):
        if "\\" in t:
            t = t.replace("\\", "/")
        return True if index.file_exists(t) else False

    # Class / symbol-shaped target.
    short = _short_name(t)
    if not short or len(short) < 2 or short.lower() in _PHP_BUILTINS:
        return None
    if "\\" in t or re.match(r"^[A-Z]", t):
        if "\\" in t:
            paths = index.psr4_resolve(t)
            if paths and any(index.file_exists(p) for p in paths):
                return True
        if index.defined_symbols([short]):
            return True
        suffix = "/" + short + ".php"
        for f in index.file_paths():
            if f.endswith(suffix) or f == short + ".php":
                return True
        return False

    # Bare lowercase identifier (table/column/function-ish): only a real
    # definition counts as existence — a text mention does not refute
    # "column X does not exist" claims.
    if re.match(r"^[a-z_]\w*$", t) and len(t) >= 3:
        return True if index.defined_symbols([t]) else None
    return None


def verify_finding_claims(findings: list, repo_root: str | Path | None = None,
                          git_provider: Any = None) -> list[dict]:
    """Verify non-existence claims in review findings against the repo.

    Returns ``{"index", "verdict", "target", "detail"}`` per finding that
    carries a claim; findings without one are omitted. Never raises.
    """
    results: list[dict] = []
    claim_findings = [(i, f) for i, f in enumerate(findings or [])
                      if _has_existence_claim(_finding_text(f))]
    if not claim_findings:
        return results

    root = repo_root
    if root is None and git_provider is not None:
        root = _provider_repo_path(git_provider)
    if root is None:
        return [{"index": i, "verdict": _VERDICT_UNCERTAIN, "target": None,
                 "detail": "no repository view available"} for i, _ in claim_findings]
    try:
        index = _RepoIndex(root)
    except Exception as e:
        get_logger().debug(f"existence_check: index init failed: {e}")
        return [{"index": i, "verdict": _VERDICT_UNCERTAIN, "target": None,
                 "detail": "repository index unavailable"} for i, _ in claim_findings]

    for i, finding in claim_findings:
        target = _extract_claim_target(_finding_text(finding))
        verdict = _VERDICT_UNCERTAIN
        detail = "no checkable identifier in claim"
        if target:
            try:
                exists = _target_exists(index, target)
            except Exception as e:
                exists = None
                detail = f"check failed: {type(e).__name__}"
            if exists is True:
                verdict, detail = _VERDICT_DROPPED, f"`{target}` exists in the repository"
            elif exists is False:
                verdict, detail = _VERDICT_VERIFIED, f"`{target}` confirmed absent"
            else:
                verdict, detail = _VERDICT_UNCERTAIN, f"`{target}` not deterministically checkable"
        results.append({"index": i, "verdict": verdict, "target": target, "detail": detail})
    return results


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _provider_repo_path(git_provider: Any) -> str | None:
    """Local checkout when one already exists: env override, configured path,
    or ``git_provider.repo_path`` (local provider)."""
    override = os.environ.get(ENV_REPO_OVERRIDE, "").strip()
    if override and Path(override).is_dir():
        return override
    try:
        configured = get_settings().pr_reviewer.get(SETTING_REPO_PATH, "")
    except Exception:
        configured = ""
    if isinstance(configured, str) and configured.strip() and Path(configured.strip()).is_dir():
        return configured.strip()
    repo_path = getattr(git_provider, "repo_path", None)
    if repo_path is not None:
        try:
            p = Path(repo_path)
            if p.is_dir():
                return str(p)
        except Exception:
            pass
    return None


def _clone_url_for(git_provider: Any) -> str | None:
    """Token-bearing clone URL for the PR repository, or None."""
    try:
        pr_url = git_provider.get_pr_url()
    except Exception:
        pr_url = getattr(git_provider, "pr_url", None) or getattr(git_provider, "html_url", None)
    if not pr_url:
        return None
    repo_url = None
    try:
        repo_url = git_provider.get_git_repo_url(str(pr_url))
    except Exception:
        repo_url = None
    if not repo_url:
        repo_url = str(getattr(git_provider, "repo_url", "") or "") or None
    if not repo_url:
        return None
    try:
        return git_provider._prepare_clone_url_with_token(repo_url)
    except Exception as e:
        get_logger().debug(f"existence_check: clone url prep failed: {e}")
        return None


def _git_clone(clone_url: str, dest: str, branch: str | None, timeout: int) -> bool:
    """Shallow clone; the credential rides in env config (never argv),
    mirroring ``GitProvider._clone_inner`` but WITHOUT ``--filter=blob:none``
    so file contents are greppable."""
    try:
        from pr_agent.git_providers.git_provider import (
            _URL_USERINFO_RE, _clone_authorization_header, get_git_ssl_env)
        env = get_git_ssl_env()
        clean_url = _URL_USERINFO_RE.sub(lambda m: m.group("scheme"), clone_url)
        auth = _clone_authorization_header(clone_url)
        if clean_url != clone_url and auth is not None:
            try:
                inherited = int(env.get("GIT_CONFIG_COUNT", "0"))
            except ValueError:
                inherited = 0
            env = {
                **env,
                f"GIT_CONFIG_KEY_{inherited}": "http.extraHeader",
                f"GIT_CONFIG_VALUE_{inherited}": auth,
                "GIT_CONFIG_COUNT": str(inherited + 1),
            }
        cmd = ["git", "clone", "--depth", "1"]
        if branch:
            cmd += ["--branch", branch]
        cmd += ["--single-branch", clean_url, dest]
        proc = subprocess.run(cmd, env=env, capture_output=True,
                              timeout=timeout, check=False)
        return proc.returncode == 0 and Path(dest, ".git").exists()
    except Exception as e:
        get_logger().debug(f"existence_check: clone failed: {type(e).__name__}: {e}")
        return False


def _clone_repo_root(git_provider: Any) -> tuple[str | None, Any]:
    """Clone the PR repository shallowly → (root, cleanup)."""
    clone_url = _clone_url_for(git_provider)
    if not clone_url:
        return None, None
    try:
        timeout = _setting_int(get_settings().pr_reviewer, SETTING_CLONE_TIMEOUT,
                               DEFAULT_CLONE_TIMEOUT_SECONDS) or DEFAULT_CLONE_TIMEOUT_SECONDS
    except Exception:
        timeout = DEFAULT_CLONE_TIMEOUT_SECONDS
    branch = None
    try:
        candidate = git_provider.get_pr_branch()
        if isinstance(candidate, str) and candidate:
            branch = candidate
    except Exception:
        branch = None

    dest = tempfile.mkdtemp(prefix="pr_agent_existscheck_")
    try:
        if _git_clone(clone_url, dest, branch, timeout):
            return dest, lambda: shutil.rmtree(dest, ignore_errors=True)
        # PR head may be a fork branch absent from the base remote — retry
        # the default branch before giving up.
        shutil.rmtree(dest, ignore_errors=True)
        dest = tempfile.mkdtemp(prefix="pr_agent_existscheck_")
        if _git_clone(clone_url, dest, None, timeout):
            return dest, lambda: shutil.rmtree(dest, ignore_errors=True)
    except Exception as e:
        get_logger().warning(f"existence_check: repository clone failed: {type(e).__name__}")
    shutil.rmtree(dest, ignore_errors=True)
    return None, None


def resolve_repo_root(git_provider: Any) -> tuple[str | None, Any]:
    """Return ``(root_path, cleanup)``; cleanup removes a cloned tempdir and
    is a no-op for pre-existing checkouts. ``(None, None)`` when unavailable."""
    local = _provider_repo_path(git_provider)
    if local:
        return local, lambda: None
    return _clone_repo_root(git_provider)


def apply_existence_check(data: dict, git_provider: Any) -> dict:
    """Run post-review claim verification + pre-review miss injection.

    Mutates ``data['review']['key_issues_to_review']`` in place. Returns a
    stats dict for logging. Never raises.
    """
    stats = {"skipped": False, "pre_findings": 0, "post_verified": 0,
             "post_dropped": 0, "post_uncertain": 0}
    try:
        if not is_enabled(getattr(get_settings(), "pr_reviewer", {})):
            stats["skipped"] = True
            return stats
        review = data.get("review") if isinstance(data, dict) else None
        if not isinstance(review, dict):
            stats["skipped"] = True
            return stats
        issues = review.get("key_issues_to_review")
        if issues is not None and not isinstance(issues, list):
            issues = None

        root, cleanup = resolve_repo_root(git_provider)
        if root is None:
            stats["skipped"] = True
            get_logger().info("existence_check: no repository view; skipped")
            return stats
        try:
            index = _RepoIndex(root)

            # --- post-review verification of LLM findings -----------------
            if issues:
                try:
                    verdicts = verify_finding_claims(issues, repo_root=root)
                except Exception as e:
                    get_logger().debug(f"existence_check: claim verify failed: {e}")
                    verdicts = []
                drop_indices = set()
                try:
                    annotate = _setting_bool(
                        get_settings().pr_reviewer, SETTING_ANNOTATE_UNCERTAIN, False)
                except Exception:
                    annotate = False
                for v in verdicts:
                    idx = v.get("index")
                    if not isinstance(idx, int) or idx < 0 or idx >= len(issues):
                        continue
                    issue = issues[idx]
                    if not isinstance(issue, dict):
                        continue
                    verdict = v.get("verdict")
                    issue["existence_check"] = {
                        "status": verdict, "target": v.get("target"), "detail": v.get("detail")}
                    if verdict == _VERDICT_DROPPED:
                        drop_indices.add(idx)
                        stats["post_dropped"] += 1
                    elif verdict == _VERDICT_VERIFIED:
                        stats["post_verified"] += 1
                    else:
                        stats["post_uncertain"] += 1
                        if annotate and isinstance(issue.get("issue_content"), str):
                            issue["issue_content"] += (
                                "\n\n*(Automated existence check could not verify this claim.)*")
                if drop_indices:
                    review["key_issues_to_review"] = [
                        issue for i, issue in enumerate(issues) if i not in drop_indices]
                    issues = review["key_issues_to_review"]
                    get_logger().info(
                        "existence_check dropped refuted findings",
                        artifact={"dropped": len(drop_indices)})

            # --- pre-review deterministic miss injection ------------------
            try:
                diff_files = git_provider.get_diff_files()
            except Exception as e:
                get_logger().debug(f"existence_check: get_diff_files failed: {e}")
                diff_files = []
            new_findings = _check_with_index(diff_files or [], index)
            if new_findings:
                issues = issues if isinstance(issues, list) else []
                existing = {
                    (str(i.get("relevant_file") or ""), str(i.get("start_line") or ""))
                    for i in issues if isinstance(i, dict)
                }
                added = 0
                for f in new_findings:
                    key = (f["relevant_file"], str(f["start_line"]))
                    if key in existing:
                        continue
                    existing.add(key)
                    issues.append(f)
                    added += 1
                if added:
                    review["key_issues_to_review"] = issues
                    stats["pre_findings"] = added
                    get_logger().info(
                        "existence_check injected missing-reference findings",
                        artifact={"count": added})
        finally:
            try:
                cleanup()
            except Exception:
                pass
        return stats
    except Exception as e:
        get_logger().warning(
            f"existence_check skipped after an unexpected error: {type(e).__name__}: {e}")
        stats["skipped"] = True
        return stats
