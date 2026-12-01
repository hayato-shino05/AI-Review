"""Shared issue-severity classification for review renderers.

Both ``pr_reviewer`` (inline comments) and ``review_upgrade`` (Greptile-style
summary block) classify each finding into P0-P3 + optional Security badge.
Keyword matching must be precise: bare substrings like ``leak`` or ``token``
previously promoted ordinary defects ("Resource Leak Risk", LLM "token"
counts) to P1+Security. Explicit severity markers emitted by the model win;
keywords are only a fallback. Findings that only claim vague "behavior may
change"-style concerns are demoted one tier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Explicit severity markers the model may place in the header, e.g.
# "[P1]", "P0:", "(p3)", "**P2**".
_EXPLICIT_SEVERITY_RE = re.compile(r"(?:\[|\(|\*\*)?\b(P[0-3])\b(?:\]|\)|\*\*)?\s*[:\-–—]?", re.IGNORECASE)

# Word-boundary keyword tiers. Multi-word security phrases only — bare
# "leak"/"token"/"auth" caused false Security+P1 promotions.
_P0_RE = re.compile(
    r"\b(?:p0|data\s+loss|drop(?:s|ped|ping)?\s+(?:the\s+)?(?:table|schema|database|column|db)|"
    r"unrecoverable|truncat(?:e|es|ed|ing|ion))\b",
    re.IGNORECASE,
)
_SECURITY_RE = re.compile(
    r"\b(?:security|secret|vulnerab\w*|unauthori[sz]ed|forg\w+|credential\w*|"
    r"private[-\s]key|xss|csrf|sql\s+injection|command\s+injection|path\s+traversal|"
    r"auth(?:entication|orization)?\s+bypass|token\s+leak|leak\w*\s+of\s+(?:secret|credential|token|key|password)|"
    r"hardcoded\s+(?:secret|key|password|token))\b",
    re.IGNORECASE,
)
_P1_RE = re.compile(
    r"\b(?:p1|race\s+condition|data\s+race|overflow|crash\w*|panic\w*|toctou|"
    r"corrupt\w*|deadlock\w*|blocking|infinite\s+loop|out[-\s]of[-\s]bounds|use[-\s]after[-\s]free)\b",
    re.IGNORECASE,
)
_P3_RE = re.compile(r"\b(?:nit|p3|style|typo\w*|minor|low)\b", re.IGNORECASE)

# Vague-claim hedges across the three supported output languages. A finding
# matching these AND lacking concrete anchors (backtick code, digits, line
# refs, arrows) does not identify a reproducible trigger.
_VAGUE_RE = re.compile(
    r"(?:có\s+thể\s+(?:thay\s+đổi|ảnh\s+hưởng|gây|dẫn)|có\s+thể\s+làm|"
    r"\bmay\s+(?:change|affect|cause|lead|result|introduce)|\bmight\s+(?:change|affect|cause|lead)|"
    r"\bpossibly\b|behavior\s+change|behaviou?r\s+(?:may\s+)?change|"
    r"可能性|変わる可能性|影響する可能性|異なる可能性|起こり得る)",
    re.IGNORECASE,
)
# Concrete anchors: backtick code, digits, line refs, arrows, function-call
# syntax ``name(``, or quoted code-ish tokens ``'foo.bar'``/``"x-y"``.
_CONCRETE_ANCHOR_RE = re.compile(
    r"[`0-9=>]|:\d+|->|→|\w+\s*\(|['\"][\w./$-]+['\"]"
)

_SEVERITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}

# Triage label emitted by the opt-in pre-existing tier ([pr_reviewer]
# preexisting_tier_enabled / SHINO_PREEXISTING_TIER). A defect that predates
# the diff is real but not attributable to it, so it renders at the lowest
# severity tier regardless of how severe the defect itself is.
_PREEXISTING_LABEL_RE = re.compile(r"\[\s*pre[- ]existing\s*\]", re.IGNORECASE)


@dataclass(frozen=True)
class SeverityClassification:
    p_code: str
    is_security: bool
    is_vague: bool
    was_demoted: bool


def _explicit_marker(text: str) -> str | None:
    m = _EXPLICIT_SEVERITY_RE.search(text)
    return m.group(1).upper() if m else None


def is_vague_finding(header: str, content: str) -> bool:
    """True when the finding asserts only a hedge with no concrete anchor."""
    text = f"{header}\n{content}"
    if not _VAGUE_RE.search(text):
        return False
    return not _CONCRETE_ANCHOR_RE.search(content)


def classify_issue_severity(header: str, content: str) -> SeverityClassification:
    """Classify one finding into P0-P3 plus Security flag.

    Priority: explicit ``P0``-``P3`` marker in the header wins outright;
    otherwise P0 keywords > security (implies at least P1) > P1 keywords >
    P3 keywords > default P2. A vague hedge-only finding is demoted one tier.
    """
    header_l = header.lower()
    blob = f"{header}\n{content}"

    explicit = _explicit_marker(header)
    is_sec = bool(_SECURITY_RE.search(blob))
    is_vague = is_vague_finding(header, content)

    if explicit:
        p_code = explicit
    elif _P0_RE.search(blob):
        p_code = "P0"
    elif is_sec or _P1_RE.search(blob):
        p_code = "P1"
    elif _P3_RE.search(blob):
        p_code = "P3"
    else:
        p_code = "P2"

    was_demoted = False
    if is_vague and p_code != "P3":
        p_code = {"P0": "P1", "P1": "P2", "P2": "P3"}[p_code]
        was_demoted = True

    if p_code != "P3" and _PREEXISTING_LABEL_RE.search(header):
        p_code = "P3"
        was_demoted = True

    return SeverityClassification(p_code=p_code, is_security=is_sec,
                                  is_vague=is_vague, was_demoted=was_demoted)
