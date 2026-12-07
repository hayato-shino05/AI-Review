from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import openai

from pr_agent.algo import repo_review_config
from pr_agent.algo.chunk_context import semantic_file_order
from pr_agent.algo.diff_redaction import redact_secrets_with_count
from pr_agent.algo.git_patch_processing import (
    count_patch_lines,
    decouple_and_convert_to_hunks_with_lines_numbers,
    extend_patch,
    handle_patch_deletions,
)
from pr_agent.algo.language_handler import AUTO_GENERATED_FILES_EXACT, sort_files_by_main_languages
from pr_agent.algo.model_routing import route_primary_model
from pr_agent.algo.repo_memory import repo_memory_root
from pr_agent.algo.run_details import record_model_used

try:
    from pr_agent.algo.rust_accel import circuit_check, circuit_report
except Exception:  # circuit breaker is optional acceleration
    def circuit_check(_model):
        return True

    def circuit_report(_model, _kind):
        return False
from pr_agent.algo.token_budget import AttemptTokenBudget, FallbackEligibleError, clip_tokens
from pr_agent.algo.token_handler import TokenHandler
from pr_agent.algo.types import EDIT_TYPE
from pr_agent.algo.utils import ModelType, get_model
from pr_agent.config_loader import get_settings, get_verbosity_level
try:
    from pr_agent.algo.rust_accel import risk_priority_sort as _rust_risk_priority_sort
except Exception:
    _rust_risk_priority_sort = None
from pr_agent.git_providers.git_provider import GitProvider
from pr_agent.log import get_logger

DELETED_FILES_ = "Deleted files:\n"

MORE_MODIFIED_FILES_ = "Additional modified files (insufficient token budget to process):\n"

ADDED_FILES_ = "Additional added files (insufficient token budget to process):\n"

FILTERED_FILES_ = "Files changed but omitted from the diff by file-type filtering:\n"
MAX_FILTERED_FILES_TO_PROMPT = 50

OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD = 1500
OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD = 1000
MAX_EXTRA_LINES = 10

# --- Delta (incremental) review -------------------------------------------
#
# On a `synchronize` retrigger the server may mark the request as a delta
# review: only files changed since the last successfully published review's
# head SHA are diffed, instead of the whole PR. The feature is opt-in via
# `github_app.delta_review_enabled` (default off) and fail-open: a missing
# SHA, a compare failure, or an empty scoped file set all fall back to the
# full PR diff, so delta mode can never silently shrink coverage.
#
# The watermark lives in ``repo_memory/delta_state.json`` as
# ``{"<owner>/<repo>#<pr>": {"head_sha": ..., "ts": ...}}`` and is written by
# the caller only after a review publishes successfully.

DELTA_STATE_FILENAME = "delta_state.json"
MAX_DELTA_STATE_ENTRIES = 500
_delta_state_lock = threading.Lock()

# Request-scoped delta request: {"since_sha": str, "resolved": bool, "scope": DeltaReviewScope|None}.
# Set by the webhook layer around a single command; never set for manual commands.
_delta_review_ctx: ContextVar[dict | None] = ContextVar("pr_agent_delta_review", default=None)


@dataclass(frozen=True)
class DeltaReviewScope:
    """Resolved delta scope: the reviewed-base SHA and the changed file set."""

    since_sha: str
    file_names: frozenset


def delta_state_path(root: Path | None = None) -> Path:
    return (root or repo_memory_root()) / DELTA_STATE_FILENAME


def _load_delta_state(root: Path | None = None) -> dict:
    try:
        path = delta_state_path(root)
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        get_logger().warning(f"Delta state read failed: {type(e).__name__}: {e}")
        return {}


def _write_delta_state(state: dict, root: Path | None = None) -> None:
    root = root or repo_memory_root()
    root.mkdir(parents=True, exist_ok=True)
    path = delta_state_path(root)
    fd, tmp_name = tempfile.mkstemp(prefix="delta_state.", suffix=".tmp", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, sort_keys=True)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def record_reviewed_head(repo: str, pr: int, head_sha: str, root: Path | None = None) -> bool:
    """Persist ``head_sha`` as the last reviewed head for ``repo#pr``.

    Fail-open: returns False on any error so a state-write problem can never
    break a published review.
    """
    if not repo or not isinstance(pr, int) or pr <= 0 or not head_sha:
        return False
    try:
        with _delta_state_lock:
            state = _load_delta_state(root)
            key = f"{repo}#{pr}"
            state[key] = {"head_sha": head_sha, "ts": _utc_now_iso()}
            if len(state) > MAX_DELTA_STATE_ENTRIES:
                # Drop the oldest entries by timestamp; ties keep insertion order.
                ordered = sorted(state.items(), key=lambda kv: str(kv[1].get("ts") or ""))
                state = dict(ordered[-MAX_DELTA_STATE_ENTRIES:])
            _write_delta_state(state, root)
        return True
    except Exception as e:
        get_logger().warning(f"Delta state write failed for {repo}#{pr}: {type(e).__name__}: {e}")
        return False


def get_last_reviewed_head(repo: str, pr: int, root: Path | None = None) -> str:
    """Return the last successfully reviewed head SHA for ``repo#pr``, or ""."""
    if not repo or not isinstance(pr, int) or pr <= 0:
        return ""
    entry = _load_delta_state(root).get(f"{repo}#{pr}")
    if not isinstance(entry, dict):
        return ""
    sha = entry.get("head_sha")
    return sha if isinstance(sha, str) else ""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def set_delta_review_since(sha: str | None) -> None:
    """Mark the current request context as a delta review against ``sha``.

    Pass a falsy value to clear. The scope itself is resolved lazily on the
    first diff build so non-diff commands never pay for the compare call.
    """
    if sha:
        _delta_review_ctx.set({"since_sha": str(sha), "resolved": False, "scope": None})
    else:
        _delta_review_ctx.set(None)


def _resolve_delta_scope(git_provider: GitProvider) -> DeltaReviewScope | None:
    """Resolve the request's delta scope once, caching the outcome per request."""
    state = _delta_review_ctx.get()
    if not state:
        return None
    if state.get("resolved"):
        scope = state.get("scope")
        return scope if isinstance(scope, DeltaReviewScope) else None
    state["resolved"] = True
    since_sha = str(state.get("since_sha") or "")
    scope = None
    try:
        head_sha = ""
        head_getter = getattr(git_provider, "get_pr_head_sha", None)
        if callable(head_getter):
            head_sha = head_getter() or ""
        compare_files = getattr(git_provider, "get_files_changed_since", None)
        if since_sha and head_sha and head_sha != since_sha and callable(compare_files):
            names = compare_files(since_sha)
            if names:
                scope = DeltaReviewScope(since_sha=since_sha, file_names=frozenset(names))
                get_logger().info(
                    f"Delta review: scoping to {len(names)} file(s) changed since {since_sha[:12]}")
            else:
                get_logger().info("Delta review: compare returned no changed files; using full diff")
        else:
            get_logger().info("Delta review: missing SHA or provider support; using full diff")
    except Exception as e:
        get_logger().warning(f"Delta review scoping failed ({type(e).__name__}: {e}); using full diff")
        scope = None
    state["scope"] = scope
    return scope


def scope_diff_files_for_delta(diff_files: list, git_provider: GitProvider):
    """Filter ``diff_files`` to the delta file set when a delta scope is active.

    Returns ``(files, scope)``. Any failure — no delta request, missing
    provider capability, compare error, or a scoped set matching no diff file —
    returns the input unchanged with ``scope=None`` so the caller reviews the
    full PR diff.
    """
    scope = _resolve_delta_scope(git_provider)
    if scope is None:
        return diff_files, None
    names = scope.file_names
    filtered = [
        file for file in diff_files
        if file.filename in names or (getattr(file, "old_filename", None) or "") in names
    ]
    if not filtered:
        get_logger().info("Delta review matched no diff files; using full diff")
        # Record the fallback so later header lookups in this request do not
        # advertise a delta review that is not actually scoped.
        state = _delta_review_ctx.get()
        if state is not None:
            state["scope"] = None
        return diff_files, None
    get_logger().info(f"Delta review: {len(filtered)}/{len(diff_files)} diff file(s) in scope")
    return filtered, scope


def _diff_file_review_paths(file) -> list[str]:
    """Repo-relative paths to match ``ignorePatterns`` against for one diff file."""
    paths = []
    candidates = []
    if isinstance(file, dict):
        candidates = [file.get("filename"), file.get("new_path"), file.get("old_path")]
    else:
        candidates = [getattr(file, "filename", None),
                      getattr(file, "old_filename", None)]
    for value in candidates:
        if isinstance(value, str) and value:
            paths.append(value)
    return paths


