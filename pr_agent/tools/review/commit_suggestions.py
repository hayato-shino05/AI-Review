"""Committable ```suggestion fence helpers (P1-8)."""

import re

from pr_agent.tools.review.status_helpers import _as_bool


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


_SUGGESTION_FENCE_RE = re.compile(r"```[ \t]*suggestion\b", re.IGNORECASE)
_SUGGESTION_OPENER_LINE_RE = re.compile(r"^[ \t]*(`{3,})[ \t]*suggestion[ \t]*\r?\n?$",
                                      re.IGNORECASE)


def _is_fence_only_line(line: str, min_backticks: int) -> bool:
    stripped = line.strip()
    return len(stripped) >= min_backticks and set(stripped) == {"`"}


def _preserve_commit_suggestion_fences(content: str) -> str:
    """Keep closed ```suggestion blocks committable; downgrade stray openers to ```text.

    Review findings carry prose, not structured replacement code, so a fence
    only reaches the provider when the model emitted one inside ``issue_content``.
    A block is preserved only when its opener is a bare ```suggestion line and a
    matching bare closing fence exists, mirroring how GitHub parses suggested
    changes; anything else is neutralized to ```text.
    """
    lines = content.splitlines(keepends=True)
    out = []
    i = 0
    while i < len(lines):
        opener = _SUGGESTION_OPENER_LINE_RE.match(lines[i])
        if opener is None:
            out.append(_SUGGESTION_FENCE_RE.sub("```text", lines[i]))
            i += 1
            continue
        fence_len = len(opener.group(1))
        close = i + 1
        while close < len(lines) and not _is_fence_only_line(lines[close], fence_len):
            close += 1
        if close == len(lines):
            # Unclosed opener: downgrade it and keep scanning the body.
            out.append(_SUGGESTION_FENCE_RE.sub("```text", lines[i]))
            i += 1
            continue
        out.extend(lines[i:close + 1])
        i = close + 1
    return "".join(out)


def _fix_commit_suggestions_enabled(git_provider) -> bool:
    """Whether ```suggestion fences may stay committable in inline comments.

    Opt-in via ``pr_reviewer.fix_commit_enabled`` and only on providers
    that render suggestion fences as one-click commits (GitHub). Findings
    carry no structured replacement code, so this never fabricates fixes —
    it only stops stripping fences the model already emitted. Best-effort:
    any failure falls back to the safe stripped rendering.
    """
    try:
        if not _as_bool(_pr().get_settings().pr_reviewer.get("fix_commit_enabled", False)):
            return False
        supports = getattr(git_provider, "supports_commit_suggestion_fences", None)
        return callable(supports) and supports() is True
    except Exception:
        return False
