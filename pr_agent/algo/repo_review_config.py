"""Greptile-style repo-level review configuration (``.shino-review.json``).

Repos may drop a plain-JSON config at the repository root (or under
``.github/``) to tune PR-Agent deterministically — no LLM cost:

    {
      "ignorePatterns": ["docs/**", "*.snap"],
      "strictness": 1 | 2 | 3,
      "commentTypes": ["logic", "security", "performance", "style"],
      "autoReview": ["open", "push", "rebase"],
      "reviewDrafts": true,
      "oncePerPr": false,
      "prFilters": {
        "labels": [], "excludeLabels": [],
        "authors": [], "excludeAuthors": [],
        "branches": [], "excludeBranches": [],
        "ignoreTitles": [], "allowOnlyFolders": [], "ignoreBotAuthors": []
      },
      "statusCheck": true,
      "commentRouting": {"inlineMinSeverity": "P1", "maxInlineFindings": 10,
                         "maxSummaryFindings": 10},
      "showResolvedFindings": true,
      "showContextSources": true,
      "autoEffort": false,
      "mergeRiskLabels": false,
      "reviewEffortLabels": false,
      "preMergeChecks": ["<check-run name>"],
      "tools": {"<tool>": true | false},
      "publishInProgressComment": false,
      "notifyOnReReview": true,
      "showPreviousReviews": false,
      "findingSections": {"description": true, "code": true,
                          "recommendation": true},
      "customRules": ["<natural-language rule>"],
      "exclusions": ["<natural-language exclusion>"],
      "maxFiles": 100,
      "maxHunks": 400
    }

Every field is optional; an absent or unreadable file yields ``{}`` and the
feature degrades silently. The service usually has no local clone of the
reviewed repo, so the file is fetched through the git provider's
``get_repo_file_content`` API (same mechanism repo-context files use); a
local checkout — provider ``repo_path``/``repo_root``/``local_repo_path``
attributes or ``SHINO_REVIEW_CONFIG_ROOT`` — is preferred when present
because it is mtime-keyed instead of TTL-keyed.

``maxFiles``/``maxHunks`` are per-repo overrides of the global
``[config] max_review_files``/``max_review_hunks`` caps (0 = unlimited, values
clamped to 500); when present they win over the global settings for that repo.

``oncePerPr`` (default off) limits AUTO-triggered reviews to the first one per
PR — subsequent auto commands (push/review triggers) are skipped once a
successful review run exists in the run store. Manual ``/review`` is unaffected.

``commentTypes`` is parsed for forward compatibility but currently has no
effect: the review prompt has no per-type sections and there is no existing
severity/type filter knob in ``configuration.toml`` to map it onto, so
silently dropping finding classes would be dishonest. ``statusCheck`` is
likewise parsed but unused (reserved for status-check publishing).

``commentRouting`` is the per-repo comment-placement policy (Qodo
``comments_location_policy``/``inline_comments_severity_threshold``
equivalent): its mere presence opts the repo into inline key-issue comments
even when the global ``pr_reviewer.inline_key_issues`` is false.
``inlineMinSeverity`` (P0-P3) keeps only findings at or above that severity
for inline comments — the rest stay summary-only. ``maxInlineFindings``
caps new inline comments per review (0/absent = no cap). ``maxSummaryFindings``
caps the findings rendered in the summary comment (absent = 10, 0 = no cap).

``showResolvedFindings`` (default true) gates the collapsed "Resolved
findings" section; ``showContextSources`` (default true) gates the one-line
context-feeds footer. Both only suppress rendering — the underlying data is
still computed.

``autoEffort`` (default false) enables PR-size effort routing for plain
``/review`` commands: small diffs get the ``fast`` preset, large diffs the
``deep`` preset (see :func:`auto_effort_preset`); an explicit
``/review deep|fast`` always wins. ``mergeRiskLabels`` (default false)
publishes a single ``merge-risk: low|medium|high`` PR label derived from the
deterministic merge-readiness score. ``publishInProgressComment`` (default
false) posts a temporary "reviewing…" comment for auto-triggered reviews
(the manual-command progress comment already exists). ``notifyOnReReview``
(default true) appends an "Updated for latest commit" line when the run
store proves a prior successful review. ``showPreviousReviews`` (default
false) renders a compact previous-reviews footer from the run store.
``findingSections`` toggles the description/code/recommendation parts of
rendered inline findings; absent keys default to true.

``reviewEffortLabels`` (default false) publishes a single
``review-effort: lite|moderate|comprehensive`` PR label derived from the
same PR-size preset routing as ``autoEffort``. ``preMergeChecks`` (max 20
check-run names) appends a bounded warning block to the review summary when
a configured check is failing or absent — deterministic, no LLM cost.
``tools`` maps static-triage tool names to booleans: ``false`` disables that
tool for the repo, ``true`` keeps/enables it; an absent key leaves the
env/default tool selection untouched.

CodeRabbit-parity keys (``.shino-review.json`` or a root
``.coderabbit.yaml``/``.coderabbit.yml`` — the shino file always wins when
both exist; other CodeRabbit keys are ignored silently):

    "pathInstructions": [{"path": "<glob>", "instructions": "<text>"}],
    "pathFilters": {"include": ["<glob>"], "exclude": ["<glob>"]},
    "profile": "quiet" | "chill" | "assertive",
    "customRules": ["<natural-language rule>", {"name": "...", "rule": "..."}],
    "exclusions": ["<natural-language exclusion>"]

``customRules`` (max 10 entries, each capped at 1000 chars) injects a bounded
CUSTOM RULES block into ``repo_context`` — Graphite-style natural-language
review rules applied repo-wide. ``exclusions`` (max 10, 500 chars each) injects
a REVIEW EXCLUSIONS block telling the model what NOT to comment on. Both are
prompt-level guidance, like Graphite's own NL rules; see
:func:`custom_rules_context`.

``pathInstructions`` (max 10 entries, instructions capped at 2000 chars each)
injects a ``### Path instructions: <glob>`` block into ``repo_context`` for
every changed file matching the entry's glob (fnmatch, same semantics as
``ignorePatterns``); see :func:`path_instruction_blocks`.

``pathFilters`` further restricts which files are reviewed, evaluated inside
``is_ignored_path`` after ``ignorePatterns``: a file matching any
``exclude`` glob is ignored, and when ``include`` is non-empty only files
matching at least one include glob survive (exclusions always win).

``profile`` maps onto the same ``pr_reviewer`` overrides as ``strictness``
when no explicit ``strictness`` key is present (an explicit ``strictness``
always wins): ``quiet`` ≈ strictness 3 with tighter caps
(``num_max_findings=1``, ``finding_confidence_threshold=0.8``), ``chill`` is
the current defaults (no overrides), ``assertive`` surfaces more findings
(``num_max_findings=5``, ``finding_confidence_threshold=0.45``).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from pr_agent.algo.quality_gate import sanitize_conditions
from pr_agent.log import get_logger

# Shino JSON candidates first so `.shino-review.json` always wins over a
# CodeRabbit file when both exist; the YAML fallbacks are only probed when
# every shino candidate is absent (V2 tolerant import).
CONFIG_FILE_CANDIDATES = (
    ".shino-review.json",
    ".github/shino-review.json",
    ".coderabbit.yaml",
    ".coderabbit.yml",
)

# Remote (provider-API) fetches cannot be keyed on mtime, so they refresh on
# a short TTL instead. Local files re-stat on every call and are free.
_REMOTE_CACHE_TTL_SECONDS = 300.0
# Hard cap on entries so a busy multi-repo server cannot grow the cache
# without bound; oldest entries are evicted first.
_CACHE_MAX_ENTRIES = 256

# Local-checkout discovery mirrors repo_knowledge._local_repo_root.
_ENV_ROOT = "SHINO_REVIEW_CONFIG_ROOT"

_COMMENT_TYPES = frozenset({"logic", "security", "performance", "style"})
_AUTO_REVIEW_EVENTS = frozenset({"open", "push", "rebase"})
# Ceiling for repo-level maxFiles/maxHunks overrides.
_MAX_REVIEW_CAP = 500
_PR_FILTER_LISTS = (
    "labels", "excludeLabels", "authors", "excludeAuthors",
    "branches", "excludeBranches",
    "ignoreTitles", "allowOnlyFolders", "ignoreBotAuthors",
)
_COMMENT_ROUTING_SEVERITIES = frozenset({"P0", "P1", "P2", "P3"})
_FINDING_SECTION_KEYS = ("description", "code", "recommendation")
_PROFILES = frozenset({"quiet", "chill", "assertive"})
# pathInstructions bounds: at most this many entries survive sanitizing, and
# each entry's instructions text is truncated to this many characters.
_PATH_INSTRUCTIONS_MAX_ENTRIES = 10
_PATH_INSTRUCTIONS_MAX_CHARS = 2000
_CUSTOM_RULES_MAX_ENTRIES = 10
_CUSTOM_RULE_MAX_CHARS = 1000
_EXCLUSIONS_MAX_ENTRIES = 10
_EXCLUSIONS_MAX_CHARS = 500
_CUSTOM_RULES_CONTEXT_MAX_CHARS = 4000
# Total characters of path-instruction blocks injected into repo_context.
PATH_INSTRUCTIONS_CONTEXT_MAX_CHARS = 8192
# preMergeChecks bounds: at most this many check names survive sanitizing,
# each truncated to this many characters.
_PRE_MERGE_CHECKS_MAX = 20
_PRE_MERGE_CHECK_NAME_MAX = 200
# tools map bounds for the static-triage per-repo tool toggles.
_TOOLS_MAX_ENTRIES = 50
_TOOL_NAME_MAX = 100

# Filenames already warned about for malformed YAML — warn once per file per
# process instead of once per review.
_yaml_warned: set[str] = set()

_cache: dict[str, dict[str, Any]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    """Drop all cached configs (tests and explicit invalidation)."""
    with _cache_lock:
        _cache.clear()
    _yaml_warned.clear()


def _repo_slug_from_provider(provider: Any) -> str:
    for attr in ("repo_slug", "repo_full_name", "repo"):
        value = getattr(provider, attr, None)
        if isinstance(value, str) and "/" in value:
            return value.strip().strip("/")
    pr_url = ""
    try:
        pr_url = provider.get_pr_url() or ""
    except Exception:
        pass
    if not pr_url:
        pr_url = getattr(getattr(provider, "pr", None), "url", "") or ""
    if not pr_url:
        return ""
    try:
        from pr_agent.servers.review_upgrade import repo_slug_from_url

        return repo_slug_from_url(pr_url)
    except Exception:
        return ""


def _resolve_provider(source: Any) -> Any:
    """Accept a provider instance, a PR/api URL string, or None."""
    if source is None or isinstance(source, str):
        if source is None:
            return None
        if source.strip():
            try:
                from pr_agent.git_providers import get_git_provider_with_context

                return get_git_provider_with_context(pr_url=source)
            except Exception as e:
                get_logger().debug(
                    f"repo_review_config: no provider for {source!r}: {type(e).__name__}")
        return None
    # Anything else is treated as a provider-like object; file access is
    # duck-typed and every failure path degrades to "no config".
    return source


def _local_repo_root(provider: Any) -> Path | None:
    override = os.environ.get(_ENV_ROOT, "").strip()
    candidates = []
    if override:
        candidates.append(Path(override).expanduser())
    if provider is not None:
        for attr in ("repo_path", "repo_root", "local_repo_path"):
            value = getattr(provider, attr, None)
            if value:
                candidates.append(Path(value))
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate.resolve()
        except OSError:
            continue
    return None


def _file_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
        return (stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None


def _read_local_config(root: Path) -> tuple[str, str] | None:
    """Return ``(candidate_path, raw_text)`` for the first local config found."""
    for candidate in CONFIG_FILE_CANDIDATES:
        path = root / candidate
        try:
            if not path.is_file() or path.stat().st_size > 1_000_000:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        return candidate, text
    return None


def _fetch_remote_config(provider: Any) -> tuple[str, str] | None:
    """Return ``(candidate_path, raw_text)`` via the provider file API."""
    fetch = getattr(provider, "get_repo_file_content", None)
    if not callable(fetch):
        return None
    # Only providers that actually override the base no-op are useful; the
    # base implementation returns "" for every path, which would mask the
    # second candidate path.
    from pr_agent.git_providers.git_provider import GitProvider

    if getattr(type(provider), "get_repo_file_content", None) is GitProvider.get_repo_file_content:
        return None
    for candidate in CONFIG_FILE_CANDIDATES:
        try:
            content = fetch(candidate)
        except Exception as e:
            get_logger().debug(
                f"repo_review_config: fetch failed for {candidate}: {type(e).__name__}")
            content = ""
        if isinstance(content, str) and content.strip():
            return candidate, content
    return None


def _parse_config(raw: str, source_desc: str, filename: str = "") -> dict:
    name = filename or source_desc.rsplit(":", 1)[-1]
    if name.endswith((".yaml", ".yml")):
        return _parse_yaml_config(raw, source_desc)
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        get_logger().warning(
            f"repo_review_config: invalid JSON in {source_desc}: {e}; ignoring")
        return {}
    if not isinstance(data, dict):
        get_logger().warning(
            f"repo_review_config: {source_desc} is not a JSON object; ignoring")
        return {}
    return _sanitize(data)


def _parse_yaml_config(raw: str, source_desc: str) -> dict:
    """Parse a CodeRabbit ``.coderabbit.yaml`` subset into our config shape.

    Only the V2 keys we honor are mapped — ``reviews.path_filters`` (list of
    globs, ``!`` prefix marks an exclusion), ``reviews.profile`` and
    ``reviews.path_instructions``. Everything else is ignored silently, like
    CodeRabbit's own tolerant config handling. A YAML parse failure or a
    non-mapping document is treated as "no config" and warned about once per
    file.
    """
    try:
        import yaml
    except ImportError:
        get_logger().warning(
            "repo_review_config: PyYAML unavailable; ignoring "
            f"{source_desc}")
        return {}
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as e:
        if source_desc not in _yaml_warned:
            _yaml_warned.add(source_desc)
            get_logger().warning(
                f"repo_review_config: invalid YAML in {source_desc}: {e}; ignoring")
        return {}
    if not isinstance(data, dict):
        if source_desc not in _yaml_warned:
            _yaml_warned.add(source_desc)
            get_logger().warning(
                f"repo_review_config: {source_desc} is not a YAML mapping; ignoring")
        return {}
    reviews = data.get("reviews")
    if not isinstance(reviews, dict):
        return {}
    mapped: dict[str, Any] = {}
    path_filters = reviews.get("path_filters")
    if isinstance(path_filters, dict):
        # Tolerate {"include": [...], "exclude": [...]} too.
        mapped["pathFilters"] = path_filters
    elif isinstance(path_filters, list):
        include: list[str] = []
        exclude: list[str] = []
        for item in path_filters:
            if not isinstance(item, str) or not item.strip():
                continue
            glob = item.strip()
            if glob.startswith("!"):
                exclude.append(glob[1:].strip())
            else:
                include.append(glob)
        mapped["pathFilters"] = {"include": include, "exclude": exclude}
    profile = reviews.get("profile")
    if isinstance(profile, str):
        mapped["profile"] = profile
    path_instructions = reviews.get("path_instructions")
    if isinstance(path_instructions, list):
        mapped["pathInstructions"] = path_instructions
    return _sanitize(mapped)


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str) and item.strip()]


def _sanitize(data: dict) -> dict:
    """Keep only known keys with sane types; drop the rest silently."""
    cfg: dict[str, Any] = {}

    ignore = _str_list(data.get("ignorePatterns"))
    if ignore:
        cfg["ignorePatterns"] = ignore

    strictness = data.get("strictness")
    if isinstance(strictness, bool):
        pass  # bool is an int subclass; reject it explicitly
    elif isinstance(strictness, int) and strictness in (1, 2, 3):
        cfg["strictness"] = strictness
    elif strictness is not None:
        get_logger().warning(
            f"repo_review_config: strictness must be 1, 2 or 3, got {strictness!r}; ignored")

    comment_types = _str_list(data.get("commentTypes"))
    if comment_types:
        cfg["commentTypes"] = [t for t in comment_types if t in _COMMENT_TYPES]

    auto_review = _str_list(data.get("autoReview"))
    if auto_review:
        cfg["autoReview"] = [e for e in auto_review if e in _AUTO_REVIEW_EVENTS]

    if isinstance(data.get("reviewDrafts"), bool):
        cfg["reviewDrafts"] = data["reviewDrafts"]

    if isinstance(data.get("oncePerPr"), bool):
        cfg["oncePerPr"] = data["oncePerPr"]

    filters = data.get("prFilters")
    if isinstance(filters, dict):
        cfg["prFilters"] = {
            key: _str_list(filters.get(key)) for key in _PR_FILTER_LISTS
        }

    if isinstance(data.get("statusCheck"), bool):
        cfg["statusCheck"] = data["statusCheck"]

    # Presence of the key (even an empty object) is the per-repo opt-in for
    # inline comments; consumers must check `isinstance(..., dict)`, not truth.
    routing = data.get("commentRouting")
    if isinstance(routing, dict):
        cfg["commentRouting"] = _sanitize_comment_routing(routing)

    if isinstance(data.get("showResolvedFindings"), bool):
        cfg["showResolvedFindings"] = data["showResolvedFindings"]

    if isinstance(data.get("showContextSources"), bool):
        cfg["showContextSources"] = data["showContextSources"]

    for key in ("autoEffort", "mergeRiskLabels", "reviewEffortLabels",
                "publishInProgressComment", "notifyOnReReview",
                "showPreviousReviews"):
        if isinstance(data.get(key), bool):
            cfg[key] = data[key]

    # preMergeChecks: check-run/commit-status names verified after the review;
    # non-empty strings only, capped count and per-name length.
    pre_merge = _str_list(data.get("preMergeChecks"))
    if pre_merge:
        cfg["preMergeChecks"] = [
            name[:_PRE_MERGE_CHECK_NAME_MAX]
            for name in pre_merge[:_PRE_MERGE_CHECKS_MAX]
        ]

    # qualityGate (SonarQube-inspired): {"enabled": bool,
    # "conditions": [{"metric","op","value"}], "ignoreSmallPrs":
    # {"maxHunks": int}}. Conditions use error-predicate semantics — the gate
    # fails when any evaluates true. Sanitized by quality_gate module rules.
    gate = data.get("qualityGate")
    if isinstance(gate, dict):
        gate_out: dict = {}
        if isinstance(gate.get("enabled"), bool):
            gate_out["enabled"] = gate["enabled"]
        conditions = sanitize_conditions(gate.get("conditions"))
        if conditions:
            gate_out["conditions"] = conditions
        small = gate.get("ignoreSmallPrs")
        if isinstance(small, dict):
            max_hunks = small.get("maxHunks")
            if isinstance(max_hunks, (int, float)) and not isinstance(max_hunks, bool) \
                    and 0 < max_hunks <= 10000:
                gate_out["ignoreSmallPrs"] = {"maxHunks": int(max_hunks)}
        if gate_out:
            cfg["qualityGate"] = gate_out

    # tools: static-triage per-tool toggles {"ruff": false, ...}; only boolean
    # values survive. An empty/absent map is dropped — it would mean "current
    # behavior" anyway.
    tools = data.get("tools")
    if isinstance(tools, dict):
        tools_out: dict[str, bool] = {}
        for raw_name, enabled in tools.items():
            if len(tools_out) >= _TOOLS_MAX_ENTRIES:
                break
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            if not isinstance(enabled, bool):
                continue
            tools_out[" ".join(raw_name.split())[:_TOOL_NAME_MAX]] = enabled
        if tools_out:
            cfg["tools"] = tools_out

    # findingSections: per-section render toggles for inline findings. Only
    # boolean values survive; absent keys keep their default (rendered).
    sections = data.get("findingSections")
    if isinstance(sections, dict):
        cfg["findingSections"] = {
            key: sections[key]
            for key in _FINDING_SECTION_KEYS
            if isinstance(sections.get(key), bool)
        }

    # pathFilters (CodeRabbit path_filters parity): {"include": [...],
    # "exclude": [...]} globs. Absent/empty lists are dropped; an entirely
    # empty object is meaningless and also dropped.
    path_filters = data.get("pathFilters")
    if isinstance(path_filters, dict):
        pf_out = {
            key: _str_list(path_filters.get(key))
            for key in ("include", "exclude")
        }
        pf_out = {k: v for k, v in pf_out.items() if v}
        if pf_out:
            cfg["pathFilters"] = pf_out

    # pathInstructions: per-glob review instructions, max 10 entries with
    # instructions truncated to 2000 chars each.
    path_instructions = data.get("pathInstructions")
    if isinstance(path_instructions, list):
        entries = []
        for item in path_instructions:
            if len(entries) >= _PATH_INSTRUCTIONS_MAX_ENTRIES:
                break
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            instructions = item.get("instructions")
            if not isinstance(path, str) or not path.strip():
                continue
            if not isinstance(instructions, str) or not instructions.strip():
                continue
            entries.append({
                "path": path.strip(),
                "instructions": instructions.strip()[:_PATH_INSTRUCTIONS_MAX_CHARS],
            })
        if entries:
            cfg["pathInstructions"] = entries

    # customRules (Graphite custom-rules parity): natural-language review
    # rules, each a plain string or {"name", "rule"}. Rendered as a bounded
    # CUSTOM RULES block; the model applies them like pathInstructions but
    # repo-wide. exclusions are the inverse: natural-language "do not comment
    # on …" guidance rendered as REVIEW EXCLUSIONS. Both are prompt-level —
    # like Graphite's own NL rules they cannot be enforced deterministically.
    custom_rules = data.get("customRules")
    if isinstance(custom_rules, list):
        rules_out: list[str] = []
        for item in custom_rules:
            if len(rules_out) >= _CUSTOM_RULES_MAX_ENTRIES:
                break
            text = ""
            if isinstance(item, str):
                text = item.strip()
            elif isinstance(item, dict):
                name = item.get("name")
                rule = item.get("rule")
                if isinstance(rule, str) and rule.strip():
                    label = name.strip() if isinstance(name, str) and name.strip() else "rule"
                    text = f"{label}: {rule.strip()}"
            if text:
                rules_out.append(" ".join(text.split())[:_CUSTOM_RULE_MAX_CHARS])
        if rules_out:
            cfg["customRules"] = rules_out

    exclusions = _str_list(data.get("exclusions"))
    if exclusions:
        cfg["exclusions"] = [
            " ".join(e.split())[:_EXCLUSIONS_MAX_CHARS]
            for e in exclusions[:_EXCLUSIONS_MAX_ENTRIES]
        ]

    profile = data.get("profile")
    if isinstance(profile, str) and profile.strip().lower() in _PROFILES:
        cfg["profile"] = profile.strip().lower()
    elif profile is not None:
        get_logger().warning(
            f"repo_review_config: profile must be one of "
            f"{sorted(_PROFILES)}, got {profile!r}; ignored")

    # Per-repo review-size caps; ints >= 0, clamped to a sane ceiling. Absent
    # means "use the global [config] max_review_files/max_review_hunks".
    for key, out_key in (("maxFiles", "maxFiles"), ("maxHunks", "maxHunks")):
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and value >= 0:
            cfg[out_key] = min(value, _MAX_REVIEW_CAP)
        elif value is not None:
            get_logger().warning(
                f"repo_review_config: {key} must be a non-negative integer, "
                f"got {value!r}; ignored")

    return cfg


def _nonneg_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    return None


def _sanitize_comment_routing(routing: dict) -> dict:
    """Keep only known commentRouting keys with sane types."""
    out: dict[str, Any] = {}
    severity = routing.get("inlineMinSeverity")
    if isinstance(severity, str) and severity.strip().upper() in _COMMENT_ROUTING_SEVERITIES:
        out["inlineMinSeverity"] = severity.strip().upper()
    elif severity is not None:
        get_logger().warning(
            f"repo_review_config: commentRouting.inlineMinSeverity must be one of "
            f"P0-P3, got {severity!r}; ignored")
    for key in ("maxInlineFindings", "maxSummaryFindings"):
        value = _nonneg_int(routing.get(key))
        if value is not None:
            out[key] = value
        elif routing.get(key) is not None:
            get_logger().warning(
                f"repo_review_config: commentRouting.{key} must be a non-negative "
                f"integer, got {routing.get(key)!r}; ignored")
    return out


def _cache_get(key: str) -> dict | None:
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return None
        if entry["kind"] == "local":
            # Re-stat cheaply; a changed file busts the entry.
            sig = _file_signature(Path(entry["path"]))
            if sig != entry["sig"]:
                return None
        elif time.monotonic() - entry["fetched_at"] > _REMOTE_CACHE_TTL_SECONDS:
            return None
        return entry["cfg"]


def _cache_put(key: str, entry: dict) -> None:
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX_ENTRIES:
            oldest = min(_cache, key=lambda k: _cache[k]["fetched_at"])
            _cache.pop(oldest, None)
        _cache[key] = entry


def load_repo_review_config(repo: str = "", source: Any = None) -> dict:
    """Load and cache the repo's ``.shino-review.json``; ``{}`` when absent.

    ``repo`` is the ``owner/name`` slug used for the cache key (derived from
    ``source`` when empty). ``source`` is a git provider instance or a PR/api
    URL string; local checkout roots on the provider win over the file API.
    """
    provider = _resolve_provider(source)
    if not repo and provider is not None:
        repo = _repo_slug_from_provider(provider)
    if not repo:
        return {}
    repo = repo.strip().strip("/")

    root = _local_repo_root(provider)
    if root is not None:
        found = _read_local_config(root)
        if found is not None:
            rel_path, raw = found
            key = f"{repo}|local|{rel_path}"
            cached = _cache_get(key)
            if cached is not None:
                return cached
            cfg = _parse_config(raw, f"{root / rel_path}", filename=rel_path)
            sig = _file_signature(root / rel_path)
            _cache_put(key, {
                "kind": "local", "path": str(root / rel_path),
                "sig": sig, "cfg": cfg, "fetched_at": time.monotonic(),
            })
            return cfg
        # A local checkout without the file means the repo has no config;
        # do not fall through to the API (the checkout is authoritative).
        return {}

    if provider is None:
        return {}

    absent_key = f"{repo}|api|absent"
    if _cache_get(absent_key) is not None:
        return {}
    for candidate in CONFIG_FILE_CANDIDATES:
        key = f"{repo}|api|{candidate}"
        cached = _cache_get(key)
        if cached is not None:
            return cached

    found = _fetch_remote_config(provider)
    if found is None:
        # Cache the negative result too — a repo without the file would
        # otherwise cost one API call per review event.
        if _cache_get(absent_key) is None:
            _cache_put(absent_key, {
                "kind": "remote", "cfg": {},
                "fetched_at": time.monotonic(),
            })
        return {}
    rel_path, raw = found
    key = f"{repo}|api|{rel_path}"
    cfg = _parse_config(raw, f"{repo}:{rel_path}", filename=rel_path)
    _cache_put(key, {
        "kind": "remote", "cfg": cfg, "fetched_at": time.monotonic(),
    })
    return cfg


def _match_any(filename: str, patterns: list[str]) -> bool:
    name = filename.replace("\\", "/").lstrip("/")
    base = name.rsplit("/", 1)[-1]
    for pattern in patterns:
        pat = pattern.replace("\\", "/").lstrip("/")
        if not pat:
            continue
        if fnmatch.fnmatchcase(name, pat) or fnmatch.fnmatchcase(base, pat):
            return True
        # fnmatch '*' already crosses '/', so "docs/**" matches nested paths
        # while "*.snap" also matches on the basename anywhere in the tree.
    return False


def is_ignored_path(cfg: dict, filename: str) -> bool:
    """True when ``filename`` is excluded from review by repo config.

    ``ignorePatterns`` globs are checked first; ``pathFilters`` then applies
    on top (CodeRabbit ``path_filters`` semantics): any ``exclude`` glob
    match ignores the file, and when ``include`` is non-empty a file matching
    no include glob is ignored too — exclusions always win over inclusions.

    Matching is fnmatch-style against the repo-relative path AND the bare
    basename, so ``*.snap`` ignores the file anywhere while ``docs/**`` is
    anchored at the repo root.
    """
    if not cfg or not filename:
        return False
    name = str(filename)
    patterns = cfg.get("ignorePatterns") or []
    if _match_any(name, patterns):
        return True
    path_filters = cfg.get("pathFilters")
    if not isinstance(path_filters, dict):
        return False
    if _match_any(name, path_filters.get("exclude") or []):
        return True
    include = path_filters.get("include") or []
    if include and not _match_any(name, include):
        return True
    return False


def path_instruction_blocks(cfg: dict, filenames, max_chars: int = PATH_INSTRUCTIONS_CONTEXT_MAX_CHARS) -> list[str]:
    """Render ``pathInstructions`` entries that match the changed files.

    Returns one ``### Path instructions: <glob>`` block per config entry whose
    glob matches at least one of ``filenames`` (fnmatch, same semantics as
    ``ignorePatterns``). Identical ``(path, instructions)`` pairs are deduped
    and the total rendered size is capped at ``max_chars`` so a hostile or
    careless config cannot flood the prompt.
    """
    entries = (cfg or {}).get("pathInstructions") or []
    names = [str(f) for f in (filenames or []) if f]
    if not entries or not names:
        return []
    seen: set[tuple[str, str]] = set()
    blocks: list[str] = []
    total = 0
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        glob = str(entry.get("path") or "").strip()
        instructions = str(entry.get("instructions") or "").strip()
        if not glob or not instructions:
            continue
        key = (glob, instructions)
        if key in seen:
            continue
        seen.add(key)
        if not any(_match_any(name, [glob]) for name in names):
            continue
        block = f"### Path instructions: {glob}\n{instructions}"
        if total + len(block) > max_chars:
            continue
        blocks.append(block)
        total += len(block)
    return blocks


def custom_rules_context(cfg: dict) -> str:
    """Render ``customRules`` + ``exclusions`` as one bounded repo_context block.

    Graphite parity: teams write plain-language rules ("never expose stack
    traces") and exclusions ("do not comment on missing return keywords in
    Kotlin single-expression functions") instead of YAML. Both are injected
    verbatim as untrusted prompt guidance — the model decides applicability,
    exactly like Graphite's UI-managed rules. Returns "" when the config has
    neither key; total size capped at ``_CUSTOM_RULES_CONTEXT_MAX_CHARS``.
    """
    cfg = cfg or {}
    raw_rules = cfg.get("customRules") or []
    rules: list[str] = []
    for item in raw_rules:
        if isinstance(item, dict):
            rule = item.get("rule")
            if not isinstance(rule, str) or not rule.strip():
                continue
            name = item.get("name")
            label = name.strip() if isinstance(name, str) and name.strip() else "rule"
            item = f"{label}: {rule.strip()}"
        text = str(item).strip()
        if text:
            rules.append(text)
    exclusions = [str(e).strip() for e in (cfg.get("exclusions") or []) if str(e).strip()]
    if not rules and not exclusions:
        return ""
    lines: list[str] = []
    if rules:
        lines.append("### Custom rules")
        lines.append("Apply these repo rules when they are relevant to the diff. "
                     "Each rule is a team standard; cite the rule name in the "
                     "finding when a violation is flagged.")
        lines.extend(f"- {r}" for r in rules)
    if exclusions:
        lines.append("### Review exclusions")
        lines.append("Do NOT leave comments for the situations below, even if "
                     "they look like issues:")
        lines.extend(f"- {e}" for e in exclusions)
    block = "\n".join(lines)
    if len(block) > _CUSTOM_RULES_CONTEXT_MAX_CHARS:
        block = block[:_CUSTOM_RULES_CONTEXT_MAX_CHARS].rstrip() + "\n…(truncated)"
    return block


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def webhook_action_to_review_event(action: Any) -> str:
    """Map a GitHub PR webhook action to an ``autoReview`` event name.

    ``opened``/``reopened``/``ready_for_review`` -> ``open``;
    ``synchronize`` -> ``push``. Anything else (``edited``, unknown actions)
    returns ``""`` and callers must not filter on ``autoReview`` — only what
    is determinable is enforced.
    """
    a = _norm(action)
    if a in ("opened", "reopened", "ready_for_review"):
        return "open"
    if a == "synchronize":
        return "push"
    return ""


def should_review_pr(cfg: dict, pr_meta: dict) -> tuple[bool, str]:
    """Decide whether an AUTO-triggered review should run for this PR.

    ``pr_meta`` keys (all optional): ``labels``, ``author``, ``head_branch``,
    ``base_branch``, ``draft``, ``event`` (an ``autoReview`` event name or a
    raw webhook action, normalized via :func:`webhook_action_to_review_event`),
    ``title`` (PR title, for ``ignoreTitles``), ``changed_files`` (iterable of
    paths or file-like dicts, for ``allowOnlyFolders`` — absent/empty fails
    open). Returns ``(allowed, reason)``; ``reason`` is "" when allowed.
    """
    if not cfg:
        return True, ""

    filters = cfg.get("prFilters") or {}
    labels = {_norm(v) for v in _as_list(pr_meta.get("labels"))}
    include_labels = {_norm(v) for v in filters.get("labels", [])}
    if include_labels and not (labels & include_labels):
        return False, "prFilters.labels: PR lacks a required label"
    exclude_labels = {_norm(v) for v in filters.get("excludeLabels", [])}
    if exclude_labels and (labels & exclude_labels):
        return False, "prFilters.excludeLabels: PR has an excluded label"

    author = _norm(pr_meta.get("author"))
    if author:
        authors = {_norm(v) for v in filters.get("authors", [])}
        if authors and author not in authors:
            return False, "prFilters.authors: author not in allowlist"
        if author in {_norm(v) for v in filters.get("excludeAuthors", [])}:
            return False, "prFilters.excludeAuthors: author excluded"
    # No author in pr_meta: author filters cannot be evaluated, fail open.

    # ignoreBotAuthors: case-insensitive substring match on the login, so
    # "dependabot" covers "dependabot[bot]" and "renovate-bot".
    bot_authors = {_norm(v) for v in filters.get("ignoreBotAuthors", []) if _norm(v)}
    if author and bot_authors and any(b in author for b in bot_authors):
        return False, "prFilters.ignoreBotAuthors: bot author excluded"

    # ignoreTitles: case-insensitive regex search on the PR title. A pattern
    # that does not compile is warned about and skipped (fail open).
    title = str(pr_meta.get("title") or "")
    if title:
        for pattern in filters.get("ignoreTitles") or []:
            try:
                if re.search(str(pattern), title, re.IGNORECASE):
                    return False, f"prFilters.ignoreTitles: title matches {pattern!r}"
            except re.error:
                get_logger().warning(
                    f"repo_review_config: ignoreTitles pattern {pattern!r} is not a "
                    "valid regex; ignored")

    head = _norm(pr_meta.get("head_branch"))
    base = _norm(pr_meta.get("base_branch"))
    # Branch filters are fnmatch globs so "release/*" works; labels and
    # authors stay exact (case-insensitive) matches.
    def _branch_match(patterns: list[str], branch: str) -> bool:
        return bool(branch) and any(
            fnmatch.fnmatchcase(branch, _norm(p)) for p in patterns)

    branches = filters.get("branches", [])
    exclude_branches = filters.get("excludeBranches", [])
    if branches and not (_branch_match(branches, head) or _branch_match(branches, base)):
        return False, "prFilters.branches: neither head nor base branch matches"
    if _branch_match(exclude_branches, head) or _branch_match(exclude_branches, base):
        return False, "prFilters.excludeBranches: branch excluded"

    # allowOnlyFolders: skip auto-review unless the diff touches an allowlisted
    # folder (fnmatch globs, same semantics as ignorePatterns). Without a file
    # list the filter cannot be evaluated — fail open.
    allow_folders = filters.get("allowOnlyFolders") or []
    if allow_folders:
        changed_names = []
        for item in _as_list(pr_meta.get("changed_files")):
            if isinstance(item, str):
                changed_names.append(item)
            elif isinstance(item, dict):
                for key in ("filename", "new_path", "old_path", "path"):
                    if item.get(key):
                        changed_names.append(str(item[key]))
                        break
        if changed_names and not any(
                _match_any(name, allow_folders) for name in changed_names):
            return False, "prFilters.allowOnlyFolders: no changed file under an allowed folder"

    if pr_meta.get("draft") and cfg.get("reviewDrafts") is False:
        return False, "reviewDrafts=false: draft PR"

    auto_review = cfg.get("autoReview") or []
    if auto_review:
        event = pr_meta.get("event", "")
        # Only determinable mappings filter; raw event names that are not
        # webhook actions (e.g. "open"/"push" passed directly) still match.
        mapped = webhook_action_to_review_event(event)
        if not mapped and _norm(event) in _AUTO_REVIEW_EVENTS:
            mapped = _norm(event)
        if mapped and mapped not in {_norm(e) for e in auto_review}:
            return False, f"autoReview: event {mapped!r} not enabled"

    return True, ""


def _as_list(value: Any) -> list:
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return []


def strictness_to_overrides(cfg: dict) -> dict:
    """Map ``strictness`` (or ``profile``) to ``pr_reviewer`` overrides.

    An explicit ``strictness`` key always wins. When it is absent, ``profile``
    supplies the mapping (CodeRabbit parity): ``quiet`` behaves like
    strictness 3 with tighter caps, ``chill`` keeps the defaults, and
    ``assertive`` raises the findings cap and lowers the confidence bar.
    Returns ``{}`` for strictness 2 / chill / absent profile (defaults). The
    caller applies the keys (they are ``pr_reviewer`` section field names).
    """
    cfg = cfg or {}
    if "strictness" in cfg:
        level = cfg.get("strictness")
        if level == 1:
            return {"num_max_findings": 5, "finding_confidence_threshold": 0.45}
        if level == 3:
            return {"num_max_findings": 2, "finding_confidence_threshold": 0.75}
        # 2 is the documented "defaults" level; anything else is likely a
        # typo and would otherwise silently no-op (_sanitize already warns
        # and drops these on the loaded-config path — this covers direct
        # callers that bypass sanitization).
        if not (isinstance(level, int) and not isinstance(level, bool) and level == 2):
            get_logger().warning(
                f"repo_review_config: strictness must be 1, 2 or 3, "
                f"got {level!r}; defaults apply")
        return {}
    profile = str(cfg.get("profile") or "").strip().lower()
    if profile == "quiet":
        return {"num_max_findings": 1, "finding_confidence_threshold": 0.8}
    if profile == "assertive":
        return {"num_max_findings": 5, "finding_confidence_threshold": 0.45}
    return {}


def status_check_override(cfg: dict) -> dict:
    """Map ``statusCheck`` to the ``pr_reviewer`` status-check gate.

    The repo file is authoritative per repo: ``true`` opts the repo into the
    commit-status publish even when the global
    ``pr_reviewer.review_status_check_enabled`` is off, and an explicit
    ``false`` opts it out even when the global is on. Absent key → ``{}``
    (global setting decides). Like ``strictness_to_overrides`` the caller
    applies the keys as ``pr_reviewer`` setting overrides.
    """
    value = (cfg or {}).get("statusCheck")
    if value is True:
        return {"review_status_check_enabled": True}
    if value is False:
        return {"review_status_check_enabled": False}
    return {}


# Review effort presets for ``/review deep`` and ``/review fast``. These are
# translated into ``--pr_reviewer.<key>=<value>`` command arguments so they
# flow through the normal settings-override path (CliArgs validation +
# request-scoped settings) and never leak into other requests.
#
#   deep: surface more findings — raise the cap and lower the confidence bar.
#   fast: quick pass — fewer findings, higher confidence bar.
REVIEW_PRESETS: dict[str, dict] = {
    "deep": {"num_max_findings": 6, "finding_confidence_threshold": 0.5},
    "fast": {"num_max_findings": 2, "finding_confidence_threshold": 0.75},
}


def preset_to_args(preset: str) -> list[str]:
    """Render a preset name as ``--pr_reviewer.<key>=<value>`` arg strings."""
    overrides = REVIEW_PRESETS.get((preset or "").strip().lower())
    if not overrides:
        return []
    return [f"--pr_reviewer.{key}={value}" for key, value in overrides.items()]


# autoEffort (Qodo smart_router lite): PR-size thresholds for picking a
# REVIEW_PRESETS entry on a plain ``/review``. Small = quick pass, large =
# deeper pass; anything in between (or unmeasurable) keeps the defaults.
_AUTO_EFFORT_SMALL_MAX_LINES = 200
_AUTO_EFFORT_SMALL_MAX_FILES = 5
_AUTO_EFFORT_LARGE_MIN_LINES = 800
_AUTO_EFFORT_LARGE_MIN_FILES = 15


def _effort_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def auto_effort_preset(changed_lines: Any, num_files: Any) -> str:
    """Pick a ``REVIEW_PRESETS`` name from PR size for the ``autoEffort`` router.

    ``changed_lines`` is additions+deletions, ``num_files`` the changed-file
    count; either may be None when the provider cannot supply it. Small wins
    over large only when both small conditions hold; large triggers on either
    large condition. Returns ``"fast"``, ``"deep"`` or ``"standard"``
    (standard = no override, current defaults apply).
    """
    lines = _effort_int(changed_lines)
    files = _effort_int(num_files)
    small = (lines is not None and lines < _AUTO_EFFORT_SMALL_MAX_LINES
             and files is not None and files < _AUTO_EFFORT_SMALL_MAX_FILES)
    large = (lines is not None and lines > _AUTO_EFFORT_LARGE_MIN_LINES
             or files is not None and files > _AUTO_EFFORT_LARGE_MIN_FILES)
    if small:
        return "fast"
    if large:
        return "deep"
    return "standard"
