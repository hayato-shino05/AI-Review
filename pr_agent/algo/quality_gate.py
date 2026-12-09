"""Deterministic quality-gate evaluation (SonarQube-inspired).

Evaluates configurable pass/fail conditions over the surviving review
findings — the PR's "new code" by definition. No LLM involved: metrics are
counts by severity/category plus the merge-readiness score, so the verdict
is reproducible and cheap.

Config sources (first match wins per key):
  - ``.shino-review.json`` ``qualityGate`` block (per-repo opt-in/override)
  - ``pr_reviewer.quality_gate_*`` settings (global defaults, default off)

Gate result shape::

    {"status": "passed"|"failed"|"skipped",
     "failed": [{"metric","op","value","actual"}],
     "metrics": {...}}
"""

from __future__ import annotations

from typing import Any, Iterable

from pr_agent.algo.severity import classify_issue_severity

# Metrics a condition may reference. ``score`` is the 0-5 merge-readiness
# score computed by review_run_store.compute_review_score.
CONDITION_METRICS = frozenset({
    "p0_count", "p1_count", "p2_count", "p3_count",
    "total_findings", "security_count", "score",
    # Sonar issue-type counts + security hotspots (review-pending security).
    "bug_count", "vulnerability_count", "code_smell_count",
    "hotspot_count",
})

# SonarQube issue types derived deterministically from the finding category
# and security flag: vulnerability (security), bug (defect), code_smell
# (everything else — style, docs, performance, edge-case hardening).
_ISSUE_TYPE_BY_CATEGORY = {
    "bug": "bug",
    "edge_case": "bug",
}


def issue_type(issue: dict, is_security: bool) -> str:
    "Map a finding to its Sonar-style issue type."""
    category = str((issue or {}).get("category") or "").strip().lower()
    if is_security or "security" in category:
        return "vulnerability"
    return _ISSUE_TYPE_BY_CATEGORY.get(category, "code_smell")


def is_security_hotspot(issue: dict) -> bool:
    """Security finding the verifier explicitly failed to CONFIRM.

    Sonar Security Hotspot equivalent: surfaced for human review rather than
    counted as a proven vulnerability. Findings never verified (verifier off
    or skipped) keep the benefit of the doubt and return False.
    """
    if not isinstance(issue, dict):
        return False
    header, content = _header_content(issue)
    try:
        cls = classify_issue_severity(header, content)
    except Exception:
        cls = None
    is_sec = bool(getattr(cls, "is_security", False)) or \
        "security" in str(issue.get("category") or "").lower()
    return issue_type(issue, is_sec) == "vulnerability" and _hotspot_verdict(issue)


def _hotspot_verdict(issue: dict) -> bool:
    """True when the verifier saw this security finding and did NOT confirm.

    Absent verification (verifier off/skipped) keeps the benefit of the
    doubt — the finding stays a vulnerability, not a hotspot.
    """
    verification = (issue or {}).get("verification")
    if not isinstance(verification, dict):
        return False
    return str(verification.get("verdict") or "").upper() != "CONFIRMED"

# Sonar-style operators; both symbolic and word forms accepted.
_OPS = {
    ">": lambda a, b: a > b, ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b, "<=": lambda a, b: a <= b,
    "=": lambda a, b: a == b, "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b, "lte": lambda a, b: a <= b,
    "eq": lambda a, b: a == b, "ne": lambda a, b: a != b,
}

# Finding category -> Sonar-style software quality. Unknown/absent maps to
# maintainability (the catch-all bucket, same as Sonar's code smells).
CATEGORY_QUALITY = {
    "security": "security",
    "bug": "reliability",
    "edge_case": "reliability",
    "performance": "maintainability",
    "accidental": "maintainability",
    "style": "maintainability",
    "docs": "maintainability",
    "other": "maintainability",
}

# Worst severity per quality -> A-E letter (Sonar rating grid):
# no findings=A, P3=B, P2=C, P1=D, P0=E.
_SEVERITY_RANK = {"P3": 1, "P2": 2, "P1": 3, "P0": 4}
_RATING_LETTERS = {0: "A", 1: "B", 2: "C", 3: "D", 4: "E"}

