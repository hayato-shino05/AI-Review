"""Pure reference-extraction and existence checks (P3.2/P3.6).

Regex tables, diff-patch parsing, reference extraction and the deterministic
check predicates. No settings loading and no subprocess here — settings and
repository probes are injected by the callers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Iterable, Iterator

from pr_agent.algo.setting_utils import _as_bool_setting

if TYPE_CHECKING:
    from .existence_repo_index import _RepoIndex

ENV_REPO_OVERRIDE = "EXISTENCE_CHECK_REPO"
SETTING_REPO_PATH = "existence_check_repo_path"
SETTING_CLONE_TIMEOUT = "existence_check_clone_timeout_seconds"
SETTING_MAX_REFS = "existence_check_max_references"
SETTING_MAX_FINDINGS = "existence_check_max_findings"
SETTING_ANNOTATE_UNCERTAIN = "existence_check_uncertain_note"
SETTING_COLUMN_CHECK = "existence_check_column_check"
SETTING_RETURN_SHAPE_CHECK = "existence_check_return_shape_check"
SETTING_ROUTE_CHECK = "existence_check_route_check"
SETTING_CONTEXT_MAX_REFS = "existence_check_context_max_refs"
SETTING_INDEX_CACHE_TTL = "existence_check_index_cache_ttl_seconds"

DEFAULT_CLONE_TIMEOUT_SECONDS = 60
DEFAULT_MAX_REFERENCES = 60
DEFAULT_MAX_FINDINGS = 10
DEFAULT_CONTEXT_MAX_REFS = 40
DEFAULT_INDEX_CACHE_TTL_SECONDS = 6 * 3600
_INDEX_CACHE_DIRNAME = "pr_agent_repo_index"
GIT_TIMEOUT_SECONDS = 20

FINDING_HEADER = "[P1] Missing file/symbol reference"
FINDING_SEVERITY = "P1"
COLUMN_FINDING_HEADER = "[P1] Model column/property mismatch"
SHAPE_FINDING_HEADER = "[P1] Array/object confusion"
ROUTE_FINDING_HEADER = "[P2] Missing route registration"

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

# Strong non-existence claims â€” always treated as existence claims.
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
# context, these names must not be flagged â€” they resolve through framework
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


def _extract_references(diff_files: list,
                        max_refs: int = DEFAULT_MAX_REFERENCES) -> tuple[list[_Reference], str]:
    """Pull checkable references out of ADDED diff lines only."""
    refs: list[_Reference] = []
    added_text_parts: list[str] = []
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
                    # Group 1 = optional __DIR__/dirname(__FILE__) prefix â€”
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
      autoload prefix â†’ expected file must exist AND a definition of the
      short name must exist; missing both is a finding.
    * Bare short name â†’ repo-wide definition, ``<Name>.php`` file, or a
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
            # Outside autoload prefixes: vendor/framework class â€” skip.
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
    # Framework facade/global with no visible import â€” unverifiable.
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
            # Expected namespaced file absent and no definition anywhere â€”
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
    # Filesystem-absolute requires ('/var/www/...') are outside the repo â€”
    # unverifiable, assume ok rather than flag.
    if value.startswith("/") and value.startswith(_FS_ABS_PREFIXES):
        return True
    if value.startswith(("./", "../")) or dir_relative:
        # __DIR__.'/../x.php' captures '/../x.php' or '../x.php' â€” the slash
        # after __DIR__ is a separator, not a filesystem root. Resolve
        # against the referencing file's directory.
        rel_input = value.lstrip("/") if dir_relative else value
        base = index._normalize_rel("./" + rel_input if dir_relative else rel_input, ref.file)
        if not base:
            return True  # escapes the repo root â€” cannot verify, assume ok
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
    schema builder, ORM $table property) â€” a new table in this PR is not a
    missing reference."""
    return bool(re.search(
        _TABLE_DEF_IN_DIFF_RE.format(name=re.escape(name)), added_text, re.IGNORECASE))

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
    """Identifier nearest to the non-existence claim â€” prefers backticked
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
    definition (class/function/...). A mere text mention is NOT enough â€”
    a wrong column name still appears in the buggy query's siblings.
    """
    t = target.strip().strip("`'\"").strip()
    if not t:
        return None
    t = t.lstrip("\\")
    if t.startswith("/"):
        return None  # URL/route path â€” not repo-checkable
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
    # definition counts as existence â€” a text mention does not refute
    # "column X does not exist" claims.
    if re.match(r"^[a-z_]\w*$", t) and len(t) >= 3:
        return True if index.defined_symbols([t]) else None
    return None
