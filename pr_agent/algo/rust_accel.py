"""ctypes wrapper around libshino_native.so with a pure-Python fallback.

Never crashes: if the shared library is missing or a symbol cannot be
resolved, every native function degrades to a pure-Python implementation
with the same interface. All char* buffers returned by Rust are freed via
shino_free_str inside try/finally.
"""
from __future__ import annotations

import bisect
import ctypes
import os
import re
import time
from typing import List, Sequence

from pr_agent.algo import circuit_state, feedback_store
from pr_agent.algo.repo_memory import repo_memory_path, repo_memory_root, safe_repo_stem

_HERE = os.path.dirname(os.path.abspath(__file__))
_LIB_PATH = os.path.join(_HERE, "libshino_native.so")

_lib = None
_native_loaded = False
_DISABLED = False


def _load_lib():
    global _lib, _native_loaded
    if _DISABLED:
        return None
    if _lib is not None:
        return _lib
    if not os.path.exists(_LIB_PATH):
        _native_loaded = False
        return None
    try:
        lib = ctypes.CDLL(_LIB_PATH)
        lib.shino_score_file.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.shino_score_file.restype = ctypes.c_int
        lib.shino_estimate_tokens.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.shino_estimate_tokens.restype = ctypes.c_size_t
        lib.shino_repair_yaml.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.shino_repair_yaml.restype = ctypes.c_void_p
        lib.shino_extract_defs.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.shino_extract_defs.restype = ctypes.c_void_p
        lib.shino_free_str.argtypes = [ctypes.c_void_p]
        lib.shino_free_str.restype = None
        lib.shino_filter_findings.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.shino_filter_findings.restype = ctypes.c_void_p
        _lib = lib
        _native_loaded = True
    except OSError:
        _lib = None
        _native_loaded = False
    return _lib


def is_native_loaded() -> bool:
    """True if libshino_native.so is loaded; False means pure-Python fallback."""
    if _DISABLED:
        return False
    _load_lib()
    return _native_loaded


# ---------------------------------------------------------------------------
# Pure-Python fallbacks (same semantics as the Rust implementation)
# ---------------------------------------------------------------------------

_SENSITIVE = [
    "auth", "security", "crypto", "token", "jwt", "oauth", "session",
    "permission", "rbac", "secret", "password", "sql", "migration",
    "unsafe", "mutex", "atomic", "lock", "eval(", "exec(",
]
_TIER = [
    "controller", "route", "api", "handler", "middleware", "service",
    "db", "repository", "webhook", "kernel",
]
_SRC_EXT = (".py", ".ts", ".tsx", ".rs", ".cpp", ".hpp", ".go", ".java", ".cs", ".js")
_DOC_EXT = (".md", ".txt", ".lock", ".svg")


def _py_score(filename: str, patch: str) -> int:
    combined = (filename + " " + patch).lower()
    score = 0
    if any(kw in combined for kw in _SENSITIVE):
        score += 100
    if any(t in combined for t in _TIER):
        score += 60
    if filename.lower().endswith(_SRC_EXT):
        score += 30
    low = filename.lower()
    if low.startswith("test_") or "_test" in low or ".spec." in low or "/tests/" in low:
        score += 10
    if filename.lower().endswith(_DOC_EXT) or "package-lock" in low:
        score -= 50
    return score


def _py_estimate_tokens(text: str) -> int:
    count = 0
    in_word = False
    for b in text.encode("utf-8", errors="ignore"):
        is_word = 65 <= b <= 90 or 97 <= b <= 122 or 48 <= b <= 57 or b == 95
        if is_word:
            if not in_word:
                count += 1
                in_word = True
        elif b in (32, 9, 10, 13):
            in_word = False
        else:
            count += 1
            in_word = False
    return count


def _py_repair_yaml(text: str) -> str:
    out: List[str] = []
    in_fence = False
    started = False
    last_key: str | None = None
    for raw in text.splitlines():
        trimmed = raw.strip()
        if trimmed.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if trimmed in ("---", "..."):
            continue
        if not started:
            if not trimmed:
                continue
            if ":" in trimmed or trimmed.startswith("-"):
                started = True
            else:
                continue
        if not trimmed:
            out.append("")
            last_key = None
            continue
        if not trimmed.startswith(" ") and not trimmed.startswith("-") and ":" not in trimmed:
            break
        line = _py_fix_line(trimmed)
        if ":" in line:
            key, _, val = line.partition(":")
            if val.strip() == "":
                last_key = key.strip()
            else:
                last_key = None
        elif last_key is not None and line.startswith("-"):
            pass
        else:
            last_key = None
        out.append(line)
    return "\n".join(out)


