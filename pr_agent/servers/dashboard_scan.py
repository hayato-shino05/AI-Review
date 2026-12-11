"""Dashboard codebase scan + structural wiki endpoints.

``_SCAN_CACHE`` lives in the root namespace; ``_wiki_llm_pages`` is resolved
through ``_dash`` at call time so the tests can patch/stub it there.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse

from pr_agent.servers import dashboard as _dash
from pr_agent.servers.dashboard_memory import _memory_root

# ---------- codebase scan + wiki (structural, GitNexus-ready) ----------

_SCAN_EXCLUDE_DIRS = {
    ".git", "node_modules", "venv", ".venv", "env", ".env", "__pycache__",
    "dist", "build", ".next", ".nuxt", "target", "out", ".idea", ".vscode",
    ".harness-core", ".agents", "tmp", "coverage", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "vendor",
}
_SCAN_TEXT_EXT = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb",
    ".php", ".cs", ".cpp", ".c", ".h", ".hpp", ".swift", ".kt", ".scala",
    ".sh", ".bash", ".ps1", ".sql", ".html", ".css", ".scss", ".vue",
    ".svelte", ".lua", ".pl", ".r", ".m", ".mm", ".ex", ".exs", ".erl",
    ".hs", ".ml", ".fs", ".dart", ".proto", ".toml", ".yaml", ".yml",
    ".ini", ".cfg", ".conf", ".env.example", ".md",
}
_SCAN_MAX_FILE = 512 * 1024
_SCAN_MAX_FILES = 20000

_SCAN_RULES = [
    # (rule_id, severity, compiled regex, languages-or-None)
    ("eval-call", "high",
     re.compile(r"\b(?:eval|exec)\s*\("), {".py", ".js", ".jsx", ".ts", ".tsx"}),
    ("sql-string-interp", "high",
     re.compile(r'(?:execute|executemany|raw|query)\s*\(\s*f["\']'
                r'|format\s*\(\s*["\'][^"\']*(?:SELECT|INSERT|UPDATE|DELETE)',
                re.IGNORECASE), None),
    ("shell-true", "medium",
     re.compile(r"\bshell\s*=\s*True\b"), {".py"}),
    ("pickle-load", "high",
     re.compile(r"\bpickle\.(?:loads?|Unpickler)\s*\("), None),
    ("md5-sha1", "medium",
     re.compile(r"hashlib\.(?:md5|sha1)\s*\("), {".py"}),
    ("hardcoded-secret", "high",
     re.compile(r'(?:api[_-]?key|secret|passwd|password|token)\s*[:=]\s*'
                r'["\'][A-Za-z0-9_\-+/=]{20,}["\']', re.IGNORECASE), None),
    ("innerhtml-xss", "medium",
     re.compile(r"\.innerHTML\s*=[^=]"), {".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte", ".html"}),
    ("dangerously-set", "high",
     re.compile(r"dangerouslySetInnerHTML"), {".js", ".jsx", ".ts", ".tsx"}),
    ("console-log", "low",
     re.compile(r"\bconsole\.(?:log|debug|info)\s*\("),
     {".js", ".jsx", ".ts", ".tsx"}),
    ("bare-except", "medium",
     re.compile(r"^\s*except\s*:\s*(?:#.*)?$", re.MULTILINE), {".py"}),
    ("broad-except-pass", "low",
     re.compile(r"except\s+(?:Exception|BaseException)[^\n]*:\s*\n\s*pass\b"),
     {".py"}),
    ("todo-fixme", "low",
     re.compile(r"\b(?:TODO|FIXME|HACK|XXX)\b"),
     {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".java", ".rb"}),
    ("debug-print", "low",
     re.compile(r"^\s*print\s*\("), {".py"}),
    ("hardcoded-ip", "low",
     re.compile(r"""["'](?:\d{1,3}\.){3}\d{1,3}(?::\d+)?["']"""), None),
    ("http-url", "low",
     re.compile(r"""["']http://(?!localhost|127\.0\.0\.1)[^"']+["']"""), None),
]

_SCAN_CACHE_TTL = 300.0


