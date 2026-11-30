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
from pathlib import Path

_ENV_VAR = "AI_REVIEW_REPO_MEMORY"
_LEGACY_CANDIDATES = (
    Path("/opt/AI-Review/repo_memory"),
    Path("/opt/devbox/opt/AI-Review/repo_memory"),
)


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
