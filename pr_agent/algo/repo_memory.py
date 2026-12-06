"""Canonical location of the ``repo_memory/`` data directory.

``repo_memory/<owner>_<repo>/feedback.jsonl`` stores distilled review
invariants consumed by ``rust_accel._get_active_suppressions`` and written by
``pr_agent.tools.pr_feedback``. Historically each consumer hardcoded
``/opt/AI-Review`` with a ``/opt/devbox/opt/AI-Review`` fallback; this module
centralises the resolution so every consumer agrees on one root.

Resolution order:

1. ``AI_REVIEW_REPO_MEMORY`` environment override (explicit wins).
2. The first existing directory among the repo-relative ``repo_memory/``
   (two levels above this file) and the legacy absolute paths.
3. When none exists yet, the repo-relative path — writers create it inside
   the checkout rather than at a machine-specific absolute path.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_ENV_VAR = "AI_REVIEW_REPO_MEMORY"
_LEGACY_CANDIDATES = (
    Path("/opt/AI-Review/repo_memory"),
    Path("/opt/devbox/opt/AI-Review/repo_memory"),
)

# Anything outside this alphabet is collapsed to "_" so a crafted repo slug
# can never smuggle path separators or shell metacharacters into a filename.
_SLUG_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def _repo_relative_root() -> Path:
    # pr_agent/algo/repo_memory.py -> parents[2] is the repository root.
    return Path(__file__).resolve().parents[2] / "repo_memory"


def repo_memory_root() -> Path:
    """Return the directory that contains the per-repo ``*/feedback.jsonl`` stores."""
    override = os.environ.get(_ENV_VAR)
    if override:
        return Path(override).expanduser()
    repo_relative = _repo_relative_root()
    for candidate in (repo_relative, *_LEGACY_CANDIDATES):
        if candidate.is_dir():
            return candidate
    return repo_relative


def safe_repo_stem(repo_slug: object, *, joiner: str = "_") -> str | None:
    """Map an ``owner/repo`` slug to a filesystem-safe path stem.

    ``/`` is replaced by ``joiner`` and every remaining character outside
    ``[A-Za-z0-9_.-]`` collapses to ``_``; leading/trailing dots are stripped
    so ``.``/``..`` and dotfile tricks cannot survive. The result contains no
    path separators by construction — callers building
    ``repo_memory_root() / stem`` cannot escape the memory root. Returns
    ``None`` when nothing safe remains.
    """
    text = str(repo_slug or "").strip().strip("/\\")
    if not text:
        return None
    text = text.replace("/", joiner).replace("\\", "_")
    stem = _SLUG_UNSAFE_RE.sub("_", text).strip(".")
    if not stem or stem in (".", ".."):
        return None
    separators = {"/", "\\", os.sep, os.altsep} - {None, ""}
    if any(sep in stem for sep in separators):
        return None
    return stem


def repo_memory_path(*parts: object) -> Path | None:
    """Return ``repo_memory_root() / parts`` resolved, or ``None`` on escape.

    Fail-closed containment check: the resolved candidate must stay inside
    the resolved memory root (``..`` segments, symlink tricks, absolute
    parts all rejected). Returns ``None`` rather than raising so callers can
    skip the write.
    """
    try:
        root = repo_memory_root().resolve()
        candidate = root.joinpath(*(str(p) for p in parts)).resolve()
        candidate.relative_to(root)
        return candidate
    except (OSError, RuntimeError, ValueError):
        return None