def _py_fix_line(line: str) -> str:
    t = line.strip()
    if t.startswith("-") and len(t) > 1 and t[1] != " ":
        t = "- " + t[1:].lstrip()
    if ":" in t:
        key, _, val = t.partition(":")
        val = val.strip()
        if val and not val.startswith('"') and not val.startswith("'") and (": " in val or "#" in val):
            t = f'{key.strip()}: "{val}"'
    return t


def _py_extract_defs(patch: str) -> str:
    names: List[str] = []
    patterns = [
        ("export function ", "("), ("export const ", "="), ("fn ", "("),
        ("func ", "("), ("def ", " "), ("class ", " "), ("struct ", " "),
        ("enum ", " "), ("interface ", " "), ("type ", " "),
    ]
    for raw in patch.splitlines():
        t = raw.lstrip()
        name = None
        for prefix, delim in patterns:
            if t.startswith(prefix):
                rest = t[len(prefix):]
                end = len(rest)
                for i, ch in enumerate(rest):
                    if ch == delim or ch in "{<: " or ch.isspace():
                        end = i
                        break
                candidate = rest[:end].strip()
                if candidate and candidate != "(":
                    name = candidate
                break
        if name:
            names.append(name)
    if not names:
        return ""
    return "\n".join(names) + "\n"


def _sev_rank(s: str) -> int:
    return {"P0": 0, "P1": 1, "P2": 2, "P3": 3}.get(s, 4)


def _py_filter_findings(
    findings: List[dict],
    diff_files: Sequence,
    suppressed: Sequence[Sequence[str]] | None = None,
    profile: str = "balanced",
) -> List[int]:
    """Pure-Python mirror of the Rust shino_filter_findings semantics.

    Keeps finding dicts that carry ``idx`` plus file/start/end/severity/header/
    content. Returns the kept idx values as a list of ints.
    """
    VAGUE = [
        "consider checking", "might want to", "could potentially",
        "maybe", "nit:", "cân nhệc kiểm tra",
    ]
    supp = set()
    if suppressed:
        for pair in suppressed:
            if len(pair) >= 2:
                supp.add((pair[0], pair[1]))

    kept_idx: List[int] = []
    for f in findings:
        fid = int(f.get("idx", 0))
        fname = str(f.get("file", ""))
        start = int(f.get("start", 0))
        end = int(f.get("end", 0))
        sev = str(f.get("severity", ""))
        header = str(f.get("header", ""))
        content = str(f.get("content", ""))

        # 1. Hallucination / diff-line grounding filter.
        file_hunks = [
            (h[1], h[2]) for h in diff_files
            if isinstance(h, (list, tuple)) and len(h) >= 3 and h[0] == fname
        ]
        in_hunks = bool(file_hunks)
        near_hunk = any(
            not (end < s - 20 or start > e + 20) for s, e in file_hunks
        )
        is_security = sev == "P0" or "security" in (header + " " + content).lower()
        if not in_hunks or (not near_hunk and not is_security):
            continue

        # 2. Suppression filter.
        if (fname, header) in supp or (fname, content) in supp:
            continue
        if any((sf == "*" or sf == fname or fname.endswith(sf)) and (kw.lower() in header.lower() or kw.lower() in content.lower()) for sf, kw in supp):
            continue

        # 3. Noise / profile filter.
        if profile != "assertive":
            text = (header + " " + content).lower()
            vague = any(p in text for p in VAGUE)
            short = len(header) + len(content) < 40
            if profile == "chill" and vague and short and sev in ("P2", "P3"):
                continue
            if profile == "balanced" and vague and short and sev == "P3":
                continue

        kept_idx.append(fid)

    # 4. Overlap deduplication filter.
    keep_set = set(kept_idx)
    kept_findings = [f for f in findings if int(f.get("idx", 0)) in keep_set]
    _dedup_overlap(kept_findings, keep_set)

    return sorted(i for i in kept_idx if i in keep_set)