_MAX_CONDITIONS = 20
_MAX_CONDITION_VALUE = 1_000_000

# Built-in preset used when the gate is enabled but no conditions are
# configured: block on any P0 or a clearly degraded merge-readiness score.
DEFAULT_CONDITIONS = (
    {"metric": "p0_count", "op": ">", "value": 0},
    {"metric": "score", "op": "<", "value": 3.0},
)


def _header_content(issue: dict) -> tuple[str, str]:
    header = str(
        issue.get("issue_header") or issue.get("header")
        or issue.get("title") or "")
    content = str(
        issue.get("issue_content") or issue.get("body")
        or issue.get("description") or issue.get("content") or "")
    return header, content


def finding_metrics(issues: Iterable[Any] | None) -> dict:
    """Deterministic counts over surviving findings.

    Mirrors compute_review_score's iteration (same issue shapes, malformed
    entries skipped) so gate metrics always agree with recorded severities.
    """
    metrics = {
        "p0_count": 0, "p1_count": 0, "p2_count": 0, "p3_count": 0,
        "total_findings": 0, "security_count": 0,
        "bug_count": 0, "vulnerability_count": 0,
        "code_smell_count": 0, "hotspot_count": 0,
    }
    quality_rank = {"security": 0, "reliability": 0, "maintainability": 0}
    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        header, content = _header_content(issue)
        if not header and not content:
            continue
        try:
            cls = classify_issue_severity(header, content)
        except Exception:
            cls = None
        p_code = str(getattr(cls, "p_code", "") or "P2").upper()
        if p_code not in ("P0", "P1", "P2", "P3"):
            p_code = "P2"
        metrics[f"{p_code.lower()}_count"] += 1
        metrics["total_findings"] += 1
        is_security = bool(getattr(cls, "is_security", False)) or \
            "security" in str(issue.get("category") or "").lower()
        if is_security:
            metrics["security_count"] += 1
        # Sonar issue type + hotspot: a security finding the verifier
        # explicitly failed to CONFIRM is a Security Hotspot — surfaced for
        # human review rather than counted as a proven vulnerability.
        itype = issue_type(issue, is_security)
        metrics[f"{itype}_count"] += 1
        if itype == "vulnerability" and _hotspot_verdict(issue):
            metrics["hotspot_count"] += 1
        rank = _SEVERITY_RANK.get(p_code, 2)
        category = str(issue.get("category") or "").strip().lower()
        quality = CATEGORY_QUALITY.get(category, "maintainability")
        # Security findings count toward the security quality regardless of
        # the free-form category tag.
        if is_security:
            quality = "security"
        if rank > quality_rank[quality]:
            quality_rank[quality] = rank
    return {"metrics": metrics, "quality_rank": quality_rank}


def compute_ratings(issues: Iterable[Any] | None) -> dict[str, str]:
    """Sonar-style A-E rating per software quality from worst severity."""
    quality_rank = finding_metrics(issues)["quality_rank"]
    return {q: _RATING_LETTERS.get(r, "A")
            for q, r in quality_rank.items()}


def hotspot_findings(issues: Iterable[Any] | None,
                     limit: int = 10) -> list[dict]:
    """Compact ``{file, line, header}`` rows for Security Hotspot surfacing.

    Only findings ``is_security_hotspot`` accepts are listed; ``limit``
    caps the rendered section while ``hotspot_count`` in
    ``finding_metrics`` still reports the true total.
    """
    out: list[dict] = []
    for issue in issues or []:
        if not isinstance(issue, dict) or not is_security_hotspot(issue):
            continue
        header, _ = _header_content(issue)
        file = str(issue.get("relevant_file") or issue.get("file") or "")
        try:
            line = int(issue.get("start_line") or issue.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append({"file": file, "line": line, "header": header[:120]})
        if len(out) >= limit:
            break
    return out


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def sanitize_conditions(raw: Any) -> list[dict]:
    """Whitelist a qualityGate.conditions list; drops malformed entries."""
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:_MAX_CONDITIONS]:
        if not isinstance(item, dict):
            continue
        metric = str(item.get("metric") or "").strip().lower()
        op = str(item.get("op") or "").strip().lower()
        value = _num(item.get("value"))
        if metric not in CONDITION_METRICS or op not in _OPS or value is None:
            continue
        if abs(value) > _MAX_CONDITION_VALUE:
            continue
        out.append({"metric": metric, "op": op, "value": value})
    return out


