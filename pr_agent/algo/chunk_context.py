"""Context helpers for chunked reviews.

Two ports from owlet-lens ``pipelines/scripts/lib/chunk-diffs.js``:

- ``summarize_findings_for_prompt`` compresses findings already reported by
  earlier chunks into a sanitized, token-capped ``<already_found_findings>``
  block, so later chunk prompts can avoid re-reporting them.
- ``build_semantic_file_groups`` / ``semantic_file_order`` group changed files
  by import edges and test<->implementation pairing so related files stay in
  the same review chunk.

Both are pure stdlib and side-effect free.
"""

from __future__ import annotations

import hashlib
import posixpath
import random
import re
from typing import Any, Iterable, Mapping

ALREADY_FOUND_OPEN = "<already_found_findings>"
ALREADY_FOUND_CLOSE = "</already_found_findings>"

# Finding text is untrusted LLM output: any occurrence of the delimiter inside a
# field is stripped so a crafted finding cannot close the block early and inject
# directives into later chunk prompts.
_SUMMARY_TAG_RE = re.compile(r"</?\s*already_found_findings\s*>", re.IGNORECASE)

# Per-finding caps inside the summary; one pathological finding must not consume
# the whole budget.
_MESSAGE_CHARS = 160
_FIELD_CHARS = 200
_CHARS_PER_TOKEN = 4
DEFAULT_SUMMARY_TOKEN_BUDGET = 2000

_SEVERITY_RANK = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1}

_FILE_KEYS = ("relevant_file", "file", "filename", "file_path", "path")
_LINE_KEYS = ("start_line", "line", "line_number")
_SEVERITY_KEYS = ("severity", "priority", "level")
_CATEGORY_KEYS = ("category", "type", "issue_header", "header", "kind")
_MESSAGE_KEYS = (
    "issue_content", "message", "content", "description", "title", "summary",
)


def strip_summary_tags(text: Any) -> str:
    """Remove ``<already_found_findings>`` delimiters from untrusted text."""
    return _SUMMARY_TAG_RE.sub("", str(text if text is not None else ""))


def _cap_text(text: str, max_chars: int) -> str:
    return text[: max_chars - 1] + "…" if len(text) > max_chars else text


def _sanitize_field(value: Any) -> str:
    """Collapse a field to one safe, delimiter-free line."""
    return re.sub(r"\s+", " ", strip_summary_tags(value)).strip()