# --- linguist-generated exclusion (.gitattributes) -------------------------
#
# BugBot parity: files GitHub Linguist marks as generated are usually machine
# output (lockfiles, codegen) that burns prompt tokens without review value.
# Diff entries do not carry gitattributes, so the repo's ROOT ``.gitattributes``
# is fetched once per review through the same provider file API repo config
# uses and cached like it (local checkouts are mtime-keyed, remote fetches TTL).
#
# v1 semantics, deliberately narrow:
#   * only the root ``.gitattributes`` is read; nested per-directory files and
#     ``$GIT_DIR/info/attributes`` are ignored
#   * only the positive ``linguist-generated`` attribute marks a file;
#     ``linguist-vendored``/``linguist-documentation`` are NOT honored
#   * ``-linguist-generated`` unset lines are ignored — ANY positive match
#     excludes (no last-match-wins, no un-marking)
#   * patterns follow gitignore shape: ``*``/``?`` do not cross ``/``, ``**``
#     does; a pattern containing ``/`` is anchored at the repo root, a pattern
#     without one matches the basename at any depth; a trailing ``/**`` marks
#     a whole subtree. Character classes (``[...]``) are not supported.
_GITATTRIBUTES_CACHE_TTL_SECONDS = 300.0
_GITATTRIBUTES_CACHE_MAX_ENTRIES = 128
_gitattributes_cache: dict[str, dict] = {}
_gitattributes_cache_lock = threading.Lock()


def clear_gitattributes_cache() -> None:
    """Drop cached .gitattributes lookups (tests and explicit invalidation)."""
    with _gitattributes_cache_lock:
        _gitattributes_cache.clear()


def parse_linguist_generated_patterns(text: str) -> tuple[str, ...]:
    """Extract patterns whose attribute list sets ``linguist-generated``.

    Lines are ``pattern attr1 attr2 ...``; blank lines and ``#`` comments are
    skipped. ``-linguist-generated`` is a different token and never matches, so
    unset lines are ignored by construction.
    """
    patterns = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        if "linguist-generated" in parts[1:]:
            patterns.append(parts[0])
    return tuple(patterns)


def _gitattr_glob_regex(pattern: str) -> "re.Pattern[str]":
    """Translate a gitattributes glob to an anchored regex (v1 subset)."""
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                i += 2
                if i < len(pattern) and pattern[i] == "/":
                    # '**/' matches zero or more leading directories.
                    out.append("(?:.*/)?")
                    i += 1
                else:
                    out.append(".*")
            else:
                out.append("[^/]*")
                i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out))


def gitattributes_pattern_matches(pattern: str, path: str) -> bool:
    """Match one gitattributes pattern against a repo-relative path."""
    name = (path or "").replace("\\", "/").lstrip("/")
    pat = (pattern or "").strip().rstrip("/")
    if not pat or not name:
        return False
    if pat.startswith("/"):
        pat = pat[1:]
    if not pat:
        return False
    regex = _gitattr_glob_regex(pat)
    if "/" in pat:
        return regex.fullmatch(name) is not None
    return regex.fullmatch(name.rsplit("/", 1)[-1]) is not None


def is_linguist_generated_file(patterns, filename: str) -> bool:
    """True when ``filename`` matches any linguist-generated pattern."""
    if not patterns or not filename:
        return False
    return any(gitattributes_pattern_matches(p, filename) for p in patterns)


def _load_gitattributes_raw(git_provider) -> tuple[str, str | None, str | None]:
    """Return ``(kind, source, text)``; ``text=None`` means no .gitattributes."""
    root = repo_review_config._local_repo_root(git_provider)
    if root is not None:
        # A local checkout is authoritative, same as for .shino-review.json.
        path = root / ".gitattributes"
        try:
            if path.is_file() and path.stat().st_size <= 1_000_000:
                return "local", str(path), path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
        return "local", str(path), None

    fetch = getattr(git_provider, "get_repo_file_content", None)
    if not callable(fetch):
        return "remote", None, None
    # Only providers overriding the base no-op are useful (mirrors
    # repo_review_config._fetch_remote_config).
    if getattr(type(git_provider), "get_repo_file_content", None) is GitProvider.get_repo_file_content:
        return "remote", None, None
    try:
        content = fetch(".gitattributes")
    except Exception as e:
        get_logger().debug(
            f".gitattributes fetch failed: {type(e).__name__}: {e}")
        return "remote", None, None
    if isinstance(content, str) and content.strip():
        return "remote", ".gitattributes", content
    return "remote", None, None


def load_linguist_generated_patterns(git_provider) -> tuple[str, ...]:
    """Return cached linguist-generated patterns for the provider's repo."""
    repo = repo_review_config._repo_slug_from_provider(git_provider)
    key = repo or f"provider:{id(git_provider)}"
    with _gitattributes_cache_lock:
        entry = _gitattributes_cache.get(key)
        if entry is not None:
            if entry["kind"] == "local":
                sig = repo_review_config._file_signature(Path(entry["path"]))
                if sig == entry["sig"]:
                    return entry["patterns"]
            elif (time.monotonic() - entry["fetched_at"]
                    <= _GITATTRIBUTES_CACHE_TTL_SECONDS):
                return entry["patterns"]

    kind, source, text = _load_gitattributes_raw(git_provider)
    patterns = parse_linguist_generated_patterns(text) if text else ()
    with _gitattributes_cache_lock:
        if kind == "local":
            _gitattributes_cache[key] = {
                "kind": "local", "path": source,
                "sig": (repo_review_config._file_signature(Path(source))
                        if source else None),
                "patterns": patterns, "fetched_at": time.monotonic(),
            }
        else:
            _gitattributes_cache[key] = {
                "kind": "remote", "patterns": patterns,
                "fetched_at": time.monotonic(),
            }
        if len(_gitattributes_cache) > _GITATTRIBUTES_CACHE_MAX_ENTRIES:
            oldest = min(_gitattributes_cache,
                         key=lambda k: _gitattributes_cache[k]["fetched_at"])
            _gitattributes_cache.pop(oldest, None)
    return patterns


def _apply_linguist_generated_filter(diff_files: list, git_provider) -> list:
    """Drop diff files matched by root .gitattributes ``linguist-generated``."""
    try:
        if not diff_files:
            return diff_files
        patterns = load_linguist_generated_patterns(git_provider)
        if not patterns:
            return diff_files
        kept = [
            file for file in diff_files
            if not any(is_linguist_generated_file(patterns, p)
                       for p in _diff_file_review_paths(file))
        ]
        if len(kept) != len(diff_files):
            get_logger().info(
                f".gitattributes linguist-generated excluded "
                f"{len(diff_files) - len(kept)}/{len(diff_files)} diff file(s)")
        return kept
    except Exception as e:
        get_logger().warning(
            f"linguist-generated filter failed ({type(e).__name__}: {e}); keeping all files")
        return diff_files


def apply_repo_review_file_filter(diff_files: list, git_provider: GitProvider) -> list:
    """Drop diff files matched by repo-level review exclusions.

    Two additive filters run before token budgeting so excluded files never
    consume prompt budget: the repo's ``.shino-review.json`` ``ignorePatterns``
    and the root ``.gitattributes`` ``linguist-generated`` marks. Both only
    remove files. Fully fail-open: any error returns the input unchanged.
    """
    try:
        if not diff_files:
            return diff_files
        repo = ""
        for attr in ("repo_slug", "repo_full_name", "repo"):
            value = getattr(git_provider, attr, None)
            if isinstance(value, str) and "/" in value:
                repo = value.strip().strip("/")
                break
        cfg = repo_review_config.load_repo_review_config(repo, git_provider)
        kept = diff_files
        if cfg.get("ignorePatterns") or cfg.get("pathFilters"):
            kept = [
                file for file in kept
                if not any(repo_review_config.is_ignored_path(cfg, p)
                           for p in _diff_file_review_paths(file))
            ]
            if len(kept) != len(diff_files):
                get_logger().info(
                    f"Repo review config ignored {len(diff_files) - len(kept)}/"
                    f"{len(diff_files)} diff file(s)")
        return _apply_linguist_generated_filter(kept, git_provider)
    except Exception as e:
        get_logger().warning(
            f"Repo review file filter failed ({type(e).__name__}: {e}); keeping all files")
        return diff_files


# --- Review size caps ------------------------------------------------------
#
# BugBot parity: oversized pull requests get a TRUNCATED review instead of
# being skipped outright (fail-open — partial coverage with an explicit notice
# beats no review). ``[config] max_review_files``/``max_review_hunks`` set the
# global budgets (0 = unlimited); a repo's ``.shino-review.json`` ``maxFiles``/
# ``maxHunks`` override them for that repo when present.
#
# Files are considered in diff order. The file cap is a hard prefix: once
# ``max_files`` files are kept, every later file is not reviewed. The hunk cap
# is greedy: a file is kept while cumulative hunks stay within budget, but the
# FIRST kept file is always admitted even if it alone exceeds the cap, so an
# oversized first file cannot produce an empty review. Skipped files are
# appended to the provider's ``filtered_diff_file_names`` so the existing
# "files changed but omitted" prompt section reports the partial coverage.

_HUNK_HEADER_RE = re.compile(r"(?m)^@@")