def _scan_root() -> Path:
    env = os.environ.get("AI_REVIEW_SCAN_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return _dash._REPO_ROOT


def _scan_roots() -> list[Path]:
    """Allowed scan roots: ``AI_REVIEW_SCAN_ROOTS`` (comma-separated) wins,
    then ``AI_REVIEW_SCAN_ROOT``, then the service repo root. Only existing
    directories are returned; the first entry is the default."""
    roots: list[Path] = []
    env_multi = os.environ.get("AI_REVIEW_SCAN_ROOTS", "")
    for raw in env_multi.split(","):
        raw = raw.strip()
        if raw:
            p = Path(raw).expanduser().resolve()
            if p.is_dir() and p not in roots:
                roots.append(p)
    if not roots:
        env = os.environ.get("AI_REVIEW_SCAN_ROOT")
        if env:
            p = Path(env).expanduser().resolve()
            if p.is_dir():
                roots.append(p)
    if not roots:
        roots.append(_dash._REPO_ROOT)
    return roots


def _resolve_scan_root(requested: str | None) -> Path | None:
    """Resolve a ``?root=`` parameter against the allowed list (fail closed)."""
    allowed = _scan_roots()
    if not requested:
        return allowed[0]
    req = Path(requested).expanduser().resolve()
    for p in allowed:
        if req == p:
            return p
    return None


def _iter_scan_files(root: Path):
    stack = [root]
    seen = 0
    while stack and seen < _SCAN_MAX_FILES:
        d = stack.pop()
        try:
            entries = list(d.iterdir())
        except OSError:
            continue
        for p in entries:
            try:
                if p.is_dir():
                    if p.name not in _SCAN_EXCLUDE_DIRS and not p.name.startswith(".git"):
                        stack.append(p)
                elif p.is_file():
                    seen += 1
                    yield p
            except OSError:
                continue


def _run_codebase_scan(root: Path | None = None) -> dict:
    root = root or _scan_root()
    findings = []
    files_scanned = 0
    t0 = time.time()
    for p in _iter_scan_files(root):
        ext = p.suffix.lower()
        if ext not in _SCAN_TEXT_EXT and p.name.lower() not in ("dockerfile", "makefile"):
            continue
        try:
            if p.stat().st_size > _SCAN_MAX_FILE:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files_scanned += 1
        rel = str(p.relative_to(root)).replace("\\", "/")
        lines = text.splitlines()
        for rule_id, sev, rx, langs in _SCAN_RULES:
            if langs and ext not in langs:
                continue
            for i, line in enumerate(lines, 1):
                if rx.search(line):
                    findings.append({
                        "rule": rule_id, "severity": sev,
                        "file": rel, "line": i,
                        "snippet": line.strip()[:200],
                    })
    by_sev = Counter(f["severity"] for f in findings)
    by_rule = Counter(f["rule"] for f in findings)
    return {
        "root": str(root), "root_name": root.name,
        "files_scanned": files_scanned,
        "findings_total": len(findings),
        "by_severity": dict(by_sev),
        "by_rule": dict(by_rule.most_common()),
        "findings": findings[:5000],
        "duration_ms": int((time.time() - t0) * 1000),
        "generated_at": datetime.now(UTC).isoformat(),
    }


@_dash.router.get("/api/dashboard/scan")
async def codebase_scan(request: Request):
    # ?roots=1 -> liệt kê các root được phép (cho picker ở UI)
    if request.query_params.get("roots") == "1":
        return JSONResponse({
            "roots": [{"name": p.name or str(p), "path": str(p)} for p in _scan_roots()],
            "default": str(_scan_roots()[0]),
        })
    root = _resolve_scan_root(request.query_params.get("root"))
    if root is None:
        return JSONResponse({"error": "root_not_allowed"}, status_code=403)
    fresh = request.query_params.get("fresh") == "1"
    cache_key = str(root)
    cache = _dash._SCAN_CACHE.setdefault(cache_key, {"ts": 0.0, "payload": None})
    now = time.time()
    if not fresh and cache["payload"] and now - cache["ts"] < _SCAN_CACHE_TTL:
        return JSONResponse(cache["payload"])
    payload = await asyncio.to_thread(_run_codebase_scan, root)
    cache["ts"] = now
    cache["payload"] = payload
    return JSONResponse(payload)


_WIKI_PAYLOAD_TTL_S = 60.0
_wiki_payload_cache: dict = {"ts": 0.0, "payload": None}


def _wiki_payload() -> dict:
    """Repo tree digest for wiki stats/context — TTL-cached; the walk is O(repo)."""
    now = time.time()
    if _wiki_payload_cache["payload"] and now - _wiki_payload_cache["ts"] < _WIKI_PAYLOAD_TTL_S:
        return _wiki_payload_cache["payload"]
    payload = _wiki_payload_uncached()
    _wiki_payload_cache["ts"] = now
    _wiki_payload_cache["payload"] = payload
    return payload


def _wiki_payload_uncached() -> dict:
    root = _scan_root()
    dirs = {}
    file_count = 0
    langs = Counter()
    readme = None
    for p in _iter_scan_files(root):
        try:
            rel = p.relative_to(root)
        except ValueError:
            continue
        file_count += 1
        if p.suffix:
            langs[p.suffix.lower()] += 1
        top = rel.parts[0] if len(rel.parts) > 1 else "(root)"
        dirs[top] = dirs.get(top, 0) + 1
        if readme is None and p.name.lower().startswith("readme") and p.suffix.lower() in (".md", ".markdown", ""):
            try:
                readme = p.read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                pass
    gitnexus_indexed = (root / ".gitnexus").exists()
    codegraph_indexed = (root / ".codegraph").exists()
    return {
        "root": str(root), "root_name": root.name,
        "file_count": file_count,
        "dir_count": len([d for d in dirs if d != "(root)"]),
        "top_dirs": sorted(dirs.items(), key=lambda kv: -kv[1])[:30],
        "top_langs": langs.most_common(12),
        "readme": readme,
        "gitnexus_indexed": gitnexus_indexed,
        "codegraph_indexed": codegraph_indexed,
        "generated_at": datetime.now(UTC).isoformat(),
    }


# ---------- wiki: persisted docs + on-demand generation ----------

_WIKI_MAX_TREE = 400
_WIKI_MANIFESTS = (
    "package.json", "pyproject.toml", "requirements.txt", "setup.py",
    "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "composer.json",
    "Gemfile", "Dockerfile", "docker-compose.yml",
)
_WIKI_LLM_TIMEOUT = 300.0


def _wiki_store_dir() -> Path:
    return _memory_root() / "wiki"


def _wiki_doc_path(repo_name: str) -> Path | None:
    try:
        from pr_agent.algo.repo_memory import safe_repo_stem
        stem = safe_repo_stem(repo_name)
    except Exception:
        stem = None
    if not stem:
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(repo_name)).strip(".") or None
    if not stem:
        return None
    return _wiki_store_dir() / f"{stem}.json"


