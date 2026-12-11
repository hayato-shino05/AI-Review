"""API ROUTE CONTEXT builder for the REPO KNOWLEDGE block (P3.9).

Resolves literal frontend HTTP calls in added lines to backend route
registrations, then to the handler/service chain. Fully bounded and
fail-open; takes its backend as a parameter."""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Sequence

from pr_agent.algo.repo_knowledge_backends import (
    _candidate_paths,
    _lang_for,
    _route_files,
)
from pr_agent.algo.repo_knowledge_sections import (
    _CALLEE_SKIP_NAMES,
    _bounded_excerpt,
    _callee_excerpt,
    _callee_label,
    _extract_callees,
    _js_callable_excerpt,
    _php_callable_excerpt,
    _php_use_alias_map,
    _py_callable_excerpt,
    _py_from_imports,
    _resolve_callee_path,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
API_ROUTE_MAX_CALLS = 12          # frontend call sites scanned per review

API_ROUTE_MAX_ROUTES = 5          # matched routes rendered

API_ROUTE_MAX_EXCERPTS = 2        # service-level excerpts per route (handler is +1)

API_ROUTE_MAX_CHARS = 8_000       # total API ROUTE CONTEXT section budget

ROUTE_MAX_READS = 40              # fs reads for route/handler/service resolution

# ---------------------------------------------------------------------------
# Regex tables
# ---------------------------------------------------------------------------
_API_DOCBLOCK_RE = re.compile(
    r"(?:@(?:route|method|api|endpoint)\b|#)\s*:?\s*"
    r"(GET|POST|PUT|PATCH|DELETE|HEAD)\s+((?:/|api/|https?://)[^\s'\"`,;)}\]]+)",
    re.IGNORECASE)

_JS_HTTP_METHOD_RE = re.compile(
    r"\b(?:axios|http|https|api|client|request|service|ajax)\s*\.\s*"
    r"(get|post|put|patch|delete|del|head|options|request)"
    r"(?:\s*<[^()]*>)?\s*\(\s*['\"`]([^'\"`]+)['\"`]",
    re.IGNORECASE)

_JS_FETCH_RE = re.compile(
    r"\bfetch\s*\(\s*['\"`]([^'\"`]+)['\"`]\s*(?:,\s*\{([^)]{0,300}))?\)")

_JS_API_OBJECT_RE = re.compile(
    r"\b(?:axios|api|client|request)\s*"
    r"(?:\.\s*(?:request|fetch|post|get|put|patch|delete|del|head|options))?"
    r"(?:\s*<[^()]*>)?\s*\(\s*\{((?:[^{}]|\{[^{}]*\}){0,500})\}")

_JS_API_NAMED_RE = re.compile(
    r"\bapi\s*\.\s*(?!(?:get|post|put|patch|delete|del|head|options|request)\b)"
    r"[A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*\s*\(\s*['\"`](/[^'\"`]+)['\"`]",
    re.IGNORECASE)

_PHP_HTTP_CALL_RE = re.compile(
    r"(?:\.|->)\s*(get|post|put|patch|delete|postJson|putJson)\s*\(\s*['\"](/[^'\"]+)['\"]",
    re.IGNORECASE)

_PHP_HTTP_FACADE_RE = re.compile(
    r"\b(?:Http|http)\s*::\s*(get|post|put|patch|delete)\s*\(\s*['\"]([^'\"]+)['\"]",
    re.IGNORECASE)

_PY_HTTP_CALL_RE = re.compile(
    r"\.\s*(get|post|put|patch|delete|head|request)\s*\(\s*['\"](/[^'\"]+)['\"]",
    re.IGNORECASE)

_HTTP_METHOD_MAP = {
    "get": "GET", "post": "POST", "put": "PUT", "patch": "PATCH",
    "delete": "DELETE", "del": "DELETE", "head": "HEAD",
    "options": "OPTIONS", "request": "*", "postjson": "POST",
    "putjson": "PUT",
}

_ANY_ROUTE_METHODS = {"*", "ANY", "ALL"}

_ROUTE_SKIP_METHODS = {
    "save", "update", "create", "delete", "validate", "response", "json",
    "redirect", "view", "route", "url", "asset", "old", "session", "auth",
    "authorize",
    "cache", "config", "env", "request", "now", "today", "collect", "str",
    "arr", "dump", "dd", "abort", "throw", "fresh", "load", "push",
}

_LARAVEL_ROUTE_RE = re.compile(
    r"\b(?:Route|Router)::\s*(get|post|put|patch|delete|any|resource|match|options)\s*"
    r"\(\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)

_PHP_FLUENT_ROUTE_RE = re.compile(
    r"->\s*(get|post|put|patch|delete|any)\s*\(\s*['\"]([^'\"]+)['\"]",
    re.IGNORECASE)

_EXPRESS_ROUTE_RE = re.compile(
    r"\b(?:router|app|server|api|bp)\s*\.\s*(get|post|put|patch|delete|all|use)\s*"
    r"\(\s*['\"]([^'\"]+)['\"]", re.IGNORECASE)

_DJANGO_ROUTE_RE = re.compile(
    r"\b(?:path|re_path|url)\s*\(\s*(?:r)?['\"]([^'\"]+)['\"]")

_FLASK_ROUTE_RE = re.compile(
    r"@(?:app|bp|router|api|application)\.route\s*\(\s*['\"]([^'\"]+)['\"]([^)]{0,300})\)",
    re.IGNORECASE)

_LARAVEL_TARGET_RES = (
    re.compile(r"\[\s*([A-Za-z_][\w\\]*)\s*::\s*class\s*,\s*['\"](\w+)['\"]"),
    re.compile(r"['\"]([A-Za-z_][\w\\]*)\s*@\s*(\w+)['\"]"),
    re.compile(r"\b([A-Za-z_][\w\\]*)\s*::\s*class\b"),
)

_DJANGO_TARGET_RE = re.compile(r",\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)\s*[,)]")

_EXPRESS_TARGET_RE = re.compile(
    r",\s*([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)+)\s*[,)]")

_EXPRESS_FN_TARGET_RE = re.compile(r",\s*([A-Za-z_]\w*)\s*[,)]")

_PHP_INSTANCE_CALL_RE = re.compile(
    r"\$(?:this\s*->\s*\w+|\w+(?:\s*->\s*\w+)*)\s*->\s*([a-zA-Z_]\w*)\s*\(")

# ---------------------------------------------------------------------------
# Frontend call extraction -> route registration -> handler chain
# ---------------------------------------------------------------------------
def _extract_api_calls(added: str, path: str) -> list[tuple[str, str]]:
    """``(METHOD, url)`` pairs from literal HTTP call sites in added lines."""
    lang = _lang_for(path)
    calls: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(method: str | None, url: str | None) -> None:
        url = (url or "").strip().strip("`'\"")
        if not url or len(url) > 300:
            return
        if not re.match(r"^(?:/|api/|https?://|v\d+/|[\w@.-]+/)", url):
            return
        key = ((method or "*").upper(), url)
        if key not in seen:
            seen.add(key)
            calls.append(key)

    if lang == "js":
        for m in _JS_HTTP_METHOD_RE.finditer(added):
            add(_HTTP_METHOD_MAP.get(m.group(1).lower(), "*"), m.group(2))
        for m in _JS_FETCH_RE.finditer(added):
            opts = m.group(2) or ""
            mm = re.search(r"method\s*:\s*['\"`](\w+)['\"`]", opts, re.IGNORECASE)
            add(mm.group(1) if mm else "GET", m.group(1))
        for m in _JS_API_OBJECT_RE.finditer(added):
            body = m.group(1)
            um = re.search(r"url\s*:\s*['\"`]([^'\"`]+)['\"`]", body)
            if um:
                mm = re.search(r"method\s*:\s*['\"`](\w+)['\"`]", body, re.IGNORECASE)
                add(mm.group(1) if mm else "*", um.group(1))
        for m in _JS_API_NAMED_RE.finditer(added):
            add("*", m.group(1))
    elif lang == "php":
        for m in _PHP_HTTP_CALL_RE.finditer(added):
            add(_HTTP_METHOD_MAP.get(m.group(1).lower(), "*"), m.group(2))
        for m in _PHP_HTTP_FACADE_RE.finditer(added):
            add(m.group(1), m.group(2))
    elif lang == "python":
        for m in _PY_HTTP_CALL_RE.finditer(added):
            add(_HTTP_METHOD_MAP.get(m.group(1).lower(), "*"), m.group(2))
    for m in _API_DOCBLOCK_RE.finditer(added):
        add(m.group(1), m.group(2))
    return calls[:API_ROUTE_MAX_CALLS]

def _norm_url_segments(url: str) -> list[str]:
    """Path -> segment list; template/param segments collapse to ``*``."""
    u = url.strip().split("?", 1)[0].split("#", 1)[0].strip()
    if u.startswith(("http://", "https://")):
        parts = u.split("/", 3)
        u = parts[3] if len(parts) > 3 else ""
    u = u.strip()
    if not u:
        return []
    u = "/" + u.lstrip("/")
    segs: list[str] = []
    for raw in u.split("/"):
        s = raw.strip().lstrip("^").rstrip("$")
        if not s:
            continue
        if (re.search(r"[{}$<>*()\\]", s) or s.startswith(":")
                or re.match(r"^\(\?P?<", s)):
            segs.append("*")
        else:
            segs.append(s)
    return segs

def _path_variants(segs: list[str]) -> list[list[str]]:
    """Segment variants with and without ``/api`` or ``/api/vN`` prefixes."""
    variants = [segs]
    if segs and segs[0].lower() == "api":
        variants.append(segs[1:])
        if len(segs) > 2 and re.fullmatch(r"v\d+", segs[1], re.IGNORECASE):
            variants.append(segs[2:])
    return [v for v in variants if v]

def _segs_match(a: list[str], b: list[str]) -> bool:
    return len(a) == len(b) and all(
        x == "*" or y == "*" or x == y for x, y in zip(a, b))

def _method_compatible(call_method: str, route_method: str) -> bool:
    cm, rm = call_method.upper(), route_method.upper()
    return (cm == "*" or rm in _ANY_ROUTE_METHODS or cm == rm
            or (cm == "HEAD" and rm == "GET"))

def _laravel_target(window: str) -> tuple[str, str, str] | None:
    """``(kind, class, method)`` from the args after a Route:: path."""
    for rx in _LARAVEL_TARGET_RES[:2]:
        m = rx.search(window)
        if m:
            return ("php_class", m.group(1), m.group(2))
    m = _LARAVEL_TARGET_RES[2].search(window)
    if m:
        return ("php_class", m.group(1), "")
    return None

def _django_target(window: str) -> tuple[str, str, str] | None:
    """``(kind, module, func)`` from ``path('x/', views.func)`` args."""
    m = _DJANGO_TARGET_RE.search(window)
    if not m:
        return None
    parts = m.group(1).split(".")
    if parts[-1] == "as_view" and len(parts) >= 2:
        module = ".".join(parts[:-2])
        return ("py_classview", module, parts[-2])
    return ("py_module", ".".join(parts[:-1]), parts[-1])

def _express_target(window: str) -> tuple[str, str, str] | None:
    """``(kind, obj_or_fn, method)`` from Express route args."""
    m = _EXPRESS_TARGET_RE.search(window)
    if m:
        parts = [p.strip() for p in m.group(1).split(".")]
        return ("js_obj", parts[0], parts[-1])
    m = _EXPRESS_FN_TARGET_RE.search(window)
    if m:
        return ("js_fn", m.group(1), "")
    return None

def _flask_target(content: str, pos: int, args: str) -> tuple[str, str, str] | None:
    """Flask: function defined right after the decorator; methods= parsed."""
    window = content[pos:pos + 400]
    m = re.search(r"\bdef\s+([A-Za-z_]\w*)\s*\(", window)
    if not m:
        return None
    mm = re.search(r"methods\s*=\s*\[([^\]]*)\]", args, re.IGNORECASE)
    if mm:
        methods = re.findall(r"['\"](\w+)['\"]", mm.group(1))
        method = methods[0].upper() if len(methods) == 1 else "*"
    else:
        method = "GET"
    return ("py_samefile", method, m.group(1))

def _parse_route_registrations(content: str, path: str) -> list[dict]:
    """Route definitions in one file -> normalized match records."""
    suffix = PurePosixPath(path).suffix.lower()
    regs: list[dict] = []

    def line_of(pos: int) -> int:
        return content.count("\n", 0, pos) + 1

    def add(method: str, raw_path: str, pos: int, handler) -> None:
        segs = _norm_url_segments(raw_path)
        variants = _path_variants(segs)
        if not variants:
            return
        regs.append({
            "file": path, "line": line_of(pos), "method": method.upper(),
            "variants": variants, "handler": handler,
        })

    if suffix == ".php":
        for m in _LARAVEL_ROUTE_RE.finditer(content):
            verb = m.group(1).lower()
            method = ("*" if verb in ("any", "resource", "match")
                      else _HTTP_METHOD_MAP.get(verb, "*"))
            target = _laravel_target(content[m.end():m.end() + 400])
            if target:
                add(method, m.group(2), m.start(), target)
        for m in _PHP_FLUENT_ROUTE_RE.finditer(content):
            verb = m.group(1).lower()
            method = "*" if verb == "any" else _HTTP_METHOD_MAP.get(verb, "*")
            target = _laravel_target(content[m.end():m.end() + 400])
            if target:
                add(method, m.group(2), m.start(), target)
    elif suffix == ".py":
        for m in _DJANGO_ROUTE_RE.finditer(content):
            target = _django_target(content[m.end():m.end() + 300])
            if target:
                add("*", m.group(1), m.start(), target)
        for m in _FLASK_ROUTE_RE.finditer(content):
            target = _flask_target(content, m.end(), m.group(2))
            if target:
                kind, method, func = target
                add(method, m.group(1), m.start(), (kind, func, ""))
    else:
        for m in _EXPRESS_ROUTE_RE.finditer(content):
            verb = m.group(1).lower()
            method = "*" if verb in ("all", "use") else _HTTP_METHOD_MAP.get(verb, "*")
            target = _express_target(content[m.end():m.end() + 300])
            if target:
                add(method, m.group(2), m.start(), target)
    return regs

def _resolve_py_handler(backend, module: str) -> str | None:
    for cand in _candidate_paths("pymod:" + module, ""):
        if backend.exists(cand):
            return cand
    return backend.find_file(module.rsplit(".", 1)[-1] + ".py")

def _resolve_js_handler(backend, obj: str) -> list[str]:
    """Candidate files for an Express ``obj.method`` handler."""
    bases: list[str] = []
    for b in (obj, obj[:1].upper() + obj[1:] if obj else "", obj + "Controller"):
        if b and b not in bases:
            bases.append(b)
    found: list[str] = []
    for base in bases[:2]:
        for directory in ("controllers", "src/controllers", "app/controllers"):
            for ext in (".ts", ".js", ".tsx", ".jsx"):
                cand = f"{directory}/{base}{ext}"
                if backend.exists(cand) and cand not in found:
                    found.append(cand)
        if not found:
            for ext in (".ts", ".js"):
                hit = backend.find_file(base + ext)
                if hit and hit not in found:
                    found.append(hit)
                    break
    return found[:3]

def _js_function_excerpt(src: str, name: str) -> str | None:
    m = re.search(
        r"(?m)^[ \t]*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        + re.escape(name) + r"\s*\(", src)
    if not m:
        m = re.search(
            r"(?m)^[ \t]*(?:export\s+)?(?:const|let|var)\s+" + re.escape(name)
            + r"\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>", src)
    if not m:
        m = re.search(
            r"(?m)^[ \t]*(?:export\s+)?" + re.escape(name)
            + r"\s*=\s*(?:async\s+)?function\s*\(", src)
    return _bounded_excerpt(src, m.start()) if m else None

def _js_arrow_excerpt(src: str, method: str) -> str | None:
    m = re.search(
        r"(?m)^[ \t]*(?:export\s+)?" + re.escape(method)
        + r"\s*:\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>", src)
    return _bounded_excerpt(src, m.start()) if m else None

def _resolve_handler(backend, read_fn, reg: dict, route_content: str):
    """Resolve a route registration to ``(file, label, excerpt, callees)``."""
    kind, ref, method = reg["handler"]
    ctrl = ""
    src = ""
    excerpt = None
    label = ""

    if kind == "py_samefile":
        ctrl, src = reg["file"], route_content
        excerpt = _py_callable_excerpt(src, method)
        label = f"{PurePosixPath(ctrl).stem}.{method}"
    elif kind == "js_fn":
        ctrl, src = reg["file"], route_content
        excerpt = _js_function_excerpt(src, ref)
        label = f"{PurePosixPath(ctrl).stem}.{ref}"
    elif kind == "php_class":
        ctrl = _resolve_callee_path(backend, reg["file"], "php_class", ref, {}, {})
        if not ctrl:
            return None
        src = read_fn(ctrl) or ""
        if not src:
            return None
        candidates = [method] if method else ["__invoke", "index"]
        for cand in candidates:
            excerpt = _callee_excerpt(src, "php_class", ref, cand)
            if excerpt:
                method = cand
                break
        if not excerpt:
            return None
        short = ref.strip().lstrip("\\").rsplit("\\", 1)[-1]
        label = f"{short}::{method}"
    elif kind == "py_module":
        ctrl = _resolve_py_handler(backend, ref)
        if not ctrl:
            return None
        src = read_fn(ctrl) or ""
        if not src:
            return None
        excerpt = _callee_excerpt(src, "py_module", ref, method)
        if not excerpt:
            return None
        label = f"{ref}.{method}"
    elif kind == "py_classview":
        module, cls = ref, method
        candidates: list[str] = []
        if module:
            for cand in _candidate_paths("pymod:" + module, ""):
                candidates.append(cand)
        candidates.append(cls + ".py")
        for cand in ("views.py", "app/views.py", "src/views.py"):
            candidates.append(cand)
        ctrl = next((c for c in candidates if backend.exists(c)), "")
        if not ctrl:
            hit = backend.find_file(cls + ".py")
            ctrl = hit or ""
        if not ctrl:
            return None
        src = read_fn(ctrl) or ""
        if not src or not re.search(r"\bclass\s+" + re.escape(cls) + r"\b", src):
            return None
        for verb in ("post", "get", "put", "patch", "delete", "head"):
            excerpt = _py_callable_excerpt(src, verb)
            if excerpt:
                label = f"{cls}.{verb}"
                break
        if not excerpt:
            m = re.search(r"(?m)^[ \t]*class\s+" + re.escape(cls) + r"\b", src)
            excerpt = _bounded_excerpt(src, m.start(), 20) if m else None
            label = cls
        if not excerpt:
            return None
    elif kind == "js_obj":
        for cand in _resolve_js_handler(backend, ref):
            src = read_fn(cand) or ""
            if not src:
                continue
            excerpt = (_js_callable_excerpt(src, ref, method)
                       or _js_arrow_excerpt(src, method))
            if excerpt:
                ctrl = cand
                break
        if not excerpt:
            return None
        label = f"{ref}.{method}"
    else:
        return None

    callees = _route_callees(backend, read_fn, excerpt, ctrl, src)
    return ctrl, label, excerpt, callees

def _route_callees(backend, read_fn, excerpt: str, file_path: str,
                   file_src: str) -> list[tuple[str, str, str]]:
    """Up to ``API_ROUTE_MAX_EXCERPTS`` repo-local callees inside a handler."""
    lang = _lang_for(file_path)
    aliases = _php_use_alias_map(file_src) if lang == "php" else {}
    imports = _py_from_imports(file_src) if lang == "python" else {}
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for kind, ref, meth in _extract_callees(excerpt, file_path):
        if len(out) >= API_ROUTE_MAX_EXCERPTS:
            break
        try:
            cpath = _resolve_callee_path(
                backend, file_path, kind, ref, aliases, imports)
        except Exception:
            cpath = None
        if not cpath or cpath == file_path:
            continue
        key = (cpath, meth or kind)
        if key in seen:
            continue
        seen.add(key)
        src = read_fn(cpath)
        if not src:
            continue
        exc = _callee_excerpt(src, kind, ref, meth)
        if not exc:
            continue
        out.append((_callee_label(kind, ref, meth), cpath, exc))

    if lang == "php" and len(out) < API_ROUTE_MAX_EXCERPTS:
        # Instance calls `$svc->method(` / `$this->prop->method(` resolved
        # against classes the handler file imports.
        names: list[str] = []
        for m in _PHP_INSTANCE_CALL_RE.finditer(excerpt):
            name = m.group(1)
            if (name and name.lower() not in _CALLEE_SKIP_NAMES
                    and name.lower() not in _ROUTE_SKIP_METHODS
                    and name not in names):
                names.append(name)
        fqcn_list = list(dict.fromkeys(aliases.values()))
        emitted = {p for _, p, _ in out}
        for name in names[:6]:
            if len(out) >= API_ROUTE_MAX_EXCERPTS:
                break
            for fqcn in fqcn_list[:8]:
                if len(out) >= API_ROUTE_MAX_EXCERPTS:
                    break
                cands = _candidate_paths("phpns:" + fqcn, file_path)
                if file_path.startswith("backend/"):
                    cands += ["backend/" + c for c in cands]
                cpath = next((c for c in cands if backend.exists(c)), None)
                if not cpath or cpath == file_path or cpath in emitted:
                    continue
                src = read_fn(cpath)
                if not src:
                    continue
                if not re.search(r"function\s+" + re.escape(name) + r"\s*\(", src):
                    continue
                exc = _php_callable_excerpt(src, name)
                if not exc:
                    continue
                short = fqcn.rsplit("\\", 1)[-1]
                out.append((f"{short}::{name}", cpath, exc))
                emitted.add(cpath)
                break
    return out

def _route_fence(lang: str) -> str:
    return "```" + {"php": "php", "python": "python", "js": "javascript"}.get(lang, "")

def _format_route_block(call_url: str, call_method: str, reg: dict,
                        handler) -> str:
    ctrl, label, excerpt, callees = handler
    header = (f"FRONTEND CALL `{call_url}` (METHOD {call_method}) → "
              f"`{reg['file']}:{reg['line']}` → `{label}` (`{ctrl}`)")
    if callees:
        header += "".join(f" → calls `{l}` (`{p}`)" for l, p, _ in callees)
    fence = _route_fence(_lang_for(ctrl))
    parts = [header, fence + "\n" + excerpt + "\n```"]
    for clabel, cpath, cexc in callees:
        cfence = _route_fence(_lang_for(cpath))
        parts.append(f"`{clabel}` (`{cpath}`):\n" + cfence + "\n" + cexc + "\n```")
    return "\n\n".join(parts)

def _collect_api_route_context(backend, paths: Sequence[str],
                               added_contents: dict[str, str]) -> str:
    """Resolve frontend HTTP calls in added lines to backend handlers.

    Fail-open and fully bounded; ``""`` when nothing resolves.
    """
    calls: list[tuple[str, str, str]] = []
    seen_calls: set[tuple[str, str]] = set()
    for source_path in paths:
        added = added_contents.get(source_path)
        if not added:
            continue
        for method, url in _extract_api_calls(added, source_path):
            if (method, url) in seen_calls:
                continue
            seen_calls.add((method, url))
            calls.append((source_path, method, url))
    if not calls:
        return ""

    route_files = _route_files(backend)
    if not route_files:
        return ""

    reads = 0
    contents: dict[str, str | None] = {}

    def read_route(path: str) -> str | None:
        nonlocal reads
        if path in contents:
            return contents[path]
        if reads >= ROUTE_MAX_READS:
            return None
        reads += 1
        content = backend.read(path)
        contents[path] = content
        return content

    regs: list[dict] = []
    for rf in route_files:
        content = read_route(rf)
        if content:
            regs.extend(_parse_route_registrations(content, rf))
    if not regs:
        return ""

    blocks: list[str] = []
    total = 0
    used_routes: set[tuple[str, int]] = set()
    for _src, call_method, call_url in calls:
        if len(blocks) >= API_ROUTE_MAX_ROUTES or total >= API_ROUTE_MAX_CHARS:
            break
        call_variants = _path_variants(_norm_url_segments(call_url))
        if not call_variants:
            continue
        match = None
        for reg in regs:
            rkey = (reg["file"], reg["line"])
            if rkey in used_routes:
                continue
            if not _method_compatible(call_method, reg["method"]):
                continue
            if any(_segs_match(cv, rv)
                   for cv in call_variants for rv in reg["variants"]):
                match = reg
                break
        if not match:
            continue
        used_routes.add((match["file"], match["line"]))
        try:
            handler = _resolve_handler(
                backend, read_route, match,
                contents.get(match["file"], ""))
        except Exception:
            handler = None
        if not handler:
            continue
        block = _format_route_block(call_url, call_method, match, handler)
        if total + len(block) > API_ROUTE_MAX_CHARS:
            break
        blocks.append(block)
        total += len(block)

    if not blocks:
        return ""
    return (
        "API ROUTE CONTEXT (frontend HTTP calls in the added lines resolved "
        "to backend route registrations — verify method, params, auth, and "
        "the handler/service chain against these):\n" + "\n\n".join(blocks))