def _first_field(mapping: Mapping, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = mapping.get(key)
        if value is not None and str(value).strip():
            return str(value)
    return ""


def _normalize_finding(finding: Any) -> dict[str, Any] | None:
    if not isinstance(finding, Mapping):
        return None
    file_name = _cap_text(
        _sanitize_field(_first_field(finding, _FILE_KEYS)) or "(unknown)",
        _FIELD_CHARS,
    )
    raw_line = _first_field(finding, _LINE_KEYS)
    try:
        line = int(float(raw_line)) if raw_line else 0
    except (TypeError, ValueError):
        line = 0
    severity = _cap_text(
        _sanitize_field(_first_field(finding, _SEVERITY_KEYS)).upper() or "UNKNOWN",
        _FIELD_CHARS,
    )
    category = _cap_text(
        _sanitize_field(_first_field(finding, _CATEGORY_KEYS)) or "unknown",
        _FIELD_CHARS,
    )
    message = _cap_text(_sanitize_field(_first_field(finding, _MESSAGE_KEYS)), _MESSAGE_CHARS)
    return {
        "file": file_name,
        "line": line,
        "severity": severity,
        "category": category,
        "message": message,
    }


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(severity.upper(), 0)


def summarize_findings_for_prompt(
    findings: Iterable[Any] | None,
    token_budget: int | None = DEFAULT_SUMMARY_TOKEN_BUDGET,
) -> str:
    """Compress prior findings into an ``<already_found_findings>`` prompt block.

    One line per distinct ``file:line:category`` (severity is deliberately
    excluded from the dedup key so re-graded findings still dedupe). Findings
    are severity-sorted so a tight budget drops LOW noise, never a CRITICAL.
    Returns '' when there is nothing to summarize.

    ``token_budget`` is in tokens; characters are estimated at 4 per token.
    """
    items = [f for f in (findings or []) if f]
    if not items:
        return ""
    max_chars = (
        int(token_budget) * _CHARS_PER_TOKEN
        if token_budget
        else DEFAULT_SUMMARY_TOKEN_BUDGET * _CHARS_PER_TOKEN
    )

    normalized = [n for n in (_normalize_finding(f) for f in items) if n]
    normalized.sort(key=lambda n: _severity_rank(n["severity"]), reverse=True)

    seen: set[tuple[str, int, str]] = set()
    lines: list[str] = []
    for n in normalized:
        key = (n["file"], n["line"], n["category"])
        if key in seen:
            continue
        seen.add(key)
        lines.append(
            f"- [{n['severity']}/{n['category']}] {n['file']}:{n['line']} — {n['message']}"
        )
    if not lines:
        return ""

    total = sum(len(line) + (1 if i > 0 else 0) for i, line in enumerate(lines))
    omitted = 0
    while lines and total > max_chars:
        dropped = lines.pop()
        total -= len(dropped) + (1 if lines else 0)
        omitted += 1
    if not lines:
        return ""

    if omitted:
        note = f"- (+{omitted} more findings not shown)"
        while lines and total + len(note) + 1 > max_chars:
            dropped = lines.pop()
            total -= len(dropped) + (1 if lines else 0)
            omitted += 1
            note = f"- (+{omitted} more findings not shown)"
        if not lines:
            return ""
        lines.append(note)

    return f"{ALREADY_FOUND_OPEN}\n" + "\n".join(lines) + f"\n{ALREADY_FOUND_CLOSE}"


# ---------------------------------------------------------------------------
# Semantic file grouping
# ---------------------------------------------------------------------------

_KNOWN_EXTS = (
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".java", ".kt",
    ".rb", ".rs", ".cs", ".php", ".swift", ".scala", ".ex", ".exs", ".erl",
    ".hs", ".lua", ".pl", ".pm", ".sh", ".sql", ".html", ".css", ".vue",
    ".svelte", ".vue", ".mts", ".cts",
)

_PY_FROM_RE = re.compile(r"^\s*from\s+([A-Za-z_][\w.]*)\s+import\s+([^)\n]+)")
_PY_REL_FROM_RE = re.compile(r"^\s*from\s+(\.+)([\w.]*)\s+import\s+([^)\n]+)")
_PY_IMPORT_RE = re.compile(r"^\s*import\s+([A-Za-z_][\w.]*(?:\s*,\s*[A-Za-z_][\w.]*)*)")
_JS_FROM_RE = re.compile(r"(?:import|export)\s[^'\"]*?\bfrom\s*['\"]([^'\"]+)['\"]")
_JS_SIDE_EFFECT_RE = re.compile(r"^\s*import\s*['\"]([^'\"]+)['\"]")
_JS_DYNAMIC_RE = re.compile(r"(?:require|import)\s*\(\s*['\"]([^'\"]+)['\"]\s*\)")
# Go import specs are a bare quoted path, optionally prefixed by an alias.
_GO_IMPORT_RE = re.compile(r"^\s*(?:[A-Za-z_][\w.]*\s+)?[\"']([A-Za-z0-9_./-]+)[\"']\s*(?://.*)?$")

_TEST_DIR_NAMES = {"tests", "test", "testing", "__tests__", "spec", "specs"}


def _file_name(item: Any) -> str:
    if isinstance(item, Mapping):
        for key in ("filename", "path", "file_path", "name"):
            value = item.get(key)
            if value:
                return str(value).replace("\\", "/")
        return ""
    for attr in ("filename", "path", "file_path", "name"):
        value = getattr(item, attr, None)
        if value:
            return str(value).replace("\\", "/")
    return ""


def _file_patch(item: Any) -> str:
    if isinstance(item, Mapping):
        value = item.get("patch")
    else:
        value = getattr(item, "patch", None)
    return value if isinstance(value, str) else ""


def _lang_for(path: str) -> str:
    lower = path.lower()
    if lower.endswith(".py"):
        return "python"
    if lower.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte")):
        return "js"
    if lower.endswith(".go"):
        return "go"
    return ""


def _iter_code_lines(patch: str):
    """Yield added/context patch lines with the diff marker stripped."""
    for line in patch.split("\n"):
        if not line or line[0] not in "+ ":
            continue
        yield line[1:]


def _python_from_names(names_src: str) -> list[str]:
    names = []
    for part in names_src.split(","):
        name = part.strip().split(" as ")[0].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", name):
            names.append(name)
    return names


def _extract_imports(filename: str, patch: str) -> list[str]:
    """Extract import specifiers from a unified-diff patch (added/context lines)."""
    lang = _lang_for(filename)
    if not lang or not patch:
        return []
    specs: list[str] = []
    importer_dir = posixpath.dirname(filename)
    for code in _iter_code_lines(patch):
        if lang == "python":
            m = _PY_REL_FROM_RE.match(code)
            if m:
                dots, rest, names_src = m.groups()
                depth = len(dots) - 1  # one dot = current package
                base = importer_dir
                for _ in range(depth):
                    base = posixpath.dirname(base) if base else ""
                rel = posixpath.join(base, *rest.split(".")) if rest else base
                specs.append(rel)
                specs.extend(f"{rel}/{n}" for n in _python_from_names(names_src) if rel)
                continue
            m = _PY_FROM_RE.match(code)
            if m:
                module, names_src = m.groups()
                rel = module.replace(".", "/")
                specs.append(rel)
                specs.extend(f"{rel}/{n}" for n in _python_from_names(names_src))
                continue
            m = _PY_IMPORT_RE.match(code)
            if m:
                for mod in m.group(1).split(","):
                    specs.append(mod.strip().replace(".", "/"))
                continue
        elif lang == "js":
            for rx in (_JS_FROM_RE, _JS_SIDE_EFFECT_RE, _JS_DYNAMIC_RE):
                m = rx.search(code)
                if m:
                    spec = m.group(1)
                    if spec.startswith("."):
                        specs.append(posixpath.normpath(posixpath.join(importer_dir, spec)))
                    elif spec.startswith("@/") or spec.startswith("~/"):
                        specs.append(spec[2:])
                    elif not spec.startswith(("http://", "https://")):
                        specs.append(spec)
                    break
        elif lang == "go":
            m = _GO_IMPORT_RE.match(code)
            if m:
                specs.append(m.group(1))
    return specs


def _strip_ext(path: str) -> str:
    base = path.rsplit("/", 1)[-1]
    for ext in sorted(_KNOWN_EXTS, key=len, reverse=True):
        if base.lower().endswith(ext):
            return path[: -len(ext)]
    return path


def _candidate_files(spec: str, file_noexts: dict[str, str]) -> set[str]:
    """Resolve an import specifier to changed filenames via suffix matching."""
    matches: set[str] = set()
    spec = spec.strip().strip("/")
    if not spec or spec.startswith(("http://", "https://")):
        return matches
    # Candidate repo-relative bases: the spec itself plus common container files.
    bases = [spec]
    for suffix in ("/__init__", "/index"):
        bases.append(spec + suffix)
    multi_segment = "/" in spec
    spec_base = spec.rsplit("/", 1)[-1]
    for name, noext in file_noexts.items():
        for base in bases:
            if noext == base or noext.endswith("/" + base):
                matches.add(name)
                break
        else:
            base_name = noext.rsplit("/", 1)[-1]
            # Basename fallback covers path aliases (@/x -> src/x) and bare
            # package imports; multi-segment specs must share the basename.
            if base_name == spec_base and (multi_segment or "/" in noext):
                matches.add(name)
    return matches


def _is_test_path(path: str) -> bool:
    parts = [p for p in path.split("/") if p]
    if any(p in _TEST_DIR_NAMES for p in parts[:-1]):
        return True
    base = parts[-1] if parts else ""
    return bool(
        base.startswith("test_")
        or re.search(r"_test\.[A-Za-z0-9]+$", base)
        or re.search(r"\.(?:test|spec)\.[A-Za-z0-9]+$", base)
    )


def _impl_identity(path: str) -> tuple[str, str] | None:
    """Return (dir_key, impl_basename) for a test file, else None.

    dir_key '' means 'match by basename anywhere' (tests/ convention).
    """
    if not _is_test_path(path):
        return None
    base = path.rsplit("/", 1)[-1]
    impl_base = base
    if re.search(r"\.(?:test|spec)\.[A-Za-z0-9]+$", base):
        impl_base = re.sub(r"\.(?:test|spec)\.", ".", base)
    elif base.startswith("test_"):
        impl_base = base[len("test_"):]
    else:
        impl_base = re.sub(r"_test(\.[A-Za-z0-9]+)$", r"\1", base)
    if impl_base == base:
        return None
    parts = [p for p in path.split("/") if p]
    dir_parts = parts[:-1]
    # tests/foo_test.py pairs with foo.py anywhere; src/__tests__/x.test.ts
    # pairs within src/.
    if any(p in _TEST_DIR_NAMES for p in dir_parts):
        idx = max(i for i, p in enumerate(dir_parts) if p in _TEST_DIR_NAMES)
        trimmed = dir_parts[:idx]
        dir_key = "/".join(trimmed)
        # A top-level tests/ dir gives no directory constraint.
        if not trimmed:
            dir_key = ""
    else:
        dir_key = "/".join(dir_parts)
    return dir_key, impl_base


def _impl_matches(identity: tuple[str, str], impl_path: str) -> bool:
    dir_key, impl_base = identity
    ibase = impl_path.rsplit("/", 1)[-1]
    if ibase != impl_base:
        return False
    if not dir_key:
        return True
    impl_dir = impl_path.rsplit("/", 1)[0] if "/" in impl_path else ""
    return impl_dir == dir_key or dir_key.startswith(impl_dir + "/") or impl_dir.startswith(dir_key + "/")


def _file_components(items: list[Any]) -> list[list[int]]:
    """Union-find connected components over import edges + test/impl pairing."""
    names = [_file_name(item) for item in items]
    index_of = {name: i for i, name in enumerate(names) if name}
    parent = list(range(len(items)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    file_noexts = {name: _strip_ext(name) for name in index_of}
    adjacency: dict[str, set[str]] = {name: set() for name in index_of}
    for name in index_of:
        for spec in _extract_imports(name, _file_patch(items[index_of[name]])):
            for target in _candidate_files(spec, file_noexts):
                if target != name:
                    adjacency[name].add(target)

    test_identities: dict[str, tuple[str, str]] = {}
    for name in index_of:
        identity = _impl_identity(name)
        if identity:
            test_identities[name] = identity

    for name in index_of:
        for other in adjacency[name]:
            if other in index_of:
                union(index_of[name], index_of[other])
        identity = test_identities.get(name)
        if identity:
            for candidate, idx in index_of.items():
                if candidate == name or candidate in test_identities:
                    continue
                if _impl_matches(identity, candidate):
                    union(index_of[name], idx)

    components: dict[int, list[int]] = {}
    for i in range(len(items)):
        components.setdefault(find(i), []).append(i)
    return list(components.values())


def _group_patch_size(group: list[Any]) -> int:
    return sum(len(_file_patch(item)) for item in group)


def build_semantic_file_groups(files: Iterable[Any]) -> list[list[Any]]:
    """Group files by import edges and test<->implementation pairing.

    Returns groups of the original file objects, sorted largest-first by patch
    size for better bin-packing; ungrouped files become singleton groups.
    """
    items = list(files)
    groups = [[items[i] for i in component] for component in _file_components(items)]
    groups.sort(key=_group_patch_size, reverse=True)
    return groups


def semantic_file_order(files: Iterable[Any]) -> list[Any]:
    """Reorder files so semantic-group members are contiguous.

    Preserves the incoming priority order as much as possible: groups are laid
    out by their earliest member's position and members keep their relative
    order, so risk/token ordering still dominates across groups.
    """
    items = list(files)
    components = _file_components(items)
    components.sort(key=lambda comp: min(comp))
    ordered: list[Any] = []
    for component in components:
        ordered.extend(items[i] for i in sorted(component))
    return ordered


# ---------------------------------------------------------------------------
# Deterministic diff-order permutation (SHINO_REVIEW_PASSES ensemble)
# ---------------------------------------------------------------------------

_FILE_SECTION_RE = re.compile(r"(?=^## File: ')", re.MULTILINE)
_HUNK_HEADER_RE = re.compile(r"(?m)^@@ ")


def permute_diff_order(diff: str, pass_index: int = 0) -> str:
    """Return ``diff`` with ``## File:`` sections and ``@@`` hunks reordered.

    Opt-in ensemble support: presenting the same change in a different order
    gives the model a different attention context, so N seeded passes can be
    merged for recall. The permutation is a pure function of the diff text and
    ``pass_index``, so a given pass always produces the same ordering. Only the
    presentation order changes - every section and hunk keeps its content and
    absolute line numbers, so the result stays a valid review prompt.
    """
    if not diff:
        return diff
    seed = int.from_bytes(
        hashlib.sha256(f"{pass_index}:{diff}".encode("utf-8")).digest()[:8], "big"
    )
    rng = random.Random(seed)

    sections = _FILE_SECTION_RE.split(diff)
    preamble = [s for s in sections if not s.startswith("## File: '")]
    file_sections = [s for s in sections if s.startswith("## File: '")]

    permuted_sections = []
    for section in file_sections:
        hunk_starts = [m.start() for m in _HUNK_HEADER_RE.finditer(section)]
        if len(hunk_starts) < 2:
            permuted_sections.append(section)
            continue
        head = section[: hunk_starts[0]]
        hunks = [
            section[start : hunk_starts[i + 1] if i + 1 < len(hunk_starts) else len(section)]
            for i, start in enumerate(hunk_starts)
        ]
        order = list(range(len(hunks)))
        rng.shuffle(order)
        permuted_sections.append(head + "".join(hunks[i] for i in order))

    file_order = list(range(len(permuted_sections)))
    rng.shuffle(file_order)
    return "".join(preamble) + "".join(permuted_sections[i] for i in file_order)