def _dedup_overlap_naive(kept_findings: List[dict], keep_set: set) -> None:
    """Original O(n^2) pairwise dedup; fallback for unhashable finding fields."""
    for a in range(len(kept_findings)):
        fa = kept_findings[a]
        ia = int(fa.get("idx", 0))
        if ia not in keep_set:
            continue
        for b in range(a + 1, len(kept_findings)):
            fb = kept_findings[b]
            ib = int(fb.get("idx", 0))
            if ib not in keep_set:
                continue
            if fa.get("file") != fb.get("file"):
                continue
            overlap = int(fa.get("start", 0)) <= int(fb.get("end", 0)) + 2 and \
                int(fb.get("start", 0)) <= int(fa.get("end", 0)) + 2
            same_header = str(fa.get("header", "")) == str(fb.get("header", ""))
            if overlap or same_header:
                ra = _sev_rank(str(fa.get("severity", "")))
                rb = _sev_rank(str(fb.get("severity", "")))
                if ra < rb:
                    keep_set.discard(ib)
                elif rb < ra:
                    keep_set.discard(ia)
                else:
                    keep_set.discard(ib)


def _dedup_overlap(kept_findings: List[dict], keep_set: set) -> None:
    """Overlap/header dedup mutating ``keep_set`` in place.

    Produces the same result as ``_dedup_overlap_naive`` but only evaluates
    pairs that can actually trigger a discard: same file AND (line ranges
    inside the +/-2 overlap window OR identical header). Evaluation order —
    rows by position, candidates by ascending position — and the keep_set
    timing checks are identical to the naive loop, so discards (including a
    discarded finding still eliminating later partners within its own row)
    happen in the same order.
    """
    n = len(kept_findings)
    if n < 2:
        return

    try:
        idxs = [int(f.get("idx", 0)) for f in kept_findings]
        files = [f.get("file") for f in kept_findings]
        headers = [str(f.get("header", "")) for f in kept_findings]
        ranks = [_sev_rank(str(f.get("severity", ""))) for f in kept_findings]
        starts: List[int | None] = []
        ends: List[int | None] = []
        for f in kept_findings:
            for key, out in (("start", starts), ("end", ends)):
                try:
                    out.append(int(f.get(key, 0)))
                except Exception:
                    out.append(None)

        # Group positions by file; unhashable file values fall back to naive.
        by_file: dict = {}
        for p, fp in enumerate(files):
            by_file.setdefault(fp, []).append(p)

        # Per file: header -> positions, line-window index, unparseable wildcards.
        file_info = {}
        for fp, members in by_file.items():
            header_pos: dict = {}
            for p in members:
                header_pos.setdefault(headers[p], []).append(p)
            windowed = sorted(
                (starts[p], p) for p in members
                if starts[p] is not None and ends[p] is not None
            )
            win_starts = [s for s, _ in windowed]
            win_positions = [p for _, p in windowed]
            wild = [p for p in members
                    if starts[p] is None or ends[p] is None]
            file_info[fp] = (header_pos, win_starts, win_positions, wild, members)
    except Exception:
        _dedup_overlap_naive(kept_findings, keep_set)
        return

    for a in range(n):
        ia = idxs[a]
        if ia not in keep_set:
            continue
        fa = kept_findings[a]
        header_pos, win_starts, win_positions, wild, members = file_info[files[a]]
        if starts[a] is None or ends[a] is None:
            # Unparseable bounds: any same-file partner may raise at eval time,
            # so every later same-file position stays a candidate.
            candidates = sorted(p for p in members if p > a)
        else:
            # Overlap requires fb.start <= fa.end + 2, so only window members
            # up to that bound can pair; same-header partners are added on top.
            k = bisect.bisect_right(win_starts, ends[a] + 2)
            cand_set = {p for p in win_positions[:k] if p > a}
            cand_set.update(p for p in wild if p > a)
            cand_set.update(p for p in header_pos.get(headers[a], ()) if p > a)
            candidates = sorted(cand_set)

        for b in candidates:
            fb = kept_findings[b]
            ib = idxs[b]
            if ib not in keep_set:
                continue
            if files[a] != files[b]:
                continue
            overlap = int(fa.get("start", 0)) <= int(fb.get("end", 0)) + 2 and \
                int(fb.get("start", 0)) <= int(fa.get("end", 0)) + 2
            same_header = headers[a] == headers[b]
            if overlap or same_header:
                ra = ranks[a]
                rb = ranks[b]
                if ra < rb:
                    keep_set.discard(ib)
                elif rb < ra:
                    keep_set.discard(ia)
                else:
                    keep_set.discard(ib)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _b(text: str) -> bytes:
    return text.encode("utf-8", errors="ignore")


