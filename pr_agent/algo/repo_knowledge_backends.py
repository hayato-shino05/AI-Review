"""Backend selection and path helpers for the REPO KNOWLEDGE block.

Constants, the local-checkout filesystem backend, the provider-API backend,
and path-resolution helpers shared by the section builders, the orchestrator,
and ``verifier_repo_context``."""

from __future__ import annotations

import os
import posixpath
import re
from pathlib import Path, PurePosixPath
from typing import Any

from pr_agent.algo.setting_utils import _as_bool_setting, normalize_setting_list
from pr_agent.git_providers.git_provider import GitProvider
from pr_agent.log import get_logger

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
ENV_ROOT = "SHINO_REPO_KNOWLEDGE_ROOT"

MAX_CHANGED_FILES = 25          # source files analyzed per review

MAX_FILE_READS = 40             # total backend reads per build

MAX_FILE_BYTES = 400_000        # skip absurdly large files

ROUTE_FILE_READS = 6            # route files fetched for registration checks

MODEL_HINT_LINES = 40           # max excerpt lines per referenced model file

GITNEXUS_TIMEOUT_SECONDS = 6.0

GITNEXUS_MAX_SYMBOLS = 3

OUTPUT_MAX_CHARS = 16_000

_SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "coverage", ".next", "__pycache__"}

_SOURCE_EXTS = {
    ".php", ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue",
    ".go", ".rb", ".java", ".kt", ".rs", ".cs",
}

_PHP_EXT = ".php"

_ROUTE_CANDIDATES = (
    "routes/web.php", "routes/api.php", "routes.php", "config/routes.php",
    "config/routes.rb", "app/Http/routes.php",
    "app/urls.py", "urls.py", "app/routes.py", "routes.py",
    "src/routes", "routes/index.js", "routes/index.ts",
    "backend/routes/api.php", "backend/routes/web.php",
    "api/routes.php", "server/routes/index.js",
)

_ROUTE_DIR_CANDIDATES = ("routes", "app/routes", "src/routes", "backend/routes",
                         "api/routes", "server/routes")

_FILE_HEADER_RE = re.compile(r"^## File: '([^']+)'")

_ADDED_LINE_RE = re.compile(r"^\d+ \+(.*)$")

# ---------------------------------------------------------------------------
# Settings / gating
# ---------------------------------------------------------------------------
def _repo_slug(git_provider: Any) -> str:
    """Best-effort owner/repo slug for per-repo scoping."""
    for attr in ("repo_slug", "repo_full_name", "repo"):
        value = getattr(git_provider, attr, None)
        if isinstance(value, str) and "/" in value:
            return value.strip().strip("/")
    pr_url = ""
    try:
        pr_url = git_provider.get_pr_url() or ""
    except Exception:
        pass
    if not pr_url:
        pr_url = getattr(getattr(git_provider, "pr", None), "url", "") or ""
    try:
        from pr_agent.servers.review_upgrade import repo_slug_from_url

        return repo_slug_from_url(pr_url)
    except Exception:
        return ""

def is_enabled(git_provider: Any = None) -> bool:
    """``pr_reviewer.repo_context_enabled`` (default True) with per-repo scoping.

    ``repo_context_repos`` is an allowlist of owner/repo slugs (empty = all
    repos); ``repo_context_exclude_repos`` is a denylist that wins over both.
    """
    try:
        from pr_agent.algo import repo_knowledge as _rk
        section = _rk.get_settings().pr_reviewer
    except Exception:
        return True
    if not _as_bool_setting(section.get("repo_context_enabled", True), True):
        return False
    slug = _repo_slug(git_provider) if git_provider is not None else ""
    exclude = {s.lower() for s in normalize_setting_list(section.get("repo_context_exclude_repos"))}
    if slug and slug.lower() in exclude:
        return False
    include = {s.lower() for s in normalize_setting_list(section.get("repo_context_repos"))}
    if include and (not slug or slug.lower() not in include):
        return False
    return True

def _rk_bool(name: str, default: bool) -> bool:
    """Boolean ``pr_reviewer`` setting; default on any lookup failure."""
    try:
        from pr_agent.algo import repo_knowledge as _rk
        return _as_bool_setting(_rk.get_settings().pr_reviewer.get(name, default), default)
    except Exception:
        return default

# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------
class _FsBackend:
    """Read-only view over a local checkout."""

    def __init__(self, root: Path):
        self.root = root

    def exists(self, path: str) -> bool:
        try:
            return (self.root / path).is_file()
        except OSError:
            return False

    def read(self, path: str, max_bytes: int = MAX_FILE_BYTES) -> str | None:
        try:
            file_path = self.root / path
            if not file_path.is_file() or file_path.stat().st_size > max_bytes:
                return None
            with open(file_path, encoding="utf-8", errors="replace") as fh:
                return fh.read(max_bytes)
        except OSError:
            return None

    def list_dir(self, path: str) -> list[str] | None:
        try:
            directory = self.root / path
            if not directory.is_dir():
                return None
            return sorted(
                str((Path(path) / name).as_posix())
                for name in os.listdir(directory)
                if (directory / name).is_file()
            )
        except OSError:
            return None

    def find_file(self, basename: str, max_depth: int = 6) -> str | None:
        """Bounded basename search; skips vendored/generated trees."""
        target = basename.lower()
        stack = [(self.root, 0)]
        visited = 0
        while stack and visited < 20000:
            directory, depth = stack.pop()
            try:
                entries = list(os.scandir(directory))
            except OSError:
                continue
            for entry in entries:
                visited += 1
                if visited > 20000:
                    return None
                if entry.name in _SKIP_DIRS or entry.name.startswith("."):
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        if entry.name.lower() == target:
                            return str(Path(entry.path).relative_to(self.root).as_posix())
                    elif entry.is_dir(follow_symlinks=False) and depth < max_depth:
                        stack.append((Path(entry.path), depth + 1))
                except OSError:
                    continue
        return None

def _make_api_backend(git_provider: Any):
    """Wrap provider file APIs; None when the provider cannot read files."""
    if not callable(getattr(type(git_provider), "get_repo_file_content", None)):
        return None
    base = GitProvider.get_repo_file_content
    if getattr(type(git_provider), "get_repo_file_content", None) is base:
        return None

    class _ApiBackend:
        def __init__(self, provider):
            self.provider = provider
            self.reads = 0

        def _fetch(self, path: str) -> str | None:
            if self.reads >= MAX_FILE_READS:
                return None
            self.reads += 1
            try:
                content = self.provider.get_repo_file_content(path)
            except Exception as e:
                get_logger().debug(f"repo_knowledge: fetch failed for {path}: {type(e).__name__}")
                return None
            return content if isinstance(content, str) and content else None

        def exists(self, path: str) -> bool:
            return self._fetch(path) is not None

        def read(self, path: str, max_bytes: int = MAX_FILE_BYTES) -> str | None:
            content = self._fetch(path)
            return content[:max_bytes] if content else None

        def list_dir(self, path: str) -> list[str] | None:
            try:
                entries = self.provider.list_repo_directory(path)
            except Exception:
                return None
            if not isinstance(entries, list):
                return None
            return [e for e in entries if isinstance(e, str)]

        def find_file(self, basename: str, max_depth: int = 4) -> str | None:
            # API listings are single-level; probe a small set of likely roots.
            for directory in ("", "app", "src", "lib", "app/Models", "app/Http/Controllers"):
                entries = self.list_dir(directory) if directory else None
                if entries is None:
                    continue
                for entry in entries:
                    if PurePosixPath(entry).name.lower() == basename.lower():
                        return entry
            return None

    return _ApiBackend(git_provider)

def _local_repo_root(git_provider: Any) -> Path | None:
    override = os.environ.get(ENV_ROOT, "").strip()
    candidates = []
    if override:
        candidates.append(Path(override).expanduser())
    for attr in ("repo_path", "repo_root", "local_repo_path"):
        value = getattr(git_provider, attr, None)
        if value:
            candidates.append(Path(value))
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate.resolve()
        except OSError:
            continue
    return None