def _coerce_nonneg_int(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _review_size_limits(git_provider) -> tuple[int, int]:
    """Effective ``(max_files, max_hunks)``; repo config wins when set."""
    try:
        repo = repo_review_config._repo_slug_from_provider(git_provider)
        cfg = repo_review_config.load_repo_review_config(repo, git_provider)
    except Exception:
        cfg = {}
    try:
        global_files = _coerce_nonneg_int(get_settings().config.get("max_review_files", 0))
        global_hunks = _coerce_nonneg_int(get_settings().config.get("max_review_hunks", 0))
    except Exception:
        global_files = global_hunks = 0
    max_files = cfg["maxFiles"] if "maxFiles" in cfg else global_files
    max_hunks = cfg["maxHunks"] if "maxHunks" in cfg else global_hunks
    return int(max_files), int(max_hunks)


def _count_file_hunks(file) -> int:
    patch = file.get("patch") if isinstance(file, dict) else getattr(file, "patch", None)
    if not isinstance(patch, str) or not patch:
        return 0
    return len(_HUNK_HEADER_RE.findall(patch))


def _diff_file_primary_name(file) -> str:
    paths = _diff_file_review_paths(file)
    return paths[0] if paths else ""


def _note_files_not_reviewed(git_provider, names: list[str]) -> None:
    """Append names to the provider's filtered-file list (deduped)."""
    try:
        existing = getattr(git_provider, "filtered_diff_file_names", None)
        merged = list(existing) if isinstance(existing, (list, tuple)) else []
        seen = set(merged)
        added = False
        for name in names:
            if name and name not in seen:
                merged.append(name)
                seen.add(name)
                added = True
        if added:
            git_provider.filtered_diff_file_names = merged
    except Exception as e:
        get_logger().debug(f"Could not record size-capped files: {type(e).__name__}: {e}")


def apply_review_size_caps(diff_files: list, git_provider: GitProvider) -> list:
    """Truncate ``diff_files`` to the configured file/hunk review budgets.

    Runs after ignore/linguist filtering and delta scoping, before token
    budgeting. Returns the input unchanged when no cap applies or nothing was
    cut. Fail-open: any error returns the input unchanged.
    """
    if not diff_files:
        return diff_files
    try:
        max_files, max_hunks = _review_size_limits(git_provider)
    except Exception as e:
        get_logger().warning(
            f"Review size cap resolution failed ({type(e).__name__}: {e}); keeping all files")
        return diff_files
    if max_files <= 0 and max_hunks <= 0:
        return diff_files

    kept = []
    skipped = []
    used_hunks = 0
    for file in diff_files:
        if max_files > 0 and len(kept) >= max_files:
            skipped.append(_diff_file_primary_name(file))
            continue
        hunks = _count_file_hunks(file)
        if max_hunks > 0 and kept and used_hunks + hunks > max_hunks:
            skipped.append(_diff_file_primary_name(file))
            continue
        kept.append(file)
        used_hunks += hunks

    if not skipped:
        return diff_files
    get_logger().warning(
        f"Review size caps exceeded (max_review_files={max_files or 'unlimited'}, "
        f"max_review_hunks={max_hunks or 'unlimited'}): reviewing "
        f"{len(kept)}/{len(diff_files)} file(s); {len(skipped)} file(s) not reviewed")
    _note_files_not_reviewed(git_provider, skipped)
    return kept


def _delta_preamble(scope: DeltaReviewScope | None) -> str:
    """Short prompt section telling the model this is a delta review."""
    if scope is None:
        return ""
    return (
        "## Delta review\n\n"
        "This is an incremental review: the diff below contains only files changed since "
        f"the last reviewed commit (`{scope.since_sha}`). Files not shown here were already "
        "reviewed and are omitted on purpose — do not report their pre-existing issues as "
        "new findings."
    )


def _with_delta_header(text: str, header: str) -> str:
    return f"{header}\n{text}" if header and text else text


_effective_fallback_chain: ContextVar[tuple[tuple[str, str | None], ...] | None] = ContextVar(
    "pr_agent_effective_fallback_chain", default=None
)


def get_effective_fallback_chain() -> tuple[tuple[str, str | None], ...] | None:
    """Return the model/deployment chain selected for the current retry invocation."""
    return _effective_fallback_chain.get()


def _count_raw_and_stripped_tokens(token_handler: TokenHandler, text: str) -> int:
    """Count both raw and stripped forms because either representation may be rendered."""
    token_count = token_handler.count_tokens(text)
    stripped = text.strip()
    if stripped != text:
        token_count = max(token_count, token_handler.count_tokens(stripped))
    return token_count


def _append_metadata_section(
    final_diff: str,
    curr_token: int,
    section: str,
    max_tokens: int,
    token_handler: TokenHandler,
    whole_lines: bool = False,
) -> tuple[str, int, str]:
    """Append metadata within the input budget, optionally keeping every line complete."""
    if not section:
        return final_diff, curr_token, section

    separator = "\n\n"
    available_tokens = max_tokens - curr_token
    separator_tokens = token_handler.count_tokens(separator)
    section_budget = available_tokens - separator_tokens
    if section_budget <= 0:
        return final_diff, curr_token, ""

    if whole_lines:
        lines = section.splitlines()
        # A heading without a filename conveys no useful filtered-file information.
        if len(lines) > 2:
            heading, filenames = lines[:2], lines[2:]
            result = (final_diff, curr_token, "")

            def fits(prefix: list[str]) -> bool:
                nonlocal result
                clipped_section = "\n".join(heading + prefix)
                candidate = final_diff + separator + clipped_section
                candidate_tokens = token_handler.prompt_tokens + _count_raw_and_stripped_tokens(
                    token_handler, candidate
                )
                if candidate_tokens <= max_tokens:
                    result = (candidate, candidate_tokens, clipped_section)
                    return True
                return False

            # Check the full section first to avoid extra probes in the common case.
            if not fits(filenames):
                # Accept only verified prefixes when token counts are non-monotone.
                _find_verified_fitting_prefix_length(filenames, len(filenames) - 1, fits)
            return result
    else:
        section_tokens = token_handler.count_tokens(section)
        clipped_section = clip_tokens(section, section_budget, num_input_tokens=section_tokens)
        if clipped_section:
            candidate = final_diff + separator + clipped_section
            candidate_tokens = token_handler.prompt_tokens + _count_raw_and_stripped_tokens(token_handler, candidate)
            if candidate_tokens <= max_tokens:
                return candidate, candidate_tokens, clipped_section

    return final_diff, curr_token, ""


def append_filtered_file_names(diff: str, git_provider: GitProvider,
                               token_handler: TokenHandler, max_tokens: int) -> str:
    """Include filtered file names in a prompt without exceeding its input budget."""
    filtered_files = getattr(git_provider, "get_filtered_diff_file_names", lambda: [])()
    if not isinstance(filtered_files, (list, tuple)) or not filtered_files:
        return diff
    section = _filtered_file_section(filtered_files)
    result, _, _ = _append_metadata_section(
        diff, token_handler.prompt_tokens + token_handler.count_tokens(diff),
        section, max_tokens, token_handler, whole_lines=True,
    )
    return result


def _prioritized_filtered_files(filtered_files: list | tuple) -> list[str]:
    return sorted(
        filtered_files,
        key=lambda name: name.replace('\\', '/').rsplit('/', 1)[-1] not in AUTO_GENERATED_FILES_EXACT,
    )


def _filtered_file_section(filtered_files: list | tuple) -> str:
    if not filtered_files:
        return ""
    ordered = _prioritized_filtered_files(filtered_files)
    section = FILTERED_FILES_ + "\n" + "\n".join(ordered[:MAX_FILTERED_FILES_TO_PROMPT])
    if len(filtered_files) > MAX_FILTERED_FILES_TO_PROMPT:
        section += f"\n... and {len(filtered_files) - MAX_FILTERED_FILES_TO_PROMPT} more"
    return section


def _find_verified_fitting_prefix_length(items, max_length: int, fits: Callable[[list], bool]) -> int:
    """Find a fitting ordered prefix with logarithmic exact-count probes.

    Token counts are not assumed to be monotone across concatenated strings. The returned prefix
    is always one that ``fits`` verified directly, although a longer fitting prefix may exist.
    """
    low = 0
    high = max_length
    while low < high:
        middle = (low + high + 1) // 2
        if fits(items[:middle]):
            low = middle
        else:
            high = middle - 1

    if low == 0 and max_length > 0 and fits(items[:1]):
        return 1
    return low


@dataclass
class PackedPRDiffs:
    """The emitted multi-diff chunks and their incomplete file coverage."""

    chunks: list[str]
    remaining_files_list: list[str]
    partial_files_list: list[str]


@dataclass
class PreparedPRDiff:
    """The single-call diff and compressed file data prepared for one model attempt.

    The compressed file data is request-scoped. It is only reused by a caller that keeps the
    same source or bound token handler and model. A different model rebuilds its own counts.
    """

    diff: str
    remaining_files_list: list
    file_dict: dict | None = None
    files_by_name: dict | None = None
    model: str | None = None
    add_line_numbers_to_hunks: bool = False
    token_handler: TokenHandler | None = None
    attempt_budget: AttemptTokenBudget | None = None


def _redact_patch_for_prompt(text: str) -> str:
    """Strip credential-shaped content before diff text reaches the model.

    Line-count preserving, so hunk markers and line numbers stay valid. Enabled
    by default; opt out with ``[config] enable_diff_secret_redaction = false``.
    """
    if not text:
        return text
    try:
        enabled = bool(get_settings().config.get("enable_diff_secret_redaction", True))
    except Exception:
        enabled = True
    if not enabled:
        return text
    redacted, count = redact_secrets_with_count(text)
    if count:
        get_logger().info(f"Redacted {count} secret(s) from prompt-bound diff text")
    return redacted


def cap_and_log_extra_lines(value, direction) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        get_logger().warning(
            f"patch_extra_lines_{direction} is not a number ({value!r}), using 0")
        return 0
    if value > MAX_EXTRA_LINES:
        get_logger().warning(f"patch_extra_lines_{direction} was {value}, capping to {MAX_EXTRA_LINES}")
        return MAX_EXTRA_LINES
    return value


def get_pr_diff(git_provider: GitProvider, token_handler: TokenHandler,
                model: str,
                add_line_numbers_to_hunks: bool = False,
                disable_extra_lines: bool = False,
                large_pr_handling=False,
                return_remaining_files=False,
                return_prepared=False,
                output_token_reserve: Callable[[str, int], int] | None = None):
    budget = AttemptTokenBudget.for_attempt(
        model, token_handler, output_token_reserve=output_token_reserve
    )
    token_handler = budget.token_handler
    soft_token_budget = budget.available_tokens(
        OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD, preserve_minimum=True, clamp=False
    )
    hard_token_budget = budget.available_tokens(
        OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True, clamp=False
    )
    if disable_extra_lines:
        PATCH_EXTRA_LINES_BEFORE = 0
        PATCH_EXTRA_LINES_AFTER = 0
    else:
        PATCH_EXTRA_LINES_BEFORE = get_settings().config.patch_extra_lines_before
        PATCH_EXTRA_LINES_AFTER = get_settings().config.patch_extra_lines_after
        PATCH_EXTRA_LINES_BEFORE = cap_and_log_extra_lines(PATCH_EXTRA_LINES_BEFORE, "before")
        PATCH_EXTRA_LINES_AFTER = cap_and_log_extra_lines(PATCH_EXTRA_LINES_AFTER, "after")

    diff_files = git_provider.get_diff_files()
    diff_files = apply_repo_review_file_filter(diff_files, git_provider)
    diff_files, delta_scope = scope_diff_files_for_delta(diff_files, git_provider)
    diff_files = apply_review_size_caps(diff_files, git_provider)
    delta_header = _delta_preamble(delta_scope)
    filtered_files = getattr(git_provider, "get_filtered_diff_file_names", lambda: [])()
    if not isinstance(filtered_files, (list, tuple)):
        filtered_files = []

    # get pr languages
    pr_languages = sort_files_by_main_languages(git_provider.get_languages(), diff_files)
    if pr_languages:
        try:
            get_logger().info(f"PR main language: {pr_languages[0]['language']}")
        except Exception:
            pass

    # generate a standard diff string, with patch extension
    patches_extended, total_tokens, patches_extended_tokens = pr_generate_extended_diff(
        pr_languages, token_handler, add_line_numbers_to_hunks,
        patch_extra_lines_before=PATCH_EXTRA_LINES_BEFORE, patch_extra_lines_after=PATCH_EXTRA_LINES_AFTER,
        # Retain per-file counts when filtered-file metadata may force repacking.
        skip_file_tokens_below=None if filtered_files else soft_token_budget)

    # if we are under the limit, return the full diff
    if not patches_extended:
        if return_prepared:
            return PreparedPRDiff("", [], model=model,
                                  add_line_numbers_to_hunks=add_line_numbers_to_hunks,
                                  token_handler=token_handler, attempt_budget=budget)
        return ""

    if total_tokens - token_handler.prompt_tokens < soft_token_budget:
        get_logger().info(f"Tokens: {total_tokens}, total tokens under limit: {budget.context_window}, "
                          f"returning full diff.")
        full_diff = _with_delta_header("\n".join(patches_extended), delta_header)
        full_diff_is_usable = True
        if filtered_files:
            full_diff_with_metadata, _, included_section = _append_metadata_section(
                full_diff,
                token_handler.prompt_tokens + token_handler.count_tokens(full_diff),
                _filtered_file_section(filtered_files),
                token_handler.prompt_tokens + hard_token_budget,
                token_handler,
                whole_lines=True,
            )
            # Repack if joined patch token counts leave no room for the first filename.
            first_name = _prioritized_filtered_files(filtered_files)[0]
            if first_name not in included_section.splitlines():
                full_diff_is_usable = False
                get_logger().info("Full diff left no room for filtered filenames; repacking")
                del full_diff, full_diff_with_metadata
            else:
                full_diff = full_diff_with_metadata
        if full_diff_is_usable:
            if return_prepared:
                return PreparedPRDiff(full_diff, [], model=model,
                                      add_line_numbers_to_hunks=add_line_numbers_to_hunks,
                                      token_handler=token_handler, attempt_budget=budget)
            return full_diff

    # Release the discarded full diff before constructing compressed patches.
    del patches_extended

    # if we are over the limit, start pruning (If we got here, we will not extend the patches with extra lines)
    get_logger().info(f"Tokens: {total_tokens}, total tokens over limit: {budget.context_window}, "
                      f"pruning diff.")
    patches_compressed_list, total_tokens_list, deleted_files_list, remaining_files_list, file_dict, \
        files_in_patches_list = \
        pr_generate_compressed_diff(
            pr_languages,
            token_handler,
            soft_token_budget,
            hard_token_budget,
            add_line_numbers_to_hunks,
            large_pr_handling,
        )

    if large_pr_handling and len(patches_compressed_list) > 1:
        get_logger().info(
            f"Large PR handling mode, and found {len(patches_compressed_list)} patches with original diff."
        )
        return "" # return empty string, as we want to generate multiple patches with a different prompt

    # return the first patch
    patches_compressed = patches_compressed_list[0]
    files_in_patch = files_in_patches_list[0]

    # Insert additional information about added, modified, and deleted files if there is enough space
    max_tokens = token_handler.prompt_tokens + hard_token_budget
    final_diff = _with_delta_header("\n".join(patches_compressed), delta_header)
    curr_token = token_handler.prompt_tokens + token_handler.count_tokens(final_diff)
    delta_tokens = 10
    added_list_str = modified_list_str = deleted_list_str = ""
    unprocessed_files = []
    # generate the added, modified, and deleted files lists
    if (max_tokens - curr_token) > delta_tokens:
        included_files = set(files_in_patch)
        if deleted_files_list:
            deleted_list_str = DELETED_FILES_ + "\n" + "\n".join(deleted_files_list)
        for filename, file_values in file_dict.items():
            if filename in included_files:
                continue
            if file_values['edit_type'] == EDIT_TYPE.ADDED:
                unprocessed_files.append(filename)
                if not added_list_str:
                    added_list_str = ADDED_FILES_ + f"\n{filename}"
                else:
                    added_list_str = added_list_str + f"\n{filename}"
            elif file_values['edit_type'] in [EDIT_TYPE.MODIFIED, EDIT_TYPE.RENAMED]:
                unprocessed_files.append(filename)
                if not modified_list_str:
                    modified_list_str = MORE_MODIFIED_FILES_ + f"\n{filename}"
                else:
                    modified_list_str = modified_list_str + f"\n{filename}"
            elif file_values['edit_type'] == EDIT_TYPE.DELETED:
                # the file was deleted, so no need to add it to unprocessed files
                # unprocessed_files.append(filename)
                if not deleted_list_str:
                    deleted_list_str = DELETED_FILES_ + f"\n{filename}"
                else:
                    deleted_list_str = deleted_list_str + f"\n{filename}"

    # prune the added, modified, and deleted files lists, and add them to the final diff
    final_diff, curr_token, added_list_str = _append_metadata_section(
        final_diff, curr_token, added_list_str, max_tokens, token_handler
    )
    final_diff, curr_token, modified_list_str = _append_metadata_section(
        final_diff, curr_token, modified_list_str, max_tokens, token_handler
    )
    final_diff, curr_token, deleted_list_str = _append_metadata_section(
        final_diff, curr_token, deleted_list_str, max_tokens, token_handler
    )
    final_diff, curr_token, filtered_list_str = _append_metadata_section(
        final_diff, curr_token, _filtered_file_section(filtered_files), max_tokens, token_handler, whole_lines=True
    )

    get_logger().debug(f"After pruning, added_list_str: {added_list_str}, modified_list_str: {modified_list_str}, "
                       f"deleted_list_str: {deleted_list_str}")
    if return_prepared:
        files_by_name = {
            file.filename: file
            for language in pr_languages
            for file in language["files"]
        }
        return PreparedPRDiff(
            final_diff,
            remaining_files_list,
            file_dict,
            files_by_name,
            model=model,
            add_line_numbers_to_hunks=add_line_numbers_to_hunks,
            token_handler=token_handler,
            attempt_budget=budget,
        )
    if not return_remaining_files:
        return final_diff
    else:
        return final_diff, remaining_files_list


def get_pr_diff_multiple_patchs(git_provider: GitProvider, token_handler: TokenHandler, model: str,
                add_line_numbers_to_hunks: bool = False, disable_extra_lines: bool = False,
                output_token_reserve: Callable[[str, int], int] | None = None):
    budget = AttemptTokenBudget.for_attempt(
        model, token_handler, output_token_reserve=output_token_reserve
    )
    token_handler = budget.token_handler
    diff_files = git_provider.get_diff_files()
    diff_files = apply_repo_review_file_filter(diff_files, git_provider)
    diff_files, delta_scope = scope_diff_files_for_delta(diff_files, git_provider)
    diff_files = apply_review_size_caps(diff_files, git_provider)
    delta_header = _delta_preamble(delta_scope)

    # get pr languages
    pr_languages = sort_files_by_main_languages(git_provider.get_languages(), diff_files)
    if pr_languages:
        try:
            get_logger().info(f"PR main language: {pr_languages[0]['language']}")
        except Exception:
            pass

    soft_token_budget = budget.available_tokens(
        OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD, preserve_minimum=True, clamp=False
    )
    hard_token_budget = budget.available_tokens(
        OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True, clamp=False
    )
    patches_compressed_list, total_tokens_list, deleted_files_list, remaining_files_list, file_dict, \
        files_in_patches_list = pr_generate_compressed_diff(
            pr_languages,
            token_handler,
            soft_token_budget,
            hard_token_budget,
            add_line_numbers_to_hunks,
            large_pr_handling=True,
        )

    if delta_header:
        # Each chunk is an independent model call, so every one needs the delta context.
        # Chunk elements are lists of patch strings in this legacy path.
        patches_compressed_list = [
            [delta_header, *chunk] if isinstance(chunk, list) else _with_delta_header(chunk, delta_header)
            for chunk in patches_compressed_list
        ]

    return (
        patches_compressed_list, total_tokens_list, deleted_files_list,
        remaining_files_list, file_dict, files_in_patches_list
    )


def _pack_pr_multi_diffs(file_dict: dict,
                         token_handler: TokenHandler,
                         max_calls: int,
                         return_remaining_files: bool,
                         token_budget: int,
                         *, return_coverage: bool = False):
    """Pack diffs additively, then verify each rendered group against the input budget."""
    final_diff_list = []
    files_in_patches = set()
    clipped_files = set()

    def count_chunk(candidate_patches):
        rendered = "\n".join(candidate_patches)
        return _count_raw_and_stripped_tokens(token_handler, rendered)

    def clip_single_patch(filename, patch):
        if file_dict[filename].get("content_fetch_failed", False):
            get_logger().warning(f"Unreadable-file notice too large, skipping: {filename}")
            return None
        if get_settings().config.get("large_patch_policy", "skip") != "clip":
            get_logger().warning(f"Patch too large, skipping: {filename}")
            return None
        patch_tokens = count_chunk([patch])
        patch_clipped = clip_tokens(
            patch,
            token_budget,
            delete_last_line=True,
            num_input_tokens=patch_tokens,
        )
        clipped_tokens = count_chunk([patch_clipped]) if patch_clipped else token_budget + 1
        if clipped_tokens > token_budget:
            get_logger().warning(f"Patch too large, skipping: {filename}")
            return None
        if patch_clipped != patch:
            clipped_files.add(filename)
            get_logger().info(f"Clipped large patch for file: {filename}")
        return filename, patch_clipped, clipped_tokens

    packable = []
    for filename, data in file_dict.items():
        patch = data["patch"]
        new_patch_tokens = data["tokens"]
        if not patch:
            continue

        if new_patch_tokens > token_budget:
            clipped_item = clip_single_patch(filename, patch)
            if not clipped_item:
                continue
            filename, patch, new_patch_tokens = clipped_item

        packable.append((filename, patch, new_patch_tokens))

    separator_tokens = token_handler.count_tokens("\n")
    additive_groups = []
    current_group = []
    current_tokens = 0
    for item in packable:
        item_tokens = item[2]
        item_cost = item_tokens + (separator_tokens if current_group else 0)
        if current_group and current_tokens + item_cost > token_budget:
            additive_groups.append(current_group)
            current_group = []
            current_tokens = 0
            item_cost = item_tokens
        current_group.append(item)
        current_tokens += item_cost
    if current_group:
        additive_groups.append(current_group)

    packed_groups = []

    def append_group(group):
        if not group or len(packed_groups) >= max_calls:
            return False
        packed_groups.append(group)
        files_in_patches.update(filename for filename, _, _ in group)
        return True

    for group in additive_groups:
        if len(packed_groups) >= max_calls:
            break

        pending_group = group
        while pending_group and len(packed_groups) < max_calls:
            pending_patches = [patch for _, patch, _ in pending_group]
            if count_chunk(pending_patches) <= token_budget:
                append_group(pending_group)
                break

            prefix_length = _find_verified_fitting_prefix_length(
                pending_group,
                len(pending_group) - 1,
                lambda prefix: count_chunk([patch for _, patch, _ in prefix]) <= token_budget,
            )
            if prefix_length:
                append_group(pending_group[:prefix_length])
                pending_group = pending_group[prefix_length:]
                continue

            item = pending_group[0]
            clipped_item = clip_single_patch(item[0], item[1])
            if clipped_item:
                append_group([clipped_item])
            pending_group = pending_group[1:]

    packed_all = len(files_in_patches) == len(packable)
    for index, group in enumerate(packed_groups):
        rendered_chunk = "\n".join(patch for _, patch, _ in group)
        if packed_all and index == len(packed_groups) - 1:
            rendered_chunk = rendered_chunk.strip("\r\n")
        final_diff_list.append(rendered_chunk)

    if len(files_in_patches) < len(packable) and get_verbosity_level() >= 2:
        get_logger().info(f"Reached max calls ({max_calls})")

    if not return_remaining_files and not return_coverage:
        return final_diff_list

    remaining_files_list = [
        filename for filename in file_dict
        if filename not in files_in_patches
    ]
    if return_coverage:
        partial_files_list = [
            filename for filename in file_dict
            if filename in clipped_files and filename in files_in_patches
        ]
        return PackedPRDiffs(final_diff_list, remaining_files_list, partial_files_list)
    return final_diff_list, remaining_files_list


def _get_pr_multi_diffs_from_prepared(prepared_diff: PreparedPRDiff,
                                      token_handler: TokenHandler,
                                      max_calls: int,
                                      return_remaining_files: bool,
                                      token_budget: int,
                                      *, return_coverage: bool = False):
    """Pack already transformed file patches without repeating preparation work.

    ``get_pr_diff`` and the review chunking path use the same model-specific token handler and
    line-number format. Reusing its compressed file dictionary preserves the existing packing
    and large-patch policy while avoiding a second provider fetch, patch conversion, and token
    count for every file.
    """
    file_dict = {}
    for filename, data in (prepared_diff.file_dict or {}).items():
        patch = data["patch"]
        tokens = data["tokens"]
        file = (prepared_diff.files_by_name or {}).get(filename)
        if file and file.ai_file_summary and get_settings().get("config.enable_ai_metadata", False):
            patch = add_ai_summary_top_patch(file, patch)
            patch = _redact_patch_for_prompt(patch)
            tokens = token_handler.count_tokens(patch)
        file_dict[filename] = {**data, "patch": patch, "tokens": tokens}

    return _pack_pr_multi_diffs(
        file_dict,
        token_handler,
        max_calls,
        return_remaining_files,
        token_budget,
        return_coverage=return_coverage,
    )


def _unreadable_file_notice(file) -> str:
    """Render the placeholder for a file whose content the provider could not read.

    A fetch failure leaves the file with no trustworthy patch. Omitting it would make the gap
    invisible: the model would report on the pull request while quietly skipping a changed
    file, and the result is indistinguishable from a file that is clean. Telling the model
    explicitly keeps the failure visible so it can flag the file for manual review.
    """
    return (
        f"\n\n## File: '{file.filename.strip()}'\n\n"
        f"> **This file could not be read.** PR-Agent failed to fetch its contents, so no diff "
        f"is available and nothing in it was reviewed. Do not assume this file is correct, "
        f"unchanged, or free of issues: flag it for manual review.\n"
    )


def pr_generate_extended_diff(pr_languages: list,
                              token_handler: TokenHandler,
                              add_line_numbers_to_hunks: bool,
                              patch_extra_lines_before: int = 0,
                              patch_extra_lines_after: int = 0,
                              deleted_files: list | None = None,
                              *, skip_file_tokens_below: int | None = None) -> tuple[list, int, list]:
    """Render patches; optionally skip per-file counts below a diff-only token threshold.

    Leave file.tokens unchanged and return an empty per-patch count list when skipping.
    """
    total_tokens = token_handler.prompt_tokens  # initial tokens
    patches_extended = []
    patches_extended_tokens = []
    rendered_files = []
    for lang in pr_languages:
        for file in lang['files']:
            original_file_content_str = file.base_file
            new_file_content_str = file.head_file
            patch = file.patch
            if not patch:
                if not getattr(file, "content_fetch_failed", False):
                    continue
                # See _unreadable_file_notice: the file is kept, but as a notice rather than a
                # fabricated diff, so the model knows this part of the PR was not reviewed.
                full_extended_patch = _unreadable_file_notice(file)
                patches_extended.append(full_extended_patch)
                rendered_files.append(file)
                continue

            if deleted_files is not None:
                patch = handle_patch_deletions(patch, original_file_content_str, new_file_content_str,
                                               file.filename, file.edit_type)
                if patch is None:
                    deleted_files.append(file.filename)
                    continue

            # extend each patch with extra lines of context
            extended_patch = extend_patch(original_file_content_str, patch,
                                          patch_extra_lines_before, patch_extra_lines_after, file.filename,
                                          new_file_str=new_file_content_str)
            if not extended_patch:
                get_logger().warning(f"Failed to extend patch for file: {file.filename}")
                continue

            if add_line_numbers_to_hunks:
                full_extended_patch = decouple_and_convert_to_hunks_with_lines_numbers(extended_patch, file)
            else:
                extended_patch = extended_patch.replace('\n@@ ', '\n\n@@ ') # add extra line before each hunk
                full_extended_patch = f"\n\n## File: '{file.filename.strip()}'\n\n{extended_patch.strip("\r\n")}\n"

            # add AI-summary metadata to the patch
            if file.ai_file_summary and get_settings().get("config.enable_ai_metadata", False):
                full_extended_patch = add_ai_summary_top_patch(file, full_extended_patch)

            full_extended_patch = _redact_patch_for_prompt(full_extended_patch)
            patches_extended.append(full_extended_patch)
            rendered_files.append(file)

    if patches_extended:
        total_tokens += _count_raw_and_stripped_tokens(token_handler, "\n".join(patches_extended))
    if skip_file_tokens_below is None or total_tokens - token_handler.prompt_tokens >= skip_file_tokens_below:
        # Preserve extended-patch ordering whenever the caller needs to compress or split the diff.
        for file, patch in zip(rendered_files, patches_extended, strict=True):
            file.tokens = token_handler.count_tokens(patch)
            patches_extended_tokens.append(file.tokens)
    return patches_extended, total_tokens, patches_extended_tokens


def pr_generate_compressed_diff(top_langs: list, token_handler: TokenHandler,
                                soft_token_budget: int, hard_token_budget: int,
                                convert_hunks_to_line_numbers: bool,
                                large_pr_handling: bool,
                                ) -> tuple[list, list, list, list, dict, list]:
    """Prepare patches using the caller's soft and hard diff-only capacities."""
    deleted_files_list = []

    for lang in top_langs:
        for file in lang["files"]:
            if file.tokens is None or file.tokens < 0:
                file.tokens = token_handler.count_tokens(file.patch) if file.patch else 0

    # sort each one of the languages in top_langs by the number of tokens in the diff
    sorted_files = []
    for lang in top_langs:
        sorted_files.extend(sorted(lang['files'], key=lambda x: x.tokens, reverse=True))

    # generate patches for each file, and count tokens
    file_dict = {}
    for file in sorted_files:
        original_file_content_str = file.base_file
        new_file_content_str = file.head_file
        patch = file.patch
        if not patch:
            if not getattr(file, "content_fetch_failed", False):
                continue
            note = _unreadable_file_notice(file)
            if not convert_hunks_to_line_numbers:
                note = note.split("\n\n", 2)[-1]
            file_dict[file.filename] = {
                'patch': note,
                'tokens': token_handler.count_tokens(note),
                'edit_type': file.edit_type,
                'content_fetch_failed': True,
            }
            continue

        # removing delete-only hunks
        patch = handle_patch_deletions(patch, original_file_content_str,
                                       new_file_content_str, file.filename, file.edit_type)
        if patch is None:
            if file.filename not in deleted_files_list:
                deleted_files_list.append(file.filename)
            continue

        if convert_hunks_to_line_numbers:
            patch = decouple_and_convert_to_hunks_with_lines_numbers(patch, file)

        ## add AI-summary metadata to the patch (disabled, since we are in the compressed diff)
        # if file.ai_file_summary and get_settings().config.get('config.is_auto_command', False):
        #     patch = add_ai_summary_top_patch(file, patch)

        patch = _redact_patch_for_prompt(patch)
        new_patch_tokens = token_handler.count_tokens(patch)
        file_dict[file.filename] = {'patch': patch, 'tokens': new_patch_tokens, 'edit_type': file.edit_type}

    # Keep rendered-patch counts request-scoped while reusing them across packing rounds.
    rendered_patch_token_cache = {}

    # first iteration
    files_in_patches_list = []
    remaining_files_list =  [file.filename for file in sorted_files]
    patches_list =[]
    total_tokens_list = []
    total_tokens, patches, remaining_files_list, files_in_patch_list = generate_full_patch(
        convert_hunks_to_line_numbers, file_dict, soft_token_budget, remaining_files_list, token_handler,
        hard_token_budget=hard_token_budget, rendered_patch_token_cache=rendered_patch_token_cache
    )
    patches_list.append(patches)
    total_tokens_list.append(total_tokens)
    files_in_patches_list.append(files_in_patch_list)

    # additional iterations (if needed)
    if large_pr_handling:
        NUMBER_OF_ALLOWED_ITERATIONS = get_settings().pr_description.get("max_ai_calls", 4) - 1
        # one more call is to summarize
        for _ in range(NUMBER_OF_ALLOWED_ITERATIONS-1):
            if remaining_files_list and patches:
                total_tokens, patches, remaining_files_list, files_in_patch_list = generate_full_patch(
                    convert_hunks_to_line_numbers, file_dict, soft_token_budget, remaining_files_list,
                    token_handler, hard_token_budget=hard_token_budget,
                    rendered_patch_token_cache=rendered_patch_token_cache
                )
                if patches:
                    patches_list.append(patches)
                    total_tokens_list.append(total_tokens)
                    files_in_patches_list.append(files_in_patch_list)
            else:
                break

    return patches_list, total_tokens_list, deleted_files_list, remaining_files_list, file_dict, files_in_patches_list


def generate_full_patch(convert_hunks_to_line_numbers, file_dict, soft_token_budget, remaining_files_list_prev,
                        token_handler, *, hard_token_budget: int,
                        rendered_patch_token_cache: dict[str, int] | None = None):
    """Admit rendered patches using diff-only budgets; return prompt-inclusive totals."""
    total_tokens = token_handler.prompt_tokens # initial tokens
    patches = []
    remaining_files_list_new = []
    files_in_patch_list = []
    separator_tokens = None
    remaining_files = set(remaining_files_list_prev)
    for filename, data in file_dict.items():
        if filename not in remaining_files:
            continue

        patch = data['patch']
        if total_tokens - token_handler.prompt_tokens > hard_token_budget:
            get_logger().warning(f"File was fully skipped, no more tokens: {filename}.")
            remaining_files_list_new.append(filename)
            continue

        if patch:
            if not convert_hunks_to_line_numbers:
                patch_final = f"\n\n## File: '{filename.strip()}'\n\n{patch.strip("\r\n")}\n"
            else:
                patch_final = "\n\n" + patch.strip("\r\n")
            if rendered_patch_token_cache is not None and filename in rendered_patch_token_cache:
                new_patch_tokens = rendered_patch_token_cache[filename]
            else:
                new_patch_tokens = token_handler.count_tokens(patch_final)
                if rendered_patch_token_cache is not None:
                    rendered_patch_token_cache[filename] = new_patch_tokens
            if patches and separator_tokens is None:
                separator_tokens = token_handler.count_tokens("\n")
            rendered_patch_tokens = new_patch_tokens + (separator_tokens or 0)
            if total_tokens + rendered_patch_tokens > token_handler.prompt_tokens + soft_token_budget:
                if get_verbosity_level() >= 2:
                    get_logger().warning(f"Patch too large, skipping it: '{filename}'")
                remaining_files_list_new.append(filename)
                continue
            patches.append(patch_final)
            files_in_patch_list.append(filename)
            total_tokens += rendered_patch_tokens
            if get_verbosity_level() >= 2:
                get_logger().info(f"Tokens: {total_tokens}, last filename: {filename}")

    def count_patches(candidate_patches):
        return _count_raw_and_stripped_tokens(token_handler, "\n".join(candidate_patches))

    if patches:
        exact_total = token_handler.prompt_tokens + count_patches(patches)
        if exact_total - token_handler.prompt_tokens > soft_token_budget:
            best_count = _find_verified_fitting_prefix_length(
                patches,
                len(patches) - 1,
                lambda prefix: count_patches(prefix) <= soft_token_budget,
            )

            for filename in files_in_patch_list[best_count:]:
                if filename not in remaining_files_list_new:
                    remaining_files_list_new.append(filename)
            patches = patches[:best_count]
            files_in_patch_list = files_in_patch_list[:best_count]
            total_tokens = (
                token_handler.prompt_tokens + count_patches(patches)
                if patches
                else token_handler.prompt_tokens
            )
        else:
            total_tokens = exact_total

    return total_tokens, patches, remaining_files_list_new, files_in_patch_list


async def retry_with_fallback_models(f: Callable, model_type: ModelType = ModelType.REGULAR,
                                     git_provider: GitProvider | None = None):
    all_models = _get_all_models(model_type)
    all_deployments = _get_all_deployments(all_models)
    # Ignore surplus deployment entries when fewer fallback models are configured; this matches
    # the existing retry loop, which stops as soon as the first successful model returns.
    configured_chain = tuple(zip(all_models, all_deployments[:len(all_models)], strict=True))
    effective_chain = configured_chain
    routed = route_primary_model(model_type, git_provider)
    if routed:
        effective_chain = (routed, *configured_chain[1:])
        # Routing treats empty deployment IDs as absent; compare equivalent endpoint pairs.
        normalized_chain = tuple((model, deployment or None) for model, deployment in configured_chain)
        if routed in normalized_chain[1:]:
            # Retain the displaced primary, appending it only when it is not already present.
            # Keep other fallbacks in order and distinguish deployments of the same model.
            effective_chain = tuple(dict.fromkeys((routed, *normalized_chain[1:], normalized_chain[0])))
    original_deployment_id = get_settings().get("openai.deployment_id", None)
    context_token = _effective_fallback_chain.set(effective_chain)
    attempt_errors = []
    skipped_models = []
    try:
        # try each (model, deployment_id) pair until one is successful, otherwise raise exception
        for i, (model, deployment_id) in enumerate(effective_chain):
            # Smart Router circuit breaker: skip models whose breaker is open
            # (recent 429/timeout/empty/auth failure), fail over instantly.
            if not circuit_check(model):
                get_logger().info(
                    f"Circuit open for {model}, skipping to next fallback instantly"
                )
                skipped_models.append(model)
                attempt_errors.append(f"{model}: circuit open (skipped)")
                if i == len(effective_chain) - 1:
                    if len(skipped_models) == len(effective_chain):
                        # All models cooling down: force-probe the first one
                        # rather than failing the whole command.
                        get_logger().warning(
                            "All models have open circuits; force-probing the primary"
                        )
                        model, deployment_id = effective_chain[0]
                    else:
                        raise Exception(
                            f"Failed to generate prediction with any model of {[model for model, _ in effective_chain]}. "
                            f"Attempts: {'; '.join(attempt_errors)}"
                        )
                else:
                    continue
            try:
                get_logger().debug(
                    f"Generating prediction with {model}"
                    f"{(' from deployment ' + deployment_id) if deployment_id else ''}"
                )
                get_settings().set("openai.deployment_id", deployment_id)
                result = await f(model)
            except Exception as e:
                if not isinstance(e, (openai.APIError, asyncio.TimeoutError, FallbackEligibleError)):
                    raise
                error_kind = _classify_model_error(e)
                circuit_report(model, error_kind)
                attempt_errors.append(f"{model}: {type(e).__name__}: {e}")
                get_logger().warning(
                    f"Failed to generate prediction with {model} (circuit kind={error_kind})",
                    artifact={"error": e},
                )
                if i == len(effective_chain) - 1:  # If it's the last iteration
                    raise Exception(
                        f"Failed to generate prediction with any model of {[model for model, _ in effective_chain]}. "
                        f"Attempts: {'; '.join(attempt_errors)}"
                    ) from e
            else:
                circuit_report(model, "ok")
                record_model_used(model, is_fallback=i > 0)
                return result
    finally:
        _effective_fallback_chain.reset(context_token)
        get_settings().set("openai.deployment_id", original_deployment_id)


def _classify_model_error(exc: BaseException) -> str:
    """Map an LLM failure to a circuit-breaker kind for cooldown selection."""
    name = type(exc).__name__
    text = str(exc).lower()
    if isinstance(exc, openai.RateLimitError) or "rate limit" in text or "429" in text:
        return "rate_limit"
    if "serviceunavailable" in name.lower() or "503" in text:
        return "rate_limit"
    if isinstance(exc, openai.AuthenticationError) or "api key" in text or "401" in text:
        return "auth"
    if isinstance(exc, (openai.APITimeoutError, asyncio.TimeoutError)) or "timed out" in text:
        return "timeout"
    if "empty" in text or "no content" in text:
        return "empty"
    return "server"


def _get_all_models(model_type: ModelType = ModelType.REGULAR) -> list[str]:
    if model_type == ModelType.WEAK:
        model = get_model('model_weak')
    elif model_type == ModelType.REASONING:
        model = get_model('model_reasoning')
    elif model_type == ModelType.REGULAR:
        model = get_settings().config.model
    else:
        model = get_settings().config.model
    fallback_models = get_settings().config.fallback_models
    if not isinstance(fallback_models, list):
        fallback_models = fallback_models.split(",")
    fallback_models = [m.strip() for m in fallback_models if isinstance(m, str) and m.strip()]
    all_models = [model] + fallback_models
    return all_models


def _get_all_deployments(all_models: list[str]) -> list[str]:
    deployment_id = get_settings().get("openai.deployment_id", None)
    fallback_deployments = get_settings().get("openai.fallback_deployments", [])
    if not isinstance(fallback_deployments, list) and fallback_deployments:
        fallback_deployments = [d.strip() for d in fallback_deployments.split(",")]
    if fallback_deployments:
        all_deployments = [deployment_id] + fallback_deployments
        if len(all_deployments) < len(all_models):
            raise ValueError(f"The number of deployments ({len(all_deployments)}) "
                             f"is less than the number of models ({len(all_models)})")
    else:
        all_deployments = [deployment_id] * len(all_models)
    return all_deployments


_RISK_KEYWORDS = ("auth", "security", "crypto", "token", "sql", "migration", "api", "route", "handler", "service", "db")


def _changed_line_count(file) -> int:
    """Added+removed patch lines; a cheap signal-density proxy for review priority."""
    patch = getattr(file, "patch", "") or ""
    if not isinstance(patch, str):
        return 0
    added, deleted = count_patch_lines(patch)
    return added + deleted


def _risk_priority_key(file):
    """Return (risk_score, changed_lines, filename) for risk-based file ordering.

    Higher risk_score => higher priority; changed-line count is the secondary
    signal (denser diffs carry more review surface), filename breaks ties
    deterministically. Falls back to a pure-Python keyword match when
    `rust_accel` is unavailable.
    """
    name = getattr(file, "filename", "") or ""
    name_l = name.lower()
    score = sum(1 for kw in _RISK_KEYWORDS if kw in name_l)
    return (score, _changed_line_count(file), name)


def risk_priority_sort(files):
    """Sort files so high-risk ones come first, using rust_accel when available.

    Returns a new list sorted by descending risk score, then descending changed-line
    count, then filename.
    """
    if _rust_risk_priority_sort is not None:
        try:
            return list(_rust_risk_priority_sort(files))
        except Exception:
            pass
    return sorted(files, key=_risk_priority_key, reverse=True)


def get_pr_multi_diffs(git_provider: GitProvider,
                       token_handler: TokenHandler,
                       model: str,
                       max_calls: int = 5,
                       add_line_numbers: bool = True,
                       return_remaining_files: bool = False,
                       prepared_diff: PreparedPRDiff | None = None,
                       output_token_reserve: Callable[[str, int], int] | None = None,
                       include_filtered_file_names: bool = True,
                       deleted_files: list | None = None,
                       *, return_coverage: bool = False):
    """
    Retrieves the diff files from a Git provider, sorts them by main language, and generates patches for each file.
    The patches are split into multiple groups based on the maximum number of tokens allowed for the given model.

    Args:
        git_provider (GitProvider): An object that provides access to Git provider APIs.
        token_handler (TokenHandler): An object that handles tokens in the context of a pull request.
        model (str): The name of the model.
        max_calls (int, optional): Maximum number of groups for split diffs; the full-diff fast path may still
            return one group. Defaults to 5.
        return_remaining_files (bool, optional): Also return the files the token budget left out, in the
            same shape as `get_pr_diff`. Files without a patch, and delete-only files, are not reported:
            nothing was omitted for them. Defaults to False.
        return_coverage (bool, optional): Return typed chunks, omitted files, and files whose emitted
            patch was clipped. Takes precedence over `return_remaining_files`. Defaults to False.
        prepared_diff (PreparedPRDiff, optional): Reuse compressed file data prepared by a preceding
            `get_pr_diff` call for the same model attempt. Defaults to None.

    Returns:
        List[str]: A list of final diff strings, split into multiple groups based on the maximum number
        of tokens allowed for the given model.
        With `return_remaining_files`, a tuple of that list and the list of omitted file names.
        With `return_coverage`, a `PackedPRDiffs` result including partially included file names.

    """
    can_reuse_prepared = (
        prepared_diff is not None
        and prepared_diff.file_dict is not None
        and prepared_diff.model == model
        and add_line_numbers
        and prepared_diff.add_line_numbers_to_hunks == add_line_numbers
        and (
            prepared_diff.attempt_budget.matches(model, token_handler)
            if prepared_diff.attempt_budget is not None
            else prepared_diff.token_handler is token_handler
        )
    )
    if can_reuse_prepared and prepared_diff.attempt_budget is not None:
        # Reuse the model-bound prompt count while honoring this call's reserve policy.
        budget = replace(prepared_diff.attempt_budget, output_token_reserve=output_token_reserve)
    else:
        budget = AttemptTokenBudget.for_attempt(
            model, token_handler, output_token_reserve=output_token_reserve
        )
    token_handler = budget.token_handler
    soft_token_budget = budget.available_tokens(
        OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD, preserve_minimum=True, clamp=False
    )

    def include_filtered_files(result):
        if not include_filtered_file_names:
            return result
        filtered_files = getattr(git_provider, "get_filtered_diff_file_names", lambda: [])()
        if not isinstance(filtered_files, (list, tuple)) or not filtered_files:
            return result
        if return_coverage:
            chunks, remaining = result.chunks, result.remaining_files_list
        elif return_remaining_files:
            chunks, remaining = result
        else:
            chunks, remaining = result, None
        hard_token_budget = budget.available_tokens(
            OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True, clamp=False
        )
        max_tokens = token_handler.prompt_tokens + hard_token_budget
        chunks = [append_filtered_file_names(chunk, git_provider, token_handler, max_tokens)
                  for chunk in chunks]
        if return_coverage:
            return replace(result, chunks=chunks)
        return (chunks, remaining) if return_remaining_files else chunks

    # The delta header is resolved lazily at return time so it reflects the
    # effective scope: the prepared-diff reuse path inherits the filtering
    # get_pr_diff already applied to the same request context, and the fresh
    # path below filters its own diff_files before packing.
    def with_delta_header(result):
        header = _delta_preamble(_resolve_delta_scope(git_provider))
        if not header:
            return result
        if return_coverage:
            return replace(result, chunks=[_with_delta_header(c, header) for c in result.chunks])
        if return_remaining_files:
            chunks, remaining = result
            return [_with_delta_header(c, header) for c in chunks], remaining
        return [_with_delta_header(c, header) for c in result]

    if can_reuse_prepared:
        return with_delta_header(include_filtered_files(_get_pr_multi_diffs_from_prepared(
            prepared_diff,
            token_handler,
            max_calls,
            return_remaining_files,
            soft_token_budget,
            return_coverage=return_coverage,
        )))

    diff_files = git_provider.get_diff_files()
    diff_files = apply_repo_review_file_filter(diff_files, git_provider)
    diff_files, _delta_scope = scope_diff_files_for_delta(diff_files, git_provider)
    diff_files = apply_review_size_caps(diff_files, git_provider)

    # Sort files by main language
    pr_languages = sort_files_by_main_languages(git_provider.get_languages(), diff_files)

    # Get the maximum number of extra lines before and after the patch
    PATCH_EXTRA_LINES_BEFORE = get_settings().config.patch_extra_lines_before
    PATCH_EXTRA_LINES_AFTER = get_settings().config.patch_extra_lines_after
    PATCH_EXTRA_LINES_BEFORE = cap_and_log_extra_lines(PATCH_EXTRA_LINES_BEFORE, "before")
    PATCH_EXTRA_LINES_AFTER = cap_and_log_extra_lines(PATCH_EXTRA_LINES_AFTER, "after")

    # First try a single run with the full diff and extended patch context.
    patches_extended, total_tokens, patches_extended_tokens = pr_generate_extended_diff(
        pr_languages, token_handler,
        add_line_numbers_to_hunks=add_line_numbers,
        patch_extra_lines_before=PATCH_EXTRA_LINES_BEFORE,
        patch_extra_lines_after=PATCH_EXTRA_LINES_AFTER,
        deleted_files=deleted_files,
        skip_file_tokens_below=soft_token_budget)

    # if we are under the limit, return the full diff
    if total_tokens - token_handler.prompt_tokens < soft_token_budget:
        full_diff_list = ["\n".join(patches_extended)] if patches_extended else []
        if return_coverage:
            result = PackedPRDiffs(full_diff_list, [], [])
        else:
            result = (full_diff_list, []) if return_remaining_files else full_diff_list
        return with_delta_header(include_filtered_files(result))

    # Release the discarded full diff before constructing chunked patches.
    del patches_extended

    # Sort files within each language group by tokens in descending order
    sorted_files = []
    for lang in pr_languages:
        sorted_files.extend(sorted(lang['files'], key=lambda x: x.tokens, reverse=True))

    # Risk-Priority Ordering for Large PRs: high-risk files first so the initial
    # chunks (bounded by max_calls) always contain the most important files.
    if get_settings().pr_reviewer.get("enable_large_pr_chunking", False):
        sorted_files = risk_priority_sort(sorted_files)
        # Opt-in: keep import-linked and test/impl-related files contiguous so
        # the additive packer is more likely to place them in the same chunk.
        if get_settings().pr_reviewer.get("semantic_chunking", False):
            sorted_files = semantic_file_order(sorted_files)

    # Build the same transformed file dictionary used by the prepared path, preserving the
    # descending token order established above. The shared packer then owns chunk boundaries,
    # large-patch policy, and remaining-file tracking for both paths.
    file_dict = {}
    for file in sorted_files:
        original_file_content_str = file.base_file
        new_file_content_str = file.head_file
        patch = file.patch
        if not patch:
            if not getattr(file, "content_fetch_failed", False):
                continue
            notice = _unreadable_file_notice(file)
            file_dict[file.filename] = {
                'patch': notice,
                'tokens': token_handler.count_tokens(notice),
                'edit_type': file.edit_type,
                'content_fetch_failed': True,
            }
            continue

        # Remove delete-only hunks
        patch = handle_patch_deletions(
            patch, original_file_content_str, new_file_content_str, file.filename, file.edit_type
        )
        if patch is None:
            continue

        # Add line numbers and metadata to the patch
        if add_line_numbers:
            patch = decouple_and_convert_to_hunks_with_lines_numbers(patch, file)
        else:
            patch = f"\n\n## File: '{file.filename.strip()}'\n\n{patch.strip("\r\n")}\n"

        # add AI-summary metadata to the patch
        if file.ai_file_summary and get_settings().get("config.enable_ai_metadata", False):
            patch = add_ai_summary_top_patch(file, patch)
        patch = _redact_patch_for_prompt(patch)
        new_patch_tokens = token_handler.count_tokens(patch)
        file_dict[file.filename] = {
            'patch': patch,
            'tokens': new_patch_tokens,
            'edit_type': file.edit_type,
        }

    return with_delta_header(include_filtered_files(_pack_pr_multi_diffs(
        file_dict,
        token_handler,
        max_calls,
        return_remaining_files,
        soft_token_budget,
        return_coverage=return_coverage,
    )))


def add_ai_metadata_to_diff_files(git_provider, pr_description_files):
    """
    Adds AI metadata to the diff files based on the PR description files (FilePatchInfo.ai_file_summary).
    """
    try:
        if not pr_description_files:
            get_logger().warning("PR description files are empty.")
            return
        available_files = {pr_file['full_file_name'].strip(): pr_file for pr_file in pr_description_files}
        diff_files = git_provider.get_diff_files()
        found_any_match = False
        for file in diff_files:
            filename = file.filename.strip()
            if filename in available_files:
                file.ai_file_summary = available_files[filename]
                found_any_match = True
        if not found_any_match:
            get_logger().error("Failed to find any matching files between PR description and diff files.",
                               artifact={"pr_description_files": pr_description_files})
    except Exception as e:
        get_logger().error(f"Failed to add AI metadata to diff files: {e}",
                           artifact={"traceback": traceback.format_exc()})


def add_ai_summary_top_patch(file, full_extended_patch):
    try:
        # below every instance of '## File: ...' in the patch, add the ai-summary metadata
        full_extended_patch_lines = full_extended_patch.split("\n")
        for i, line in enumerate(full_extended_patch_lines):
            if line.startswith("## File:") or line.startswith("## file:"):
                full_extended_patch_lines.insert(
                    i + 1, f"### AI-generated changes summary:\n{file.ai_file_summary['long_summary']}"
                )
                full_extended_patch = "\n".join(full_extended_patch_lines)
                return full_extended_patch

        # if no '## File: ...' was found
        return full_extended_patch
    except Exception as e:
        get_logger().error(f"Failed to add AI summary to the top of the patch: {e}",
                           artifact={"traceback": traceback.format_exc()})
        return full_extended_patch