def score_files_priority(files: Sequence[Sequence[str]]) -> List[int]:
    """Score a list of (filename, patch) pairs. Returns risk scores."""
    lib = _load_lib()
    if lib is None:
        return [_py_score(f, p) for f, p in files]
    scores: List[int] = []
    for filename, patch in files:
        fb = _b(filename)
        pb = _b(patch)
        score = lib.shino_score_file(fb, len(fb), pb, len(pb))
        scores.append(int(score))
    return scores


def estimate_tokens_fast(text: str) -> int:
    lib = _load_lib()
    if lib is None:
        return _py_estimate_tokens(text)
    tb = _b(text)
    return int(lib.shino_estimate_tokens(tb, len(tb)))


def repair_yaml_native(text: str) -> str:
    lib = _load_lib()
    if lib is None:
        return _py_repair_yaml(text)
    tb = _b(text)
    ptr = lib.shino_repair_yaml(tb, len(tb))
    try:
        if not ptr:
            return ""
        return ctypes.string_at(ptr).decode("utf-8", errors="replace")
    finally:
        lib.shino_free_str(ptr)


def extract_defs_fast(patch: str) -> str:
    lib = _load_lib()
    if lib is None:
        return _py_extract_defs(patch)
    tb = _b(patch)
    ptr = lib.shino_extract_defs(tb, len(tb))
    try:
        if not ptr:
            return ""
        return ctypes.string_at(ptr).decode("utf-8", errors="replace")
    finally:
        lib.shino_free_str(ptr)


# Bounds for _get_active_suppressions: feedback.jsonl grows unboundedly across
# runs, and every ("*", keyword) pair is substring-matched against every
# finding header/content, so an unbounded or overly generic keyword could
# silence legitimate findings or bloat the native filter payload.
_MAX_SUPPRESSION_FEEDBACK_LINES = 200  # per repo_memory/<repo>/feedback.jsonl
_MAX_ACTIVE_SUPPRESSIONS = 1000        # global cap across all repos
_MIN_SUPPRESSION_KEYWORD_LEN = 4
_GENERIC_SUPPRESSION_KEYWORDS = frozenset({
    "the", "and", "for", "with", "this", "that", "from", "into", "error",
    "errors", "warning", "warnings", "issue", "issues", "bug", "bugs", "fix",
    "code", "test", "tests", "null", "none", "true", "false", "todo", "xxx",
    "should", "must", "need", "needs", "missing", "invalid", "unknown",
})
_WORD_CHAR_RE = re.compile(r"\w", re.UNICODE)


def _is_specific_suppression_keyword(keyword: str) -> bool:
    """Reject suppression keywords too generic to be safe as a substring filter.

    A keyword suppresses any finding whose header/content contains it, so a
    single common word ("error", "bug") paired with file "*" would hide real
    findings repo-wide. Require a minimum length, at least one word character,
    and reject a small set of generic English terms.
    """
    text = (keyword or "").strip()
    if len(text) < _MIN_SUPPRESSION_KEYWORD_LEN:
        return False
    if not _WORD_CHAR_RE.search(text):
        return False
    if text.lower() in _GENERIC_SUPPRESSION_KEYWORDS:
        return False
    return True