# ---------------------------------------------------------------------------
# Reference extraction helpers / path resolution
# ---------------------------------------------------------------------------
def _is_source_path(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() in _SOURCE_EXTS

def _added_contents_by_path(diff_text: str) -> dict[str, str]:
    """Map ``## File: 'path'`` sections to their added (``+``) lines.

    Used as fallback content for files absent on the base ref (PR-added files),
    whose references still need checking against the repository.
    """
    out: dict[str, list[str]] = {}
    current: str | None = None
    for line in (diff_text or "").splitlines():
        header = _FILE_HEADER_RE.match(line)
        if header:
            current = header.group(1).strip()
            out.setdefault(current, [])
            continue
        if current is None:
            continue
        added = _ADDED_LINE_RE.match(line)
        if added:
            out[current].append(added.group(1))
    return {p: "\n".join(lines) for p, lines in out.items() if lines}

def _lang_for(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == _PHP_EXT:
        return "php"
    if suffix == ".py":
        return "python"
    if suffix in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue"):
        return "js"
    return "other"

def _candidate_paths(target: str, source_path: str) -> list[str]:
    """Map an import/require target to plausible repo-relative paths."""
    source_dir = str(PurePosixPath(source_path).parent)
    if source_dir == ".":
        source_dir = ""
    candidates: list[str] = []

    if target.startswith("phpns:"):
        ns = target[len("phpns:"):]
        parts = [p for p in ns.split("\\") if p]
        if not parts:
            return candidates
        # PSR-4-ish: first namespace segment usually maps to a top-level dir.
        tail = "/".join(parts[1:]) if len(parts) > 1 else ""
        roots = [parts[0].lower(), parts[0]]
        for root in roots:
            if tail:
                candidates.append(f"{root}/{tail}.php")
            candidates.append(f"{root}/{parts[-1]}.php")
        # Laravel convention: App\ -> app/
        if parts[0] == "App":
            candidates.insert(0, f"app/{tail}.php" if tail else f"app/{parts[-1]}.php")
        return candidates

    if target.startswith("pymod:"):
        dotted = target[len("pymod:"):]
        rel = dotted.replace(".", "/")
        candidates.append(rel + ".py")
        candidates.append(rel + "/__init__.py")
        return candidates

    # Bare JS/PHP relative or aliased specifier.
    dir_relative = target.startswith("dir:")
    spec = target[4:] if dir_relative else target
    if dir_relative or spec.startswith(("./", "../")):
        base = posixpath.normpath(posixpath.join(source_dir, spec.lstrip("/")))
    elif spec.startswith(("~/", "@/")):
        base = "src/" + spec[2:]
    elif "/" not in spec and not spec.endswith(_PHP_EXT):
        return candidates  # bare package name — vendor concern, not repo file
    else:
        base = spec
    base = base.lstrip("/")
    if PurePosixPath(base).suffix.lower() in _SOURCE_EXTS:
        exts: tuple[str, ...] = ("",)
    else:
        exts = ("", ".php", ".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs",
                ".rb", ".go", ".java", "/index.php", "/index.js", "/index.ts")
    for ext in exts:
        normalized = posixpath.normpath(base + ext)
        if normalized.startswith("..") or normalized.startswith("/"):
            continue
        if normalized not in candidates:
            candidates.append(normalized)
    return candidates

def _class_candidates(class_name: str, source_path: str) -> list[str]:
    """Plausible definition paths for a referenced class name."""
    candidates: list[str] = []
    source_dir = str(PurePosixPath(source_path).parent)
    # Same namespace/dir convention: Models referenced from Controllers.
    for root in ("app/Models", "app/Model", "app", "src", "lib", "app/Http/Controllers"):
        candidates.append(f"{root}/{class_name}{_PHP_EXT}")
    # Python/Java-style: snake or same-name module near the importer.
    if source_dir:
        candidates.append(f"{source_dir}/{class_name}{_PHP_EXT}")
    # basename search fallback is handled by backend.find_file().
    return candidates

def _route_files(backend) -> list[str]:
    found: list[str] = []
    for candidate in _ROUTE_CANDIDATES:
        if backend.exists(candidate):
            found.append(candidate)
    for directory in _ROUTE_DIR_CANDIDATES:
        entries = backend.list_dir(directory)
        if entries:
            found.extend(e for e in entries if _is_source_path(e))
    # dedup, cap
    seen = set()
    result = []
    for path in found:
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result[:ROUTE_FILE_READS]