def _wiki_load(repo_name: str) -> dict | None:
    path = _wiki_doc_path(repo_name)
    if not path or not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) and doc.get("pages") else None
    except Exception:
        return None


def _wiki_save(repo_name: str, doc: dict) -> bool:
    path = _wiki_doc_path(repo_name)
    if not path:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _wiki_index() -> dict[str, dict]:
    """repo name -> {updated_at, pages, generator} for every saved wiki."""
    out: dict[str, dict] = {}
    d = _wiki_store_dir()
    if not d.is_dir():
        return out
    for p in d.glob("*.json"):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            name = str(doc.get("repo") or "")
            if name:
                out[name] = {
                    "updated_at": doc.get("updated_at") or doc.get("generated_at") or "",
                    "pages": len(doc.get("pages") or []),
                    "generator": doc.get("generator") or "",
                }
        except Exception:
            continue
    return out


def _wiki_repo_list() -> list[dict]:
    """Distinct repos seen in review runs, most recently active first."""
    agg: dict[str, dict] = {}
    for r in _dash._read_review_runs():
        name = str(r.get("repo") or "").strip()
        if not name:
            continue
        a = agg.setdefault(name, {"name": name, "reviews": 0, "last_seen": ""})
        a["reviews"] += 1
        ts = str(r.get("ts") or r.get("run_at") or "")
        if ts > a["last_seen"]:
            a["last_seen"] = ts
    repos = sorted(agg.values(), key=lambda a: a["last_seen"], reverse=True)
    root = _scan_root()
    repos.insert(0, {
        "name": root.name, "local": True, "reviews": 0, "last_seen": "",
        "path": str(root),
    })
    idx = _wiki_index()
    for r in repos:
        meta = idx.get(r["name"])
        if meta:
            r.update({"has_wiki": True, "wiki_updated_at": meta["updated_at"],
                      "wiki_pages": meta["pages"], "wiki_generator": meta["generator"]})
        else:
            r["has_wiki"] = False
    return repos[:200]