def _get_active_suppressions(repo: str = "") -> List[tuple]:
    """Load active false-positive suppressions and repository invariants from repo_memory.

    ``repo`` is the ``owner/repo`` slug of the repository under review (as
    stored by ``pr_feedback`` in ``<owner>_<repo>/feedback.jsonl``). When
    known, only that repo's store is read — feedback learned on one
    repository must not suppress findings on another. When empty, all stores
    are scanned (legacy fallback, e.g. plain-diff runs with no repo identity).
    """
    try:
        memory_base = repo_memory_root()
        if not memory_base.is_dir():
            return []
        if repo:
            stem = safe_repo_stem(repo)
            scoped = repo_memory_path(stem, "feedback.jsonl") if stem else None
            feedback_files = [scoped] if scoped is not None else []
        else:
            feedback_files = sorted(memory_base.glob("*/feedback.jsonl"))
        seen = set()
        items: List[tuple] = []

        def _add(file_filter: str, keyword: str) -> None:
            keyword = (keyword or "").strip()
            if not keyword or not _is_specific_suppression_keyword(keyword):
                return
            pair = (file_filter, keyword)
            if pair in seen:
                return
            seen.add(pair)
            items.append(pair)

        for jf in feedback_files:
            try:
                # Keep only the tail of each file: the most recent feedback is
                # the most likely to still describe the current codebase.
                # iter_jsonl parses each line independently, so one corrupt
                # record cannot abort the remaining valid lines.
                for data in feedback_store.iter_jsonl(
                    jf, max_lines=_MAX_SUPPRESSION_FEEDBACK_LINES
                ):
                    val = data.get("validation", {})
                    verdict = val.get("verdict") or data.get("verdict")
                    if verdict in ("VALID", "PARTIALLY_VALID", "FALSE_POSITIVE"):
                        _add("*", data.get("finding", ""))
                        _add("*", data.get("invariant", ""))
            except Exception:
                pass
            if len(items) >= _MAX_ACTIVE_SUPPRESSIONS:
                break
        return items[:_MAX_ACTIVE_SUPPRESSIONS]
    except Exception:
        return []


def filter_findings_fast(
    findings: List[dict],
    diff_files: Sequence,
    suppressed: Sequence[Sequence[str]] | None = None,
    profile: str = "balanced",
    repo: str = "",
) -> List[int]:
    """Filter findings via native Rust libshino_native.so.

    ``findings`` is a list of dicts with keys: idx, file, start, end,
    severity, header, content. ``diff_files`` provides the real changed
    line ranges (as "file\\x1fstart\\x1fend" strings or (file,start,end)
    tuples) used for hallucination grounding. ``suppressed`` is a list of
    (file, keyword) pairs the developer already rejected. ``profile`` is one
    of chill / balanced / assertive. Returns the kept finding idx values.

    Falls back to a pure-Python implementation when the native library is
    unavailable. The returned char* buffer from Rust is freed via
    shino_free_str inside try/finally.
    """
    all_suppressed = list(suppressed or []) + _get_active_suppressions(repo=repo)

    lib = _load_lib()
    if lib is None:
        return _py_filter_findings(findings, diff_files, all_suppressed, profile)

    US = "\u001f"
    lines: List[str] = [f"P{US}{profile}"]

    # diff hunks: accept "file\\x1fstart\\x1fend" strings or (file,start,end) tuples
    for h in diff_files:
        if isinstance(h, (list, tuple)) and len(h) >= 3:
            lines.append(f"H{US}{h[0]}{US}{int(h[1])}{US}{int(h[2])}")
        elif isinstance(h, str):
            parts = h.split(US)
            if len(parts) >= 3:
                lines.append(f"H{US}{h}")

    for pair in all_suppressed:
        if len(pair) >= 2:
            lines.append(f"S{US}{pair[0]}{US}{pair[1]}")

    for f in findings:
        lines.append(
            f"F{US}{int(f.get('idx', 0))}{US}{f.get('file', '')}"
            f"{US}{int(f.get('start', 0))}{US}{int(f.get('end', 0))}"
            f"{US}{f.get('severity', '')}{US}{f.get('header', '')}{US}{f.get('content', '')}"
        )

    payload = "\n".join(lines).encode("utf-8", errors="ignore")
    ptr = lib.shino_filter_findings(payload, len(payload))
    try:
        if not ptr:
            return []
        out = ctypes.string_at(ptr).decode("utf-8", errors="replace").strip()
        if not out:
            return []
        return [int(x) for x in out.split(",") if x.strip()]
    finally:
        lib.shino_free_str(ptr)


