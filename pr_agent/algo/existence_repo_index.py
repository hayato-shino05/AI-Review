"""Read-only repository view (``_RepoIndex``) over a local checkout.

File set, composer PSR-4 map, bounded git-grep probes and the TTL disk cache
plumbing. Owned solely by this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from pr_agent.log import get_logger

from .existence_index_cache import (
    _index_cache_ttl,
    _prune_cache_root,
    _strip_url_credentials,
)
from .existence_rules import _DEF_TEMPLATE, _SKIP_WALK_DIRS, GIT_TIMEOUT_SECONDS

def _git_out(root: Any, *args: str) -> str:
    """stdout of a bounded ``git -C root`` call; "" on any failure."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        if proc.returncode == 0:
            return (proc.stdout or "").strip()
    except Exception:
        pass
    return ""

class _RepoIndex:
    """Read-only view over a local checkout: file set, composer PSR-4 map,
    symbol-definition grep and whole-repo mention grep. All probes are bounded
    and fail soft â€” a failed grep reports 'not found', which callers must
    treat as unverifiable rather than proof of absence for borderline kinds."""

    def __init__(self, root: str | Path, cache_root: str | Path | None = None):
        self.root = Path(root)
        self._cache_root = Path(cache_root) if cache_root is not None else None
        self._files: set[str] | None = None
        self._psr4: list[tuple[str, str]] | None = None
        self._psr4_loaded = False
        self._def_cache: dict[str, bool] = {}
        self._mention_cache: dict[str, bool] = {}
        # P3.8 disk-cache state: 0 = not tried, 1 = loaded, 2 = unavailable.
        self._persist_state = 0
        self._identity_done = False
        self._identity_key: str | None = None
        self._extra_files: set[str] = set()

    # -- file set ---------------------------------------------------------
    def _load_files(self) -> set[str]:
        self._load_persisted()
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

    def read_file(self, rel_path: str, max_bytes: int = 200_000) -> str | None:
        """Bounded UTF-8 read of a repo-relative file; None on any problem."""
        try:
            path = self.root / str(rel_path)
            if not path.is_file() or path.stat().st_size > max_bytes:
                return None
            text = path.read_text(encoding="utf-8", errors="replace")
            if "\x00" in text[:8192]:
                return None
            return text[:max_bytes]
        except Exception:
            return None

    def add_files(self, paths: Iterable[str]) -> None:
        """Union extra repo-relative paths (e.g. files the PR itself adds)
        into the file set so references to them do not false-positive."""
        files = self._load_files()
        for p in paths:
            p = str(p or "").strip().lstrip("/")
            if p:
                files.add(p)
                self._extra_files.add(p)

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
        # file's directory â€” add that variant as a fallback.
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
        self._load_persisted()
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
        (vendor/framework code) â€” callers treat that as unverifiable."""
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
        (migrations, schema, models, comments â€” any tracked file)."""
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

    # -- disk persistence (P3.8) -------------------------------------------
    def _cache_root_path(self) -> Path:
        if self._cache_root is not None:
            return self._cache_root
        from pr_agent.algo import existence_check as _ec
        return _ec._index_cache_root()

    def _identity(self) -> str | None:
        """sha1 of (remote-or-path, HEAD) â€” None for non-git roots, which are
        never cached."""
        if self._identity_done:
            return self._identity_key
        self._identity_done = True
        try:
            head = _git_out(self.root, "rev-parse", "HEAD")
            if not head:
                return None
            remote = _strip_url_credentials(
                _git_out(self.root, "remote", "get-url", "origin"))
            if not remote:
                for name in _git_out(self.root, "remote").split():
                    remote = _strip_url_credentials(
                        _git_out(self.root, "remote", "get-url", name))
                    if remote:
                        break
            base = remote or str(self.root.resolve())
            self._identity_key = hashlib.sha1(
                f"{base}\n{head}".encode("utf-8", "replace")).hexdigest()
        except Exception:
            self._identity_key = None
        return self._identity_key

    def _load_persisted(self) -> bool:
        """Restore the file set / PSR-4 map / grep caches from disk when a
        fresh, HEAD-matching entry exists. Fail-open."""
        if self._persist_state != 0:
            return self._persist_state == 1
        self._persist_state = 2
        try:
            ttl = _index_cache_ttl()
            key = self._identity() if ttl > 0 else None
            if not key:
                return False
            data = json.loads(
                (self._cache_root_path() / key / "index.json").read_text(
                    encoding="utf-8"))
            if not isinstance(data, dict):
                return False
            try:
                age = time.time() - float(data.get("ts") or 0)
            except (TypeError, ValueError):
                return False
            if age < 0 or age > ttl:
                return False
            cached_head = data.get("head")
            current_head = _git_out(self.root, "rev-parse", "HEAD")
            if cached_head and current_head and cached_head != current_head:
                return False
            files = data.get("files")
            if not isinstance(files, list):
                return False
            self._files = {str(f) for f in files}
            if isinstance(data.get("psr4"), list):
                self._psr4 = [
                    (str(p[0]), str(p[1])) for p in data["psr4"]
                    if isinstance(p, (list, tuple)) and len(p) == 2]
                self._psr4_loaded = True
            for attr, blob_key in (("_def_cache", "def_cache"),
                                   ("_mention_cache", "mention_cache")):
                blob = data.get(blob_key)
                if isinstance(blob, dict):
                    setattr(self, attr,
                            {str(k): bool(v) for k, v in blob.items()})
            self._persist_state = 1
            return True
        except Exception as e:
            get_logger().debug(f"existence_check: index cache load failed: {e}")
            return False

    def save_cache(self) -> None:
        """Persist the expensive view (file set, PSR-4 map, grep caches).
        No-op for non-git roots or when the TTL setting disables caching."""
        try:
            if _index_cache_ttl() <= 0 or self._files is None:
                return
            key = self._identity()
            if not key:
                return
            cache_dir = self._cache_root_path() / key
            cache_dir.mkdir(parents=True, exist_ok=True)
            payload: dict[str, Any] = {
                "v": 1,
                "ts": time.time(),
                "head": _git_out(self.root, "rev-parse", "HEAD"),
                # Diff-added paths are per-PR â€” never persist them.
                "files": sorted(self._files - self._extra_files),
                "def_cache": self._def_cache,
                "mention_cache": self._mention_cache,
            }
            if self._psr4_loaded:
                payload["psr4"] = [list(t) for t in (self._psr4 or [])]
            tmp = cache_dir / "index.json.tmp"
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            tmp.replace(cache_dir / "index.json")
            _prune_cache_root(_index_cache_ttl())
        except Exception as e:
            get_logger().debug(f"existence_check: index cache save failed: {e}")
