"""Secret redaction for prompt-bound diff/patch text.

Ported from owlet-lens ``pipelines/scripts/lib/diff-secret-redact.js``. The LLM
review pipeline sends PR diffs to external model providers, so credential-shaped
content must be stripped before it leaves the process. Redaction is
line-count preserving: every source line maps to exactly one output line, so
hunk headers, ``@@`` markers, and ``+``/``-``/space diff markers stay valid and
line numbers reported by the model still resolve.

Only stdlib ``re`` is used; the patterns intentionally mirror the JavaScript
original so both codebases redact the same shapes.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

# Provider key prefixes — more-specific prefixes first (sk-ant- before sk-).
_PREFIX_RES = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9_\-])sk-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{36,}"),
    re.compile(r"ghs_[A-Za-z0-9]{36,}"),
    re.compile(r"gho_[A-Za-z0-9]{36,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{22,}"),
    re.compile(r"glpat-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"ASIA[0-9A-Z]{16}"),
    re.compile(r"xox[bpsa]-[A-Za-z0-9\-]{20,}"),
    # JSON Web Tokens: three base64url segments starting with the eyJ header.
    re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"),
    # SendGrid API keys: SG.<seg>.<seg>[.<seg>]
    re.compile(r"SG\.[A-Za-z0-9_\-]{16,}(?:\.[A-Za-z0-9_\-]{16,}){1,2}"),
    # Stripe secret/restricted live keys.
    re.compile(r"[sr]k_live_[A-Za-z0-9]{16,}"),
    # npm access tokens.
    re.compile(r"(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{30,}"),
    # DigitalOcean personal access tokens.
    re.compile(r"(?<![A-Za-z0-9_])dop_v1_[A-Za-z0-9]{20,}"),
    # Hugging Face access tokens.
    re.compile(r"(?<![A-Za-z0-9_])hf_[A-Za-z0-9]{20,}"),
]
# Slack incoming-webhook URLs: keep scheme/host, redact the secret path
# (T.../B.../<token>) so the webhook can no longer be invoked.
_SLACK_WEBHOOK_RE = re.compile(r"(https://hooks\.slack\.com/services/)[A-Za-z0-9/_\-]+")

_SECRET_KEY = (
    r"(?:password|passwd|secret|secret[_-]?key|token|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|auth[_-]?token)"
)
# Quoted assignment: api_key="...", "password": '...', token = "..."
_QUOTED_ASSIGN_RE = re.compile(
    r"([\"']?" + _SECRET_KEY + r"[\"']?\s*[:=]\s*)(['\"])(.+?)\2", re.IGNORECASE
)
# Unquoted assignment: token=abc123..., api_key: wJalrXUtnFEMI...
# The lookahead skips plain dotted member chains (obj.token = opts.value),
# which are code references, not secrets.
_UNQUOTED_ASSIGN_RE = re.compile(
    r"([\"']?" + _SECRET_KEY + r"[\"']?\s*[:=]\s*)"
    r"(?![A-Za-z_][A-Za-z_]*\.[A-Za-z_][A-Za-z_]*\b)([A-Za-z0-9_\-./+]{16,})",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{20,}", re.IGNORECASE)
# Connection strings with embedded credentials: scheme://user:password@host
_CONNECTION_RE = re.compile(r"(:\/\/[^:@\s]+:)([^@\s]{4,})(@)")

# Covers plain "PRIVATE KEY" plus labeled variants (RSA/EC/DSA/OPENSSH/ENCRYPTED)
# and armored "PGP PRIVATE KEY BLOCK".
_PEM_BEGIN_SRC = r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----"
_PEM_END_SRC = r"-----END (?:[A-Z]+ )*PRIVATE KEY(?: BLOCK)?-----"
_PEM_BEGIN_RE = re.compile(_PEM_BEGIN_SRC)
_PEM_END_RE = re.compile(_PEM_END_SRC)
# A redacted line keeps its diff marker and indentation, nothing else.
# Numbered hunks (decouple_and_convert_to_hunks_with_lines_numbers) prefix each
# line with "<lineno> " before the +/- marker, e.g. "887 +      KEYDATA" or
# "881        context"; the digits+whitespace group preserves that anchor so
# the model can still cite the line. ``\d+\s+`` requires whitespace after the
# number so a base64 material line that happens to start with digits is not
# partially preserved.
_PEM_PAD_RE = re.compile(r"^(?:\d+\s+)?[+\- ]?\s*")


def _find_pem_spans(text: str) -> list[tuple[int, int, int]]:
    """Locate non-overlapping PEM key-material spans.

    A span runs from a BEGIN delimiter to the next END delimiter, or to the end
    of the text when the block is truncated. Returns (begin_start, end_start,
    material_end) tuples; end_start is -1 for truncated blocks.
    """
    spans: list[tuple[int, int, int]] = []
    cursor = 0
    while True:
        begin = _PEM_BEGIN_RE.search(text, cursor)
        if not begin:
            break
        end = _PEM_END_RE.search(text, begin.end())
        end_start = end.start() if end else -1
        material_end = end.end() if end else len(text)
        spans.append((begin.start(), end_start, material_end))
        cursor = material_end
    return spans


def _render_pem_span(text: str, span: tuple[int, int, int]) -> str:
    """Render one PEM span as redaction tokens, one per source line.

    Only the material strictly between the delimiters is destroyed. Text before
    the BEGIN on its line and after the END on its line is kept by the caller's
    raw segments, preserving inline blocks such as ``const k = `...`;``.
    """
    begin_start, end_start, material_end = span
    truncated = end_start == -1
    first_nl = text.find("\n", begin_start)
    spans_lines = first_nl != -1 and (truncated or first_nl < end_start)

    if not spans_lines:
        return "[REDACTED-PEM-BEGIN]" if truncated else "[REDACTED-PEM]"

    parts = ["[REDACTED-PEM-BEGIN]"]
    line_start = first_nl + 1
    while line_start < material_end:
        nl = text.find("\n", line_start)
        line_stop = len(text) if nl == -1 else nl
        is_end_line = not truncated and end_start >= line_start and end_start < line_stop
        # Pad comes from the text before the delimiter, never from the
        # delimiter itself; bound the slice so \s* cannot cross the END marker.
        pad_end = end_start if is_end_line else line_stop
        pad = _PEM_PAD_RE.match(text[line_start:pad_end])
        pad_text = pad.group(0) if pad else ""

        if is_end_line:
            parts.append(f"{pad_text}[REDACTED-PEM-END]")
            break
        parts.append(f"{pad_text}[REDACTED]")
        if line_stop >= material_end:
            break
        line_start = line_stop + 1

    # A truncated block can end exactly on a newline; the following empty line
    # still counts, so keep the line count honest.
    if text[material_end - 1] == "\n":
        parts.append("")

    return "\n".join(parts)


def _redact_pem_blocks(text: str) -> tuple[str, int]:
    spans = _find_pem_spans(text)
    if not spans:
        return text, 0
    out: list[str] = []
    cursor = 0
    for span in spans:
        out.append(text[cursor:span[0]])
        out.append(_render_pem_span(text, span))
        cursor = span[2]
    out.append(text[cursor:])
    return "".join(out), len(spans)


def _quoted_sub(match: re.Match) -> str:
    return f"{match.group(1)}{match.group(2)}{REDACTED}{match.group(2)}"


def _prefix_sub(match: re.Match) -> str:
    return f"{match.group(1)}{REDACTED}"


def _connection_sub(match: re.Match) -> str:
    return f"{match.group(1)}{REDACTED}{match.group(3)}"


def _slack_webhook_sub(match: re.Match) -> str:
    return f"{match.group(1)}{REDACTED}"


def _redact(text: str) -> tuple[str, int]:
    count = 0
    for rx in _PREFIX_RES:
        text, n = rx.subn(REDACTED, text)
        count += n
    text, n = _QUOTED_ASSIGN_RE.subn(_quoted_sub, text)
    count += n
    text, n = _UNQUOTED_ASSIGN_RE.subn(_prefix_sub, text)
    count += n
    text, n = _BEARER_RE.subn(_prefix_sub, text)
    count += n
    text, n = _CONNECTION_RE.subn(_connection_sub, text)
    count += n
    text, n = _SLACK_WEBHOOK_RE.subn(_slack_webhook_sub, text)
    count += n
    text, n = _redact_pem_blocks(text)
    count += n
    return text, count


def redact_secrets_with_count(text: str) -> tuple[str, int]:
    """Redact secret-shaped content; returns (redacted_text, redaction_count)."""
    if not isinstance(text, str) or not text:
        return (text if isinstance(text, str) else ""), 0
    return _redact(text)


def redact_secrets(text: str) -> str:
    """Return ``text`` with secrets replaced by ``[REDACTED]`` tokens.

    Line-count and diff-marker preserving: safe to run on unified-diff hunks
    before they are rendered into a prompt.
    """
    return redact_secrets_with_count(text)[0]