def _patch_changed_lines(patch) -> int:
    """Added+removed patch lines; same definition as pr_processing._changed_line_count.

    Uses the git_patch_processing.count_patch_lines formula (LF-anchored counts
    plus a startswith check) without importing that module, keeping rust_accel
    dependency-light for its other callers.
    """
    if not isinstance(patch, str) or not patch:
        return 0
    return (patch.count("\n+") + int(patch.startswith("+"))
            + patch.count("\n-") + int(patch.startswith("-")))


def risk_priority_sort(diff_files: Sequence) -> List:
    """Sort files so high-risk ones come first, using Rust native shino_score_file.

    Ordering contract matches ``pr_processing.risk_priority_sort`` /
    ``_risk_priority_key``: descending risk score, then descending changed-line
    count, then filename ascending. The native ``shino_score_file`` scorer sees
    only (filename, patch) and returns one score, so the changed-line tiebreak
    is counted here in Python. Falls back to pure-Python scoring when the
    native library is unavailable. Returns a new list; never None.
    """
    lib = _load_lib()
    items = list(diff_files)

    def _score(f) -> int:
        name = getattr(f, "filename", "") or ""
        patch = getattr(f, "patch", "") or ""
        fb = _b(name)
        pb = _b(patch)
        if lib is not None:
            return int(lib.shino_score_file(fb, len(fb), pb, len(pb)))
        return _py_score(name, patch)

    # Stable two-pass sort: filename ascending first, then (score, changed
    # lines) descending — equal keys keep the filename-ascending order.
    items.sort(key=lambda f: str(getattr(f, "filename", "") or ""))
    items.sort(key=lambda f: (_score(f), _patch_changed_lines(getattr(f, "patch", ""))),
               reverse=True)
    return items


# ---------------------------------------------------------------------------
# Smart Router: per-model circuit breaker (Rust-native, Python fallback)
# ---------------------------------------------------------------------------

_PY_BREAKERS: dict = {}


def _coerce_circuit_args(model, kind):
    if isinstance(model, bytes):
        model_b = model
    else:
        model_b = str(model).encode("utf-8")
    if kind is None:
        kind_b = b"ok"
    elif isinstance(kind, bytes):
        kind_b = kind
    else:
        kind_b = str(kind).encode("utf-8")
    return model_b, kind_b


def circuit_check(model) -> bool:
    """True if the model may be called now; False while its breaker is open."""
    # A persisted open circuit wins over everything: it is the only breaker
    # state that survives the process boundary between pr-agent runs.
    if circuit_state.persist_enabled() and circuit_state.is_open(model):
        return False
    lib = _load_lib()
    model_b, _ = _coerce_circuit_args(model, None)
    if lib is not None and hasattr(lib, "shino_circuit_check"):
        lib.shino_circuit_check.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        lib.shino_circuit_check.restype = ctypes.c_int
        return bool(lib.shino_circuit_check(model_b, len(model_b)))
    entry = _PY_BREAKERS.get(str(model))
    if entry is None:
        return True
    return (time.time() - entry[0]) >= entry[1]


def circuit_report(model, kind) -> bool:
    """Report a model outcome; returns True if its circuit is now open."""
    lib = _load_lib()
    model_b, kind_b = _coerce_circuit_args(model, kind)
    if lib is not None and hasattr(lib, "shino_circuit_report"):
        lib.shino_circuit_report.argtypes = [
            ctypes.c_char_p, ctypes.c_size_t,
            ctypes.c_char_p, ctypes.c_size_t,
        ]
        lib.shino_circuit_report.restype = ctypes.c_int
        opened = bool(lib.shino_circuit_report(model_b, len(model_b), kind_b, len(kind_b)))
    else:
        if kind is None or str(kind) == "ok":
            _PY_BREAKERS.pop(str(model), None)
            opened = False
        else:
            cooldown = circuit_state.COOLDOWNS.get(str(kind), circuit_state.DEFAULT_COOLDOWN)
            entry = _PY_BREAKERS.get(str(model))
            if entry is not None and entry[1] == cooldown:
                opened_at = entry[0]
            else:
                opened_at = time.time()
            _PY_BREAKERS[str(model)] = (opened_at, cooldown)
            opened = True
    if circuit_state.persist_enabled():
        circuit_state.record(model, kind)
    return opened
