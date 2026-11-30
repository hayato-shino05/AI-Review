"""Cross-run deduplication of inline (line-anchored) comments.

Implements the feature requested in issue #2037: when the agent runs more
than once on the same PR/MR, it re-posts identical inline suggestions on
every run, cluttering the discussion (observed in particular on GitLab).
This module fingerprints each inline comment and embeds the fingerprint as
an HTML-comment marker in the posted body. On later runs the existing
comment bodies are scanned for those markers to rebuild the set of
already-posted fingerprints, and any suggestion whose fingerprint is already
present is skipped.

Two fingerprints are computed per comment and matched with OR semantics:

- Body fingerprint: SHA-256 over (relevant_file, anchor line, normalised
  body). The category/importance tag and the ``**Suggestion:**`` lead are
  stripped and whitespace is collapsed first. The default compares the first
  80 characters; providers may compare the complete body.
- Code fingerprint: SHA-256 over (relevant_file, anchor line, normalised
  contents of the first ```suggestion fenced block). Returns None when the
  body has no suggestion block, in which case matching falls back to the
  body fingerprint alone.

The OR-match catches both "same prose, different code" and "same code,
different prose" re-emissions of the same defect, which are the two ways an
LLM tends to restate a finding across runs.

The feature is opt-in via ``config.persistent_inline_comments`` (default
false) and is wired into the GitHub, GitLab, and Azure DevOps providers. The
marker-scan store needs no external infrastructure; a different backend
(database, cache) could populate the same load/seen/add interface.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator

from pr_agent.algo.fuzzy_dedup import (
    FINGERPRINT_KIND_KEY_ISSUE,
    FINGERPRINT_KIND_SUGGESTION,
    FUZZY_JACCARD_THRESHOLD,
    FUZZY_LINE_TOLERANCE,
    FUZZY_MIN_SHARED_TOKENS as _FUZZY_MIN_SHARED,
    FuzzyEntry,
    jaccard_similarity,
    line_gap as _line_gap,
    normalize_path,
    parse_comment_location,
    significant_tokens,
)
from pr_agent.algo.utils import _as_line, iter_suggestion_blocks

_MARKER_URL = r"https://github.com/The-PR-Agent/pr-agent"
BODY_MARKER_RE = re.compile(
    rf"<!-- pr-agent-dedup: ([a-f0-9]{{12}}) -->|\[pr-agent-dedup: "
    rf"([a-f0-9]{{12}})\]: {_MARKER_URL}"
)
CODE_MARKER_RE = re.compile(
    rf"<!-- pr-agent-dedup-code: ([a-f0-9]{{12}}) -->|\[pr-agent-dedup-code: "
    rf"([a-f0-9]{{12}})\]: {_MARKER_URL}"
)
KEY_ISSUE_LOCATION_MARKER_RE = re.compile(
    rf"<!-- pr-agent-key-issue-location: ([a-f0-9]{{12}}) -->|"
    rf"\[pr-agent-key-issue-location: ([a-f0-9]{{12}})\]: {_MARKER_URL}"
)
_MARKER_RES = (BODY_MARKER_RE, CODE_MARKER_RE, KEY_ISSUE_LOCATION_MARKER_RE)

_LEAD_RE = re.compile(r"^\*\*Suggestion:\*\*\s*", re.IGNORECASE)
_TAG_RE = re.compile(r"\[[^\]]+?,\s*importance:\s*\d+\]", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")
_DIFF_BLOCK_RE = re.compile(r"```diff[^\n]*\n(.*?)```", re.DOTALL)


def has_marker(body: str) -> bool:
    """True only if the body carries a well-formed dedup marker (12-hex),
    so incidental text mentioning the marker syntax is not mistaken for one."""
    return bool(BODY_MARKER_RE.search(body or "") or CODE_MARKER_RE.search(body or ""))


def is_agent_inline_comment(body: str) -> bool:
    body = (body or "").lstrip()
    return has_marker(body) or bool(_LEAD_RE.match(body))


def marker_fingerprints(body: str) -> set:
    """All dedup-marker fingerprints embedded in one comment body."""
    found = set()
    for marker_re in _MARKER_RES:
        for match in marker_re.finditer(body or ""):
            found.update(group for group in match.groups() if group)
    return found


def _strip_markers(body: str) -> str:
    """Remove embedded dedup markers so a pre-marked body fingerprints the
    same as its original (markers are appended after marking)."""
    body = BODY_MARKER_RE.sub("", body or "")
    body = CODE_MARKER_RE.sub("", body)
    body = KEY_ISSUE_LOCATION_MARKER_RE.sub("", body)
    return body


def strip_markers(body: str) -> str:
    """Remove well-formed dedup markers from a comment body, keeping any text that merely quotes them."""
    return _strip_markers(body)


class _DedupFingerprint(str):
    """A fingerprint that also carries the location/text it was computed from.

    ``InlineCommentStore.seen`` receives only the fingerprint string, so the
    file, anchor line and significant tokens travel on the value itself. The
    string content is unchanged, so markers, hashing and equality behave
    exactly as before; fingerprints rebuilt from comment markers are plain
    strings and simply never take the fuzzy path.
    """

    __slots__ = ("dedup_file", "dedup_line_start", "dedup_line_end", "dedup_tokens", "dedup_kind")

    def __new__(cls, value, *, file=None, line_start=None, line_end=None, tokens=None, kind=None):
        obj = super().__new__(cls, value)
        obj.dedup_file = file
        obj.dedup_line_start = line_start
        obj.dedup_line_end = line_end
        obj.dedup_tokens = tokens
        obj.dedup_kind = kind
        return obj


def _annotate(fingerprint: str, relevant_file, target_line_no, body: str,
              kind: str | None = None) -> _DedupFingerprint:
    line_start = _as_line(target_line_no)
    line_end = line_start
    path, parsed_start, parsed_end = parse_comment_location(body)
    if line_start is None and parsed_start is not None:
        line_start = parsed_start
        line_end = parsed_end
    file = normalize_path(relevant_file) or path
    return _DedupFingerprint(
        fingerprint,
        file=file,
        line_start=line_start,
        line_end=line_end,
        tokens=significant_tokens(strip_markers(body)),
        kind=kind,
    )


def _body_fingerprint(relevant_file: str, target_line_no, body: str, max_chars: int | None) -> str:
    normalised = _LEAD_RE.sub("", _strip_markers(body))
    normalised = _TAG_RE.sub("", normalised)
    normalised = _WS_RE.sub(" ", normalised).strip().lower()
    if max_chars is not None:
        normalised = normalised[:max_chars]
    key = f"{relevant_file}|{target_line_no}|{normalised}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def body_fingerprint(relevant_file: str, target_line_no, body: str) -> str:
    return _annotate(_body_fingerprint(relevant_file, target_line_no, body, 80),
                     relevant_file, target_line_no, body, kind=FINGERPRINT_KIND_SUGGESTION)


def full_body_fingerprint(relevant_file: str, target_line_no, body: str) -> str:
    return _annotate(_body_fingerprint(relevant_file, target_line_no, body, None),
                     relevant_file, target_line_no, body, kind=FINGERPRINT_KIND_SUGGESTION)


def key_issue_fingerprint(relevant_file: str, body: str) -> str:
    key = f"{relevant_file}|{body}"
    fingerprint = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return _annotate(fingerprint, relevant_file, None, body, kind=FINGERPRINT_KIND_KEY_ISSUE)


# Severity is a judgement that changes between runs without changing the
# defect, so it is removed before hashing: P0-P3, the [BLOCKING]/[IMPORTANT]/
# [NIT]/[QUESTION]/[Actionable]/[Informational] labels, emoji badges, HTML
# badge markup, and bare severity-scale words.
_STABLE_NOISE_RE = re.compile(
    r"<[^>]+>"
    r"|\[(?:blocking|important|nit|question|actionable|informational|p[0-3])\]"
    r"|[🔴🟡🟢❓⚪✅❌]"
    r"|\b(?:p[0-3]|blocking|critical|high|medium|low|severity)\b",
    re.IGNORECASE,
)


def key_issue_stable_fingerprint(relevant_file: str, body: str) -> str:
    """Fingerprint of a finding with severity noise removed.

    Used in addition to ``key_issue_fingerprint`` when matching findings
    across runs: a re-graded finding keeps this id even though the raw body
    (and therefore ``key_issue_fingerprint``) changed. The persisted
    ``finding_id`` is untouched, so existing state markers stay valid.
    """
    normalised = _STABLE_NOISE_RE.sub(" ", _strip_markers(body or ""))
    normalised = _WS_RE.sub(" ", normalised).strip().lower()
    key = f"{relevant_file}|{normalised}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def key_issue_location_fingerprint(fingerprint: str, start_line: int, end_line: int) -> str:
    key = f"{fingerprint}|{start_line}|{end_line}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def code_fingerprint(relevant_file: str, target_line_no, body: str) -> str | None:
    code = extract_suggestion_code(body)
    if not code:
        return None
    # Do not lower-case: code is case-sensitive, so case-only differences
    # must produce distinct fingerprints.
    code = _WS_RE.sub(" ", code).strip()
    if not code:
        return None
    key = f"{relevant_file}|{target_line_no}|code|{code}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def extract_suggestion_code(body: str) -> str | None:
    body = _strip_markers(body)
    block = next(iter_suggestion_blocks(body), None)
    if block is not None and block[2] is not None:
        return block[2].strip("\n")
    diff_match = _DIFF_BLOCK_RE.search(body)
    if diff_match:
        return _reconstruct_improved_code(diff_match.group(1))
    return None


def _reconstruct_improved_code(diff_text: str) -> str | None:
    """Rebuild the post-change code from a unified diff inside a ```diff fence.

    Context and added lines drop their leading space or ``+`` prefix and removed
    lines are dropped, mirroring how Azure DevOps renders a suggestion as a diff
    block."""
    lines = []
    for line in diff_text.splitlines():
        if line.startswith((" ", "+")):
            lines.append(line[1:])
        elif line.startswith("-"):
            continue
    if not lines:
        return None
    return "\n".join(lines).strip("\n")


def _render_marker(prefix: str, fingerprint: str, git_provider=None) -> str:
    supports_html = getattr(git_provider, "supports_html_comment_markers", lambda: True)
    if supports_html() is False:
        return f"[{prefix}: {fingerprint}]: https://github.com/The-PR-Agent/pr-agent"
    return f"<!-- {prefix}: {fingerprint} -->"


def build_markers(body_fp: str, code_fp: str | None, git_provider=None) -> str:
    markers = [_render_marker("pr-agent-dedup", body_fp, git_provider)]
    if code_fp is not None:
        markers.append(_render_marker("pr-agent-dedup-code", code_fp, git_provider))
    return "\n".join(markers)


def _append_markers(body: str, markers: str, max_chars: int | None) -> str:
    suffix = f"\n\n{markers}"
    if max_chars and len(body) + len(suffix) > max_chars:
        body = body[: max(0, max_chars - len(suffix))]
    return f"{body}{suffix}"


def body_with_markers(body: str, body_fp: str, code_fp: str | None,
                      max_chars: int | None = None, git_provider=None) -> str:
    """Append the dedup marker(s) to a comment body. If max_chars is given and
    body + markers would exceed it, the body is clipped (never the markers) so
    the fingerprint marker always survives for the next run's scan."""
    return _append_markers(body, build_markers(body_fp, code_fp, git_provider), max_chars)


def key_issue_body_with_markers(body: str, body_fp: str, location_fp: str,
                                max_chars: int | None = None, git_provider=None) -> str:
    markers = (f"{build_markers(body_fp, None, git_provider)}\n"
               f"{_render_marker('pr-agent-key-issue-location', location_fp, git_provider)}")
    return _append_markers(body, markers, max_chars)


def iter_existing_inline_comment_bodies(git_provider) -> Iterator[str]:
    """Yield the body of every existing comment on the current PR/MR.

    Providers with a persistent comment-body capability are handled through
    that interface. The remaining legacy providers use their provider-specific
    APIs; unsupported providers raise NotImplementedError so the store can
    degrade to within-run dedup only.
    """
    persistent_bodies = getattr(git_provider, "get_persistent_comment_bodies", None)
    if callable(persistent_bodies):
        yield from persistent_bodies()
        return

    provider_name = type(git_provider).__name__
    if provider_name == "GithubProvider":
        for comment in git_provider.pr.get_comments():
            yield getattr(comment, "body", "") or ""
    elif provider_name == "GitLabProvider":
        for discussion in git_provider.mr.discussions.list(get_all=True):
            attrs = getattr(discussion, "attributes", None) or {}
            for note in attrs.get("notes", []) or []:
                if isinstance(note, dict):
                    yield note.get("body", "") or ""
        # The committable-suggestion fallback posts via mr.notes.create, which
        # may not surface as a discussion; scan plain notes too so their markers
        # are seen on later runs.
        for note in git_provider.mr.notes.list(get_all=True):
            yield getattr(note, "body", "") or ""
        # gitlab.publish_code_suggestions_as_review queues suggestions as draft notes
        # (invisible in the discussions/notes listings above until published). Scan
        # them too, so a marker from a draft that's still pending - e.g. because a
        # prior run's bulk-publish failed - is still seen, instead of being re-posted
        # as a duplicate once it (or a fresh copy) is eventually published.
        for draft in git_provider.mr.draft_notes.list(get_all=True):
            yield getattr(draft, "note", "") or ""
    elif provider_name == "AzureDevopsProvider":
        yield from git_provider.get_persistent_comment_bodies()
    else:
        raise NotImplementedError(
            f"inline-comment dedup not implemented for {provider_name}"
        )


def can_verify_inline_comment_publication(git_provider) -> bool:
    return (callable(getattr(git_provider, "get_persistent_comment_bodies", None)) and
            callable(getattr(git_provider, "get_recent_inline_comment_bodies", None)))


class InlineCommentStore:
    """Set of already-posted inline-comment fingerprints for one PR/MR.

    The existing comment bodies are scanned lazily on first lookup and the
    seen-set is held in memory for the rest of the run. A failure to list
    existing comments degrades to within-run dedup only and never raises
    into the publish path.
    """

    def __init__(self, git_provider):
        self._git_provider = git_provider
        self._keys: set = set()
        self._released: set = set()
        self._fuzzy_entries: list = []
        self._loaded = False
        self._load_failed = False

    def load(self) -> set:
        if self._loaded:
            return self._keys
        try:
            for body in iter_existing_inline_comment_bodies(self._git_provider):
                self.add_body(body)
            fingerprints = getattr(
                self._git_provider, "get_existing_inline_comment_fingerprints", None
            )
            if callable(fingerprints):
                for fingerprint in fingerprints():
                    self.add(fingerprint)
        except Exception as e:
            self._load_failed = True
            from pr_agent.log import get_logger
            get_logger().info(
                f"Persistent inline comments: could not load existing comments, "
                f"within-run dedup only. error={e}"
            )
        self._keys -= self._released
        if self._released:
            self._fuzzy_entries = [
                entry for entry in self._fuzzy_entries
                if not (entry.fingerprints & self._released)
            ]
        self._loaded = True
        return self._keys

    @property
    def load_failed(self) -> bool:
        return self._load_failed

    def seen(self, fingerprint: str | None) -> bool:
        if fingerprint is None:
            return False
        if fingerprint in self.load():
            return True
        return self._seen_fuzzy(fingerprint)

    @staticmethod
    def _logger():
        from pr_agent.log import get_logger
        return get_logger()

    def _seen_fuzzy(self, fingerprint) -> bool:
        """Fuzzy re-detection: suppress a repost of a finding already posted
        under a different fingerprint (reworded body, moved anchor line).

        Only fingerprints produced by this module's fingerprint functions carry
        the file/line/token metadata the gate needs; marker-derived plain
        strings return False here, so the exact path above is the only one they
        ever take. Fuzzy matching is restricted to key-issue findings: a
        code-suggestion fingerprint must never suppress (or be suppressed by) a
        key-issue finding, since the two comment kinds describe different
        artifacts even when they share file, lines and vocabulary.
        """
        kind = getattr(fingerprint, "dedup_kind", None)
        if kind != FINGERPRINT_KIND_KEY_ISSUE:
            return False
        file = getattr(fingerprint, "dedup_file", None)
        tokens = getattr(fingerprint, "dedup_tokens", None)
        if not file or not tokens:
            return False
        line_start = getattr(fingerprint, "dedup_line_start", None)
        line_end = getattr(fingerprint, "dedup_line_end", None)
        for entry in self._fuzzy_entries:
            if entry.kind != kind or entry.path != file:
                continue
            gap = _line_gap(entry.line_start, entry.line_end, line_start, line_end)
            if gap is None or gap > FUZZY_LINE_TOLERANCE:
                continue
            shared = len(tokens & entry.tokens)
            if shared < _FUZZY_MIN_SHARED:
                continue
            score = jaccard_similarity(tokens, entry.tokens)
            if score >= FUZZY_JACCARD_THRESHOLD:
                # Never suppress silently: a fuzzy match deletes the finding
                # from both the inline comments and the summary, so the pair
                # and the scores that caused it must be auditable.
                self._logger().info(
                    "Persistent inline comments: fuzzy dedup suppressed a "
                    "key-issue finding as a re-post of an existing comment "
                    f"(fingerprint={fingerprint}, matched={sorted(entry.fingerprints)}, "
                    f"file={file}, line_gap={gap}, shared_tokens={shared}, "
                    f"jaccard={score:.3f}, threshold={FUZZY_JACCARD_THRESHOLD})"
                )
                return True
        return False

    def add(self, fingerprint: str | None) -> None:
        if fingerprint is not None:
            self._keys.add(fingerprint)
            kind = getattr(fingerprint, "dedup_kind", None)
            file = getattr(fingerprint, "dedup_file", None)
            tokens = getattr(fingerprint, "dedup_tokens", None)
            # Only key-issue findings enter the fuzzy index; suggestion
            # fingerprints keep exact-match dedup only.
            if kind == FINGERPRINT_KIND_KEY_ISSUE and file and tokens:
                self._fuzzy_entries.append(FuzzyEntry(
                    path=file,
                    line_start=getattr(fingerprint, "dedup_line_start", None),
                    line_end=getattr(fingerprint, "dedup_line_end", None),
                    tokens=tokens,
                    fingerprints=frozenset({fingerprint}),
                    kind=kind,
                ))

    def add_body(self, body: str) -> None:
        fingerprints = marker_fingerprints(body)
        self._keys |= fingerprints
        # Only bodies this agent posted carry the location block fuzzy matching
        # needs; the review summary has no markers and must never suppress an
        # inline comment just for mentioning the same finding. The "Prompt To
        # Fix With AI" details block is the key-issue comment signature, so a
        # code-suggestion comment that happens to quote Path:/Line: lines can
        # never enter the key-issue fuzzy index.
        if (not fingerprints or not is_agent_inline_comment(body)
                or "Prompt To Fix With AI" not in body):
            return
        path, start, end = parse_comment_location(body)
        if not path:
            return
        self._fuzzy_entries.append(FuzzyEntry(
            path=path,
            line_start=start,
            line_end=end,
            tokens=significant_tokens(strip_markers(body)),
            fingerprints=fingerprints,
            kind=FINGERPRINT_KIND_KEY_ISSUE,
        ))

    def release(self, fingerprints) -> None:
        """Forget fingerprints whose threads the outdated-thread sweep resolved, so they
        stop suppressing their own replacements. Applied to what is already loaded and
        again after any later load, since the sweep and the load can run in either order.
        Human-resolved threads never reach here and stay suppressive."""
        released = set(fingerprints)
        self._released |= released
        self._keys -= self._released
        if released:
            self._fuzzy_entries = [
                entry for entry in self._fuzzy_entries
                if not (entry.fingerprints & released)
            ]


def get_inline_comment_store(git_provider) -> InlineCommentStore:
    """Return the per-provider store, creating and caching it on first use."""
    store = getattr(git_provider, "_inline_comment_store", None)
    if store is None:
        store = InlineCommentStore(git_provider)
        git_provider._inline_comment_store = store
    return store