def resolve_conditions(repo_gate: Any) -> list[dict]:
    """Effective condition list: repo block wins, else built-in preset."""
    if isinstance(repo_gate, dict):
        conditions = sanitize_conditions(repo_gate.get("conditions"))
        if conditions:
            return conditions
    return [dict(c) for c in DEFAULT_CONDITIONS]


def evaluate_gate(issues: Iterable[Any] | None, *, score: Any,
                  conditions: list[dict]) -> dict:
    """Evaluate conditions against finding metrics + merge-readiness score.

    Each condition is an error predicate (Sonar semantics): the gate fails
    when ANY condition evaluates true — e.g. ``p0_count > 0`` fails on any
    P0 finding, ``score < 3.0`` fails on a degraded score.
    """
    computed = finding_metrics(issues)
    metrics = dict(computed["metrics"])
    score_val = _num(score)
    if score_val is not None:
        metrics["score"] = score_val
    failed = []
    for cond in conditions or []:
        metric = cond.get("metric")
        actual = metrics.get(metric)
        if actual is None:
            continue  # metric unavailable (e.g. score) -> condition skipped
        op_fn = _OPS.get(str(cond.get("op") or "").lower())
        threshold = _num(cond.get("value"))
        if op_fn is None or threshold is None:
            continue
        # Sonar semantics: the condition IS the error predicate — the gate
        # fails when it evaluates true (e.g. p0_count > 0).
        if op_fn(float(actual), float(threshold)):
            failed.append({
                "metric": metric, "op": cond.get("op"),
                "value": cond.get("value"), "actual": actual,
            })
    status = "failed" if failed else "passed"
    return {"status": status, "failed": failed, "metrics": metrics}


def gate_enabled(repo_cfg: dict, settings_section: dict) -> bool:
    """Gate is on when the repo block enables it or global setting does.

    Repo ``qualityGate.enabled`` overrides the global flag in both
    directions (explicit false disables even when globally on).
    """
    if isinstance(repo_cfg, dict) and isinstance(repo_cfg.get("qualityGate"), dict):
        gate = repo_cfg["qualityGate"]
        if isinstance(gate.get("enabled"), bool):
            return gate["enabled"]
    return bool(settings_section.get("quality_gate_enabled"))


def should_skip_small(repo_cfg: dict, settings_section: dict,
                      num_hunks: int | None) -> bool:
    """Sonar fudge factor: skip gate evaluation for tiny diffs.

    ``qualityGate.ignoreSmallPrs.maxHunks`` (repo) or
    ``pr_reviewer.quality_gate_ignore_small_max_hunks`` (global, 0=off).
    """
    limit = 0
    if isinstance(repo_cfg, dict) and isinstance(repo_cfg.get("qualityGate"), dict):
        small = repo_cfg["qualityGate"].get("ignoreSmallPrs")
        if isinstance(small, dict):
            limit = int(_num(small.get("maxHunks")) or 0)
    if not limit:
        limit = int(_num(settings_section.get(
            "quality_gate_ignore_small_max_hunks")) or 0)
    return bool(limit and num_hunks is not None and num_hunks <= limit)


def describe_failure(gate: dict, max_items: int = 3) -> str:
    """One-line human summary of failed conditions for footers/status."""
    failed = (gate or {}).get("failed") or []
    parts = []
    for f in failed[:max_items]:
        parts.append(f"{f.get('metric')} {f.get('op')} {f.get('value')} "
                     f"(actual {f.get('actual')})")
    if len(failed) > max_items:
        parts.append(f"+{len(failed) - max_items} more")
    return "; ".join(parts)
