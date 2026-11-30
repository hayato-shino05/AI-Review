"""Fuzzy re-detection matching for review findings across runs.

Exact fingerprints (see ``inline_comment_dedup``) only dedup a finding the
LLM re-emits verbatim. When a later run rewords the prose or moves the anchor
line, the fingerprint changes and the same issue is posted again. This module
provides the similarity side of the fix: a token-set Jaccard comparison over
"significant" tokens, gated to the same file and a bounded line distance, so a
reworded finding is recognised as the same issue while two genuinely different
bugs on nearby lines still post separately.

Only suppression is added here; every exact-fingerprint code path is unchanged.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A reworded finding usually stays on the same construct; 40 lines absorbs
# hunk drift without reaching across a file section.
FUZZY_LINE_TOLERANCE = 40
# Conservative on purpose: two different defects on adjacent lines must keep
# distinct token sets. Realistic LLM rewording preserves the technical nouns
# (function, field, error names) and scores well above this; only a near-total
# paraphrase falls below it and is reposted once.
#
# 0.63 chosen after measuring the proof corpus: a genuine reworded+regraded
# finding scores ~0.636, while realistic near-duplicate-but-distinct findings
# in the same function land at or below ~0.62. The old 0.60 threshold merged
# those distinct findings; 0.63 keeps the reword suppression with a small but
# deterministic margin.
FUZZY_JACCARD_THRESHOLD = 0.63
# Tiny findings have too few tokens for a stable similarity estimate; require
# an absolute shared-token floor on top of the ratio.
FUZZY_MIN_SHARED_TOKENS = 4

# Fingerprint kinds. Fuzzy re-detection only applies within a kind, and only
# key-issue findings participate at all: code-suggestion comments share the
# same files and lines as key issues, so letting them fuzzy-match would let a
# suggestion thread suppress a real finding (and vice versa).
FINGERPRINT_KIND_KEY_ISSUE = "key_issue"
FINGERPRINT_KIND_SUGGESTION = "suggestion"

_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
_HTML_TAG_RE = re.compile(r"<[^>]*>")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_DETAILS_BLOCK_RE = re.compile(r"<details>.*?</details>", re.DOTALL | re.IGNORECASE)
_PATH_RE = re.compile(r"^Path:\s*(?P<path>.+?)\s*$", re.MULTILINE)
_LINE_RE = re.compile(
    r"^Line:\s*(?P<start>\d+)(?:\s*-\s*(?P<end>\d+))?\s*$", re.MULTILINE
)

# English function words plus the boilerplate every rendered finding shares
# ("suggestion", "prompt", "fix" ...). Shared boilerplate would inflate every
# pair's similarity, so it never enters the token set.
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "but", "by", "can",
    "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "he", "her", "his", "how", "i", "if", "in", "into", "is", "it", "its",
    "may", "might", "must", "no", "not", "of", "on", "or", "our", "she",
    "should", "so", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "to", "was", "we", "were", "what", "when", "where",
    "which", "who", "why", "will", "with", "would", "you", "your",
    "about", "above", "after", "again", "against", "all", "also", "any",
    "because", "before", "below", "between", "both", "during", "each",
    "few", "more", "most", "other", "some", "such", "than", "too", "very",
    "just", "only", "over", "under", "own", "same", "too", "very",
    "able", "need", "needs", "make", "makes", "made", "get", "gets", "got",
    "use", "used", "using", "via", "per", "etc",
    # prompt/renderer boilerplate
    "suggestion", "prompt", "fix", "fixed", "fixes", "fixing", "ai",
    "comment", "comments", "left", "during", "code", "review", "reviewer",
    "path", "line", "lines", "file", "files", "details", "summary",
    "issue", "issues", "above", "determine", "whether", "valid", "should",
    "directly", "markdown", "here", "see", "note", "notes", "example",
    "warning", "error", "errors", "problem", "possible", "potential",
})


def normalize_path(path) -> str | None:
    """Canonicalise a repo path the same way finding state does."""
    if path is None:
        return None
    path = str(path).strip().strip().strip("`").lstrip("/")
    return path or None


def significant_tokens(text: str) -> frozenset:
    """Return the set of tokens that identify a finding's content.

    HTML (badge images, details blocks), URLs and the shared prompt boilerplate
    are removed first so only the finding's own words and identifiers remain.
    Severity words are kept: a re-grade changes only a token or two, which the
    Jaccard threshold already absorbs, while dropping them would merge
    genuinely different defects ("high memory" vs "low memory").
    """
    text = _DETAILS_BLOCK_RE.sub(" ", text or "")
    text = _HTML_TAG_RE.sub(" ", text)
    text = _URL_RE.sub(" ", text)
    tokens = set()
    for token in _TOKEN_RE.findall(text.lower()):
        if token not in _STOPWORDS:
            tokens.add(token)
    return frozenset(tokens)


def jaccard_similarity(a: frozenset, b: frozenset) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _extract_location(text: str) -> tuple:
    path_match = _PATH_RE.search(text)
    line_match = _LINE_RE.search(text)
    path = normalize_path(path_match.group("path")) if path_match else None
    start = int(line_match.group("start")) if line_match else None
    end = line_match.group("end") if line_match else None
    return path, start, int(end) if end else start


def parse_comment_location(body: str) -> tuple:
    """Extract ``(path, start_line, end_line)`` from a rendered comment body.

    Key-issue comments embed ``Path:``/``Line:`` lines inside their "Prompt To
    Fix" details block, which is the only place the location survives once the
    comment is posted. The issue prose rendered *before* the details block can
    itself quote ``Path:``/``Line:`` lines, so only the details block(s) are
    searched; the whole body is used only when the comment has no details
    block at all. Returns ``(None, None, None)`` when absent.
    """
    body = body or ""
    blocks = list(_DETAILS_BLOCK_RE.finditer(body))
    if not blocks:
        return _extract_location(body)
    line_only = None
    for block in blocks:
        path, start, end = _extract_location(block.group(0))
        if path is not None:
            return path, start, end
        if line_only is None and (start is not None or end is not None):
            line_only = (path, start, end)
    return line_only if line_only is not None else (None, None, None)


def line_gap(start_a, end_a, start_b, end_b) -> int | None:
    """Distance between two line ranges; 0 when they overlap.

    Returns None when any bound is missing, so callers can fail closed.
    """
    if start_a is None or start_b is None:
        return None
    a0, a1 = start_a, end_a if end_a is not None else start_a
    b0, b1 = start_b, end_b if end_b is not None else start_b
    return max(0, max(a0 - b1, b0 - a1))


def fuzzy_similarity(file_a, start_a, end_a, body_a,
                     file_b, start_b, end_b, body_b) -> float | None:
    """Jaccard score when the location gate passes, else None.

    The gate requires the same file and a line gap within
    ``FUZZY_LINE_TOLERANCE``; findings without a usable location never match.
    """
    if normalize_path(file_a) != normalize_path(file_b):
        return None
    gap = line_gap(start_a, end_a, start_b, end_b)
    if gap is None or gap > FUZZY_LINE_TOLERANCE:
        return None
    return jaccard_similarity(significant_tokens(body_a), significant_tokens(body_b))


def findings_fuzzy_match(file_a, start_a, end_a, body_a,
                         file_b, start_b, end_b, body_b,
                         threshold: float = FUZZY_JACCARD_THRESHOLD) -> bool:
    if normalize_path(file_a) != normalize_path(file_b):
        return False
    gap = line_gap(start_a, end_a, start_b, end_b)
    if gap is None or gap > FUZZY_LINE_TOLERANCE:
        return False
    tokens_a = significant_tokens(body_a)
    tokens_b = significant_tokens(body_b)
    if len(tokens_a & tokens_b) < FUZZY_MIN_SHARED_TOKENS:
        return False
    return jaccard_similarity(tokens_a, tokens_b) >= threshold


@dataclass(frozen=True)
class FuzzyEntry:
    """One already-posted comment kept for fuzzy re-detection."""

    path: str
    line_start: int | None
    line_end: int | None
    tokens: frozenset
    fingerprints: frozenset
    kind: str = FINGERPRINT_KIND_KEY_ISSUE