def _wiki_context(root: Path) -> dict:
    """Cheap repo digest fed to the wiki generator: tree + README + manifests."""
    tree, readme, manifests = [], None, {}
    for p in _iter_scan_files(root):
        try:
            rel = str(p.relative_to(root)).replace("\\", "/")
        except ValueError:
            continue
        name = p.name.lower()
        if len(tree) < _WIKI_MAX_TREE and (p.suffix.lower() in _SCAN_TEXT_EXT
                                           or name in _WIKI_MANIFESTS
                                           or name.startswith("readme")):
            tree.append(rel)
        if readme is None and name.startswith("readme") and p.suffix.lower() in (".md", ".markdown", ""):
            try:
                readme = p.read_text(encoding="utf-8", errors="replace")[:8000]
            except OSError:
                pass
        if name in _WIKI_MANIFESTS and name not in manifests and len(manifests) < 8:
            try:
                if p.stat().st_size <= 20000:
                    manifests[name] = p.read_text(encoding="utf-8", errors="replace")[:4000]
            except OSError:
                pass
    stats = _wiki_payload()
    return {"tree": tree, "readme": readme, "manifests": manifests, "stats": stats}


def _slugify_heading(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return s or "page"


def _parse_wiki_markdown(text: str, repo_name: str) -> list[dict]:
    """Split an LLM markdown wiki into pages on '## ' headings."""
    text = (text or "").strip()
    if not text:
        return []
    pages: list[dict] = []
    # Everything before the first '## ' is the intro/overview page.
    parts = re.split(r"(?m)^##\s+", text)
    intro = parts[0].strip()
    if intro:
        # Drop a leading '# Title' line — it duplicates the repo name.
        intro = re.sub(r"\A#\s+[^\n]*\n?", "", intro).strip()
        if len(intro) > 40:
            pages.append({"id": "overview", "title": "Overview", "content": intro[:16000]})
    for part in parts[1:]:
        nl = part.find("\n")
        title = (part[:nl] if nl >= 0 else part).strip()[:120] or "Section"
        body = part[nl + 1:].strip() if nl >= 0 else ""
        if not body:
            continue
        pages.append({"id": _slugify_heading(title), "title": title,
                      "content": body[:16000]})
        if len(pages) >= 24:
            break
    # De-dupe ids.
    seen: dict[str, int] = {}
    for pg in pages:
        n = seen.get(pg["id"], 0)
        seen[pg["id"]] = n + 1
        if n:
            pg["id"] = f"{pg['id']}-{n + 1}"
    return pages


def _wiki_structural_pages(ctx: dict) -> list[dict]:
    """Deterministic fallback wiki when no LLM is reachable."""
    st = ctx["stats"]
    pages = []
    readme = (ctx.get("readme") or "").strip()
    overview = []
    if readme:
        overview.append(readme[:6000])
    overview.append(
        f"Repository `{st['root_name']}` contains {st['file_count']} files across "
        f"{st['dir_count']} directories. Primary languages: "
        + ", ".join(l for l, _ in st["top_langs"][:6] or [("—", 0)]) + ".")
    pages.append({"id": "overview", "title": "Overview",
                  "content": "\n\n".join(overview)})
    dirs = st["top_dirs"]
    if dirs:
        rows = "\n".join(f"| `{n}` | {c} |" for n, c in dirs[:25])
        pages.append({"id": "structure", "title": "Repository structure",
                      "content": "| Directory | Files |\n|---|---|\n" + rows})
    langs = st["top_langs"]
    if langs:
        rows = "\n".join(f"| {l} | {c} |" for l, c in langs[:15])
        pages.append({"id": "languages", "title": "Languages & components",
                      "content": "| Extension | Files |\n|---|---|\n" + rows})
    return pages


async def _wiki_llm_pages(ctx: dict, repo_name: str) -> list[dict]:
    from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
    from pr_agent.algo.utils import get_model

    st = ctx["stats"]
    manifests = "\n\n".join(f"### {k}\n```\n{v[:3000]}\n```"
                             for k, v in list(ctx["manifests"].items())[:6])
    user = (
        f"Repository: {repo_name}\n"
        f"Root name: {st['root_name']}\n"
        f"Files: {st['file_count']} · Directories: {st['dir_count']}\n"
        f"Top languages: {', '.join(l for l, _ in st['top_langs'][:10])}\n"
        f"Top directories: {', '.join(n for n, _ in st['top_dirs'][:20])}\n\n"
        f"README:\n{(ctx.get('readme') or '(none)')[:6000]}\n\n"
        f"Manifests:\n{manifests or '(none)'}\n\n"
        f"File tree (first {len(ctx['tree'])} entries):\n"
        + "\n".join(ctx["tree"][:_WIKI_MAX_TREE])
    )
    system = (
        "You are a documentation engine writing a codebase wiki. Output GitHub-"
        "flavoured markdown only — no preamble, no commentary. Structure the wiki "
        "as pages: start every page with a '## <Page Title>' heading (H2). Cover "
        "the sections that fit THIS repository — typically: Overview & purpose, "
        "Architecture & directory layout, Core features/modules, Data & state, "
        "APIs / backend systems, Frontend / UI, Security, Testing, Deployment & "
        "infrastructure, Extensibility. Adapt titles and coverage to what the "
        "tree actually contains; skip sections with no evidence. Each page: "
        "concise prose (2-4 short paragraphs), markdown tables for structured "
        "facts (stacks, env vars, commands), fenced code blocks for examples. "
        "Cite sources inline as 'Sources: path:line-range' when referencing "
        "specific files. Never invent files, APIs, or features not evidenced by "
        "the tree, README, or manifests. Aim for ~8-14 pages."
    )
    handler = LiteLLMAIHandler()
    response, _fr = await asyncio.wait_for(
        handler.chat_completion(
            model=get_model("model"), system=system, user=user,
            temperature=0.2),
        timeout=_WIKI_LLM_TIMEOUT)
    pages = _parse_wiki_markdown(response or "", repo_name)
    if len(pages) < 2:
        return []
    return pages


async def _wiki_generate_doc(repo_name: str) -> dict:
    """Build (LLM) or fall back to (structural) wiki pages for the local repo."""
    root = _scan_root()
    ctx = await asyncio.to_thread(_wiki_context, root)
    stats = ctx["stats"]
    now = datetime.now(UTC).isoformat()
    generator, model = "structural", ""
    try:
        pages = await _dash._wiki_llm_pages(ctx, repo_name)
        if pages:
            generator = "llm"
            try:
                from pr_agent.algo.utils import get_model
                model = get_model("model")
            except Exception:
                pass
    except Exception:
        pages = []
    if not pages:
        pages = _wiki_structural_pages(ctx)
    doc = {
        "version": 1,
        "repo": repo_name,
        "root": str(root),
        "root_name": stats["root_name"],
        "generator": generator,
        "model": model,
        "generated_at": now,
        "updated_at": now,
        "stats": {
            "file_count": stats["file_count"],
            "dir_count": stats["dir_count"],
            "top_langs": stats["top_langs"],
            "top_dirs": stats["top_dirs"],
            "readme": ctx.get("readme"),
        },
        "gitnexus_indexed": stats["gitnexus_indexed"],
        "codegraph_indexed": stats["codegraph_indexed"],
        "pages": pages,
    }
    _wiki_save(repo_name, doc)
    return doc


def _wiki_local_names() -> set[str]:
    root = _scan_root()
    return {root.name, "local", str(root)}


@_dash.router.get("/api/dashboard/wiki")
async def wiki_view(request: Request):
    repo = request.query_params.get("repo")
    if repo:
        if repo in _wiki_local_names():
            name = _scan_root().name
            doc = await asyncio.to_thread(_wiki_load, name)
            if doc:
                # Refresh index badges so a fresh GitNexus/CodeGraph index shows up.
                try:
                    fresh = await asyncio.to_thread(_wiki_payload)
                    doc["gitnexus_indexed"] = fresh["gitnexus_indexed"]
                    doc["codegraph_indexed"] = fresh["codegraph_indexed"]
                except Exception:
                    pass
                return JSONResponse({**doc, "available": True, "generated": True})
            stats = await asyncio.to_thread(_wiki_payload)
            return JSONResponse({
                "repo": name, "available": True, "generated": False,
                "stats": stats,
            })
        doc = await asyncio.to_thread(_wiki_load, repo)
        if doc:
            return JSONResponse({**doc, "available": True, "generated": True})
        # Remote repos need a GitNexus index — not set up yet.
        return JSONResponse({
            "repo": repo, "available": False,
            "reason": "gitnexus_required",
        })
    return JSONResponse({
        "repos": await asyncio.to_thread(_wiki_repo_list),
        "generated_at": datetime.now(UTC).isoformat(),
    })


@_dash.router.post("/api/dashboard/wiki/generate")
async def wiki_generate(request: Request):
    """Generate (or regenerate = sync) the wiki for the local repo and persist
    it under ``repo_memory/wiki/``. Remote repos require a GitNexus index."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    repo = str((body or {}).get("repo") or "")
    if repo and repo not in _wiki_local_names():
        return JSONResponse({"ok": False, "repo": repo,
                             "error": "gitnexus_required"})
    name = _scan_root().name
    doc = await _wiki_generate_doc(name)
    return JSONResponse({**doc, "ok": True, "generated": True})
