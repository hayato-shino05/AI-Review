"""P3.6 repo-context checks: model columns, finder return shape, routes.

Each sub-check is settings-gated, independently fail-open and capped. Settings
resolve through the orchestrator module at call time so monkeypatching
``existence_check.get_settings`` keeps applying.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pr_agent.log import get_logger

from .existence_rules import (
    COLUMN_FINDING_HEADER,
    DEFAULT_CONTEXT_MAX_REFS,
    ROUTE_FINDING_HEADER,
    SETTING_COLUMN_CHECK,
    SETTING_CONTEXT_MAX_REFS,
    SETTING_RETURN_SHAPE_CHECK,
    SETTING_ROUTE_CHECK,
    SHAPE_FINDING_HEADER,
    _PHP_BUILTINS,
    _PHP_EXTS,
    _file_attr,
    _file_ext,
    _iter_added_lines,
    _setting_bool,
    _setting_int,
    _short_name,
)

if TYPE_CHECKING:
    from .existence_repo_index import _RepoIndex

_MODEL_FILE_MAX_BYTES = 200_000
_ROUTE_FILE_MAX_BYTES = 200_000
_MAX_ROUTE_FILES = 8
_MAX_MODEL_READS = 15
_PER_CHECK_FINDING_CAP = 3

# `$var = Foo::bar(` or `$var = new Foo(` â€” tracks which class a variable holds.
_MODEL_ASSIGN_RE = re.compile(
    r"\$(\w+)\s*=\s*(?:((?:\\?[A-Z][\w\\]*))\s*::\s*(\w+)|new\s+(\\?[A-Z][\w\\]*))\s*\(")
# `$var->prop` (group 3 = "(" marks a method call, not a property/column).
_PROP_ACCESS_RE = re.compile(r"\$(\w+)\s*->\s*([A-Za-z_]\w*)\s*(\()?")
_ARR_KEY_ACCESS_RE = re.compile(r"\$(\w+)\s*\[\s*['\"]([A-Za-z_]\w+)['\"]\s*\]")
_CLASS_DECL_RE = re.compile(r"^\s*(?:abstract\s+|final\s+)?class\s+([A-Za-z_]\w*)")
_EXTENDS_CONTROLLER_RE = re.compile(r"\bextends\s+[A-Za-z_\\]*Controller\b")
_ENDPOINT_DOC_RE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/[^\s'\"`)]+)")
_MODEL_HAS_GET_RE = re.compile(r"\bfunction\s+__get\s*\(")
_FINDER_NAME_RE = re.compile(r"(?i)^(?:find|get|first)")
_MODEL_QUOTED_RE = re.compile(r"['\"]([A-Za-z_]\w*)['\"]")
_MODEL_MEMBER_RE = re.compile(
    r"(?:\$this\s*->|(?:self|static)\s*::\s*\$)\s*([A-Za-z_]\w*)")
_MODEL_PROP_DECL_RE = re.compile(
    r"(?m)^\s*(?:public|protected|private)\s+(?:static\s+)?(?:readonly\s+)?"
    r"\??[A-Za-z_\\|]*\s*\$(\w+)")
_MODEL_FUNC_RE = re.compile(r"\bfunction\s+([A-Za-z_]\w*)\s*\(")
_SQL_COL_LIST_RE = re.compile(
    r"\b(?:INSERT\s+INTO|REPLACE\s+INTO)\s+\w+\s*\(([^)]{2,400})\)", re.IGNORECASE)
_SQL_SET_RE = re.compile(
    r"\bUPDATE\s+\w+\s+SET\s+(.{2,400}?)(?:\bWHERE\b|;|$)", re.IGNORECASE)
_IDENT_TOKEN_RE = re.compile(r"[A-Za-z_]\w*")
_ARRAY_RETURN_RES = (
    re.compile(r"\breturn\s+\$\w+\s*\["),
    re.compile(r"->\s*fetch(?:All|Column|Object|Assoc)?\s*\("),
    re.compile(r"\bjson_decode\s*\([^)]*,\s*true"),
)
_ROUTE_FILE_NAMES = {"routes.php", "routes.rb", "routes.py", "urls.py"}
_ROUTE_SOURCE_EXTS = {".php", ".rb", ".py", ".js", ".jsx", ".ts", ".tsx"}

def _repo_context_config() -> Any:
    from pr_agent.algo import existence_check as _ec
    try:
        return _ec.get_settings().pr_reviewer
    except Exception:
        return {}


def _index_repo_path(index: _RepoIndex, cand: str) -> str | None:
    """Resolve a candidate repo-relative path to an actual indexed path."""
    files = index.file_paths()
    if cand in files:
        return cand
    suffix = "/" + cand
    for f in files:
        if f.endswith(suffix):
            return f
    try:
        if (index.root / cand).is_file():
            return cand
    except OSError:
        pass
    return None


def _resolve_model_file(index: _RepoIndex, class_ref: str, ctx: dict,
                        cache: dict) -> tuple[str, str] | None:
    """Resolve a PHP class reference to ``(repo_path, source)`` for a model
    file, or None when unresolvable. Reuses PSR-4 resolution plus conventional
    model-directory fallbacks; bounded by ``_MAX_MODEL_READS``."""
    key = (class_ref, ctx.get("namespace") or "")
    if key in cache:
        return cache[key]
    result = None
    try:
        v = class_ref.strip().lstrip("\\")
        short = _short_name(v)
        if short and len(short) >= 2 and short[:1].isupper() \
                and short.lower() not in _PHP_BUILTINS \
                and cache.get("__reads__", 0) < _MAX_MODEL_READS:
            aliases = ctx.get("aliases") or {}
            fqcn = v if "\\" in v else aliases.get(short)
            candidates: list[str] = []
            if fqcn:
                candidates.extend(index.psr4_resolve(fqcn.lstrip("\\")))
            for d in ("app/Models", "app/Model", "Models", "Model",
                      "app/Entities", "src/Models", "app", "src"):
                candidates.append(f"{d}/{short}.php")
            candidates.append(short + ".php")
            path = None
            seen: set[str] = set()
            for cand in candidates:
                if not cand or cand in seen:
                    continue
                seen.add(cand)
                path = _index_repo_path(index, cand)
                if path:
                    break
            if path is None:
                suffix = "/" + short + ".php"
                hits = [f for f in index.file_paths() if f.endswith(suffix)]
                hits.sort(key=lambda f: (0 if "model" in f.lower() else 1, f))
                path = hits[0] if hits else None
            if path:
                cache["__reads__"] = cache.get("__reads__", 0) + 1
                src = index.read_file(path, _MODEL_FILE_MAX_BYTES)
                if src:
                    result = (path, src)
    except Exception as e:
        get_logger().debug(f"existence_check: model resolve failed: {e}")
    cache[key] = result
    return result


def _php_function_body(src: str, method: str) -> str:
    """Approximate a PHP method body via brace matching (bounded)."""
    m = re.search(r"\bfunction\s+" + re.escape(method) + r"\s*\(", src)
    if not m:
        return ""
    start = src.find("{", m.end())
    if start < 0:
        return ""
    depth = 0
    limit = min(start + 12000, len(src))
    for i in range(start, limit):
        c = src[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return src[start:i + 1]
    return src[start:limit]


def _finder_returns_array(src: str, method: str) -> bool:
    """True when a finder-style method visibly returns array-shaped data."""
    if not method or not _FINDER_NAME_RE.match(method):
        return False
    body = _php_function_body(src, method)
    if not body:
        return False
    return any(rx.search(body) for rx in _ARRAY_RETURN_RES)


def _model_known_idents(src: str) -> tuple[set[str], list[str]]:
    """Identifiers that count as 'defined on the model': quoted literals
    (fillable/schema entries), ``$this->``/``self::$`` members, property
    declarations, method names, and SQL INSERT/UPDATE column lists.
    Returns ``(known_set, ordered_columnish_sample)``."""
    known: set[str] = set()
    sample: list[str] = []
    for m in _MODEL_QUOTED_RE.finditer(src):
        tok = m.group(1)
        if tok not in known:
            known.add(tok)
            sample.append(tok)
    for rx in (_MODEL_MEMBER_RE, _MODEL_PROP_DECL_RE, _MODEL_FUNC_RE):
        for m in rx.finditer(src):
            known.add(m.group(1))
    for m in _SQL_COL_LIST_RE.finditer(src):
        for tok in _IDENT_TOKEN_RE.findall(m.group(1)):
            if len(tok) >= 2:
                known.add(tok)
                if tok not in sample:
                    sample.append(tok)
    for m in _SQL_SET_RE.finditer(src):
        for tok in re.findall(r"([A-Za-z_]\w*)\s*=(?!=)", m.group(1)):
            if len(tok) >= 2:
                known.add(tok)
                if tok not in sample:
                    sample.append(tok)
    return known, sample[:10]


def _check_model_context(diff_files: list, index: _RepoIndex,
                         ctx_by_file: dict) -> list[dict]:
    """Flag ``$var->prop``/``$var['prop']`` accesses where ``$var`` was assigned
    from a resolvable model class and ``prop`` is defined nowhere on that
    model â€” plus object access on finders that return arrays."""
    findings: list[dict] = []
    try:
        config = _repo_context_config()
        do_columns = _setting_bool(config, SETTING_COLUMN_CHECK, True)
        do_shape = _setting_bool(config, SETTING_RETURN_SHAPE_CHECK, True)
        if not (do_columns or do_shape):
            return findings
        max_refs = _setting_int(config, SETTING_CONTEXT_MAX_REFS,
                                DEFAULT_CONTEXT_MAX_REFS)
    except Exception:
        do_columns = do_shape = True
        max_refs = DEFAULT_CONTEXT_MAX_REFS
    if max_refs <= 0:
        return findings

    resolve_cache: dict = {}
    known_cache: dict[str, tuple[set[str], list[str]]] = {}
    shape_count = 0
    column_count = 0
    seen: set[tuple] = set()

    for fp in diff_files or []:
        if shape_count >= _PER_CHECK_FINDING_CAP and column_count >= _PER_CHECK_FINDING_CAP:
            break
        filename = str(_file_attr(fp, "filename", "path") or "")
        if not filename or _file_ext(filename) not in _PHP_EXTS:
            continue
        patch = str(_file_attr(fp, "patch", "diff") or "")
        added = list(_iter_added_lines(patch))
        if not added:
            continue
        ctx = ctx_by_file.get(filename) or {"namespace": "", "aliases": {}}

        # Pass 1: `$var = Model::method(` / `$var = new Model(` assignments.
        tracked: dict[str, tuple[str, str | None]] = {}
        budget = max_refs
        for _, text in added:
            if budget <= 0:
                break
            for m in _MODEL_ASSIGN_RE.finditer(text):
                var = m.group(1)
                cls = m.group(2) or m.group(4)
                if not cls:
                    continue
                tracked[var] = (cls, m.group(3))
                budget -= 1
                if len(tracked) >= 30:
                    break
        if not tracked:
            continue

        # Pass 2: property/array-key accesses on tracked variables.
        # kind: "method" (->x() call â€” skip), "prop" (->x), "arr" (["x"]).
        for lineno, text in added:
            accesses: list[tuple[str, str, str]] = [
                (m.group(1), m.group(2), "method" if m.group(3) else "prop")
                for m in _PROP_ACCESS_RE.finditer(text)]
            accesses += [(m.group(1), m.group(2), "arr")
                         for m in _ARR_KEY_ACCESS_RE.finditer(text)]
            for var, prop, kind in accesses:
                info = tracked.get(var)
                if not info or kind == "method":
                    continue
                class_ref, method = info
                dedup_key = (filename, lineno, var, prop)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                resolved = _resolve_model_file(index, class_ref, ctx, resolve_cache)
                if not resolved:
                    continue
                model_path, src = resolved
                if _MODEL_HAS_GET_RE.search(src):
                    continue  # magic __get â€” property access is unverifiable
                short = _short_name(class_ref.strip().lstrip("\\"))
                # Array-vs-object: finder returns array, diff uses ->prop.
                if do_shape and kind == "prop" and method \
                        and shape_count < _PER_CHECK_FINDING_CAP \
                        and _finder_returns_array(src, method):
                    shape_count += 1
                    findings.append({
                        "relevant_file": filename,
                        "issue_header": SHAPE_FINDING_HEADER,
                        "issue_content": (
                            f"`{short}::{method}()` in `{model_path}` returns "
                            "array-shaped data (e.g. `return $result[0]` / `fetch`), "
                            f"but the added code uses object access `->{prop}` on its "
                            f"result at {filename}:{lineno}. On PHP 8 this throws "
                            "\"Attempt to read property on array\"; use `['" + prop + "']` "
                            "or an object-returning finder instead."),
                        "severity": "P1",
                        "start_line": lineno,
                        "end_line": lineno,
                    })
                # Wrong column/property name.
                if do_columns and column_count < _PER_CHECK_FINDING_CAP:
                    cached = known_cache.get(model_path)
                    if cached is None:
                        cached = _model_known_idents(src)
                        known_cache[model_path] = cached
                    known, sample = cached
                    if prop not in known:
                        column_count += 1
                        found = ", ".join(f"`{s}`" for s in sample[:8]) or "(none found)"
                        findings.append({
                            "relevant_file": filename,
                            "issue_header": COLUMN_FINDING_HEADER,
                            "issue_content": (
                                f"The added code accesses `{prop}` on `{short}` "
                                f"(resolved to `{model_path}`), but `{prop}` is not "
                                "defined on that model â€” it appears neither in the "
                                "model's fillable/schema columns, property declarations, "
                                "member usages, nor method names. This is likely a wrong "
                                f"column/property name at {filename}:{lineno}. "
                                f"Defined identifiers include: {found}."),
                            "severity": "P1",
                            "start_line": lineno,
                            "end_line": lineno,
                        })
    return findings


def _is_route_file_path(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name.lower()
    parts = [seg.lower() for seg in p.parts[:-1]]
    if name in _ROUTE_FILE_NAMES:
        return True
    return "routes" in parts and p.suffix.lower() in _ROUTE_SOURCE_EXTS


def _doc_path_registered(path: str, blob_lower: str) -> bool:
    """True when a documented ``METHOD /path`` endpoint (or an ancestor path
    with >= 2 segments) appears in the route-file blob."""
    p = path.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    if not p.startswith("/") or p == "/":
        return False
    segs = [s for s in p.split("/") if s]
    while segs:
        candidate = "/" + "/".join(segs)
        if candidate.lower() in blob_lower:
            return True
        if len(segs) <= 2:
            break
        segs = segs[:-1]
    return False


def _check_route_context(diff_files: list, index: _RepoIndex) -> list[dict]:
    """Flag controller files in the diff whose class/path has no matching
    registration in the repository's route files."""
    findings: list[dict] = []
    blob_parts: list[str] = []
    searched: list[str] = []
    try:
        route_paths = [f for f in sorted(index.file_paths())
                       if _is_route_file_path(f)]
        for f in route_paths[:_MAX_ROUTE_FILES]:
            text = index.read_file(f, _ROUTE_FILE_MAX_BYTES)
            if text:
                blob_parts.append(text)
                searched.append(f)
        # Route files added/modified by this same PR also count as searched.
        diff_route_files: dict[str, list[str]] = {}
        for fp in diff_files or []:
            fn = str(_file_attr(fp, "filename", "path") or "")
            if fn and _is_route_file_path(fn):
                added = [t for _, t in _iter_added_lines(
                    str(_file_attr(fp, "patch", "diff") or ""))]
                if added:
                    diff_route_files[fn] = added
                    searched.append(fn)
        for fn, lines in diff_route_files.items():
            blob_parts.extend(lines)
    except Exception as e:
        get_logger().debug(f"existence_check: route blob build failed: {e}")
        return findings
    if not searched:
        return findings  # no route files exist/were searched â†’ unverifiable

    blob = "\n".join(blob_parts)
    blob_lower = blob.lower()
    count = 0
    reported: set[str] = set()
    for fp in diff_files or []:
        if count >= _PER_CHECK_FINDING_CAP:
            break
        filename = str(_file_attr(fp, "filename", "path") or "")
        if not filename or _file_ext(filename) not in _PHP_EXTS:
            continue
        if filename in reported:
            continue
        patch = str(_file_attr(fp, "patch", "diff") or "")
        added = list(_iter_added_lines(patch))
        if not added:
            continue
        looks_controller = "controller" in filename.lower() or any(
            _EXTENDS_CONTROLLER_RE.search(t) for _, t in added)
        if not looks_controller:
            continue
        classname = None
        decl_line = added[0][0]
        for lineno, text in added:
            m = _CLASS_DECL_RE.match(text)
            if m:
                classname = m.group(1)
                decl_line = lineno
                break
        if classname is None:
            stem = PurePosixPath(filename).stem
            if "controller" in stem.lower():
                classname = stem
        if not classname or len(classname) < 5:
            continue
        reported.add(filename)

        registered = classname in blob
        if not registered:
            stems = set()
            for s in (classname, PurePosixPath(filename).stem):
                if s.lower().endswith("controller"):
                    s = s[:-len("Controller")]
                if len(s) >= 3:
                    stems.add(s.lower())
            for s in stems:
                if re.search(r"(?<![A-Za-z0-9_])" + re.escape(s)
                             + r"s?(?![A-Za-z0-9_])", blob_lower):
                    registered = True
                    break
        if not registered:
            for _, text in added:
                for m in _ENDPOINT_DOC_RE.finditer(text):
                    if _doc_path_registered(m.group(2), blob_lower):
                        registered = True
                        break
                if registered:
                    break
        if registered:
            continue
        count += 1
        route_list = ", ".join(f"`{f}`" for f in searched[:6])
        findings.append({
            "relevant_file": filename,
            "issue_header": ROUTE_FINDING_HEADER,
            "issue_content": (
                f"The added controller `{classname}` ({filename}) has no "
                "matching route registration â€” its class name, path stem and "
                "documented endpoints appear nowhere in the repository's route "
                f"files ({route_list}). Endpoints added by this file will not "
                "be reachable unless routes are registered."),
            "severity": "P2",
            "start_line": decl_line,
            "end_line": decl_line,
        })
    return findings


def _check_repo_context(diff_files: list, index: _RepoIndex,
                        ctx_by_file: dict) -> list[dict]:
    """Run the P3.6 sub-checks; each is settings-gated and fail-open."""
    findings: list[dict] = []
    try:
        config = _repo_context_config()
        if _setting_bool(config, SETTING_COLUMN_CHECK, True) \
                or _setting_bool(config, SETTING_RETURN_SHAPE_CHECK, True):
            findings.extend(_check_model_context(diff_files, index, ctx_by_file))
    except Exception as e:
        get_logger().debug(f"existence_check: model context check failed: {e}")
    try:
        if _setting_bool(_repo_context_config(), SETTING_ROUTE_CHECK, True):
            findings.extend(_check_route_context(diff_files, index))
    except Exception as e:
        get_logger().debug(f"existence_check: route check failed: {e}")
    return findings
