#!/usr/bin/env python3
"""Bridge between the Node eval engine (evals/runner.js cli adapter) and the
real AI-Review pipeline.

Usage:
    venv/bin/python evals/case_runner.py --case <CASE_ID>

Reads the case's unified diff from evals/corpus/review_cases.json (or
extra_cases.json for adversarial additions), writes it to a temp file, runs
the production review pipeline exactly like evals/runner.py
(``pr_agent/cli.py --diff-file=... --json-output=... review --json-output``
via the plain-diff provider), then prints ONE clean JSON object on stdout:

    {"case": ..., "findings": [{path, line, severity, summary}],
     "finding_count": n, "max_severity": "...", "summary": "...",
     "tokens": <total_tokens|null>, "cost_usd": <usd|null>,
     "model": <model|null>, "latency_ms": ..., "error": null}

Exit code is ALWAYS 0: a pipeline failure is reported via the "error" field so
the eval case records the actual output instead of a spawn error. All loguru /
logging noise is stripped; stdout carries only the JSON payload.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals import runner as eval_runner  # noqa: E402  (reuses _run_pipeline_review)

CORPUS_PATH = eval_runner.DEFAULT_CORPUS_PATH
EXTRA_CASES_PATH = BASE_DIR / "cases" / "extra_cases.json"
DIMENSION_CASES_PATH = BASE_DIR / "cases" / "dimension_cases.json"

# Severity ranking for the "max_severity" rollup. The review schema carries no
# formal enum; issues may embed [BLOCKING]/[IMPORTANT]/[NIT]/[QUESTION] badges
# or a free-form "severity" field (P0..P3). Highest rank wins.
_SEVERITY_RANK = {
    "blocking": 5, "p0": 5, "critical": 5,
    "important": 4, "p1": 4, "high": 4,
    "p2": 3, "medium": 3,
    "p3": 2, "nit": 2, "low": 2,
    "question": 1,
    "none": 0, "": 0,
}
_BADGE_RE_ORDER = ["blocking", "important", "nit", "question"]


def _load_cases() -> dict:
    cases: dict = {}
    for path in (CORPUS_PATH, EXTRA_CASES_PATH, DIMENSION_CASES_PATH):
        if not path.exists():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for case in data.get("cases", []):
            cases[case["id"]] = case
    return cases


def _extract_severity(issue: dict) -> str:
    raw = issue.get("severity")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    text = f"{issue.get('issue_header', '')}\n{issue.get('issue_content', '')}"
    lowered = text.lower()
    for badge in _BADGE_RE_ORDER:
        if f"[{badge}]" in lowered:
            return badge.upper()
    # Formatted findings embed severity as <img alt="P1"> or [P2] markers.
    m = re.search(r'alt="(P[0-3])"|\[(P[0-3])\]|\b(P[0-3])\b', text)
    if m:
        return next(g for g in m.groups() if g)
    return "P2"


def _severity_rank(severity: str) -> int:
    return _SEVERITY_RANK.get(str(severity).strip().lower(), 3)


def _build_payload(case_id: str, case: dict | None, result: dict | None) -> dict:
    payload = {
        "case": case_id,
        "language": (case or {}).get("language"),
        "severity_expected": (case or {}).get("severity"),
        "findings": [],
        "finding_count": 0,
        "max_severity": "none",
        "summary": "",
        "tokens": None,
        "cost_usd": None,
        "model": None,
        "latency_ms": None,
        "error": None,
    }
    if result is None:
        payload["error"] = "case not found in corpus or extra_cases.json"
        return payload

    payload["latency_ms"] = int(round((result.get("duration") or 0.0) * 1000))
    payload["error"] = result.get("error")

    structured = result.get("structured")
    review = None
    usage = {}
    if isinstance(structured, dict):
        review = structured.get("review", structured)
        u = structured.get("usage")
        if isinstance(u, dict):
            usage = u
    # Token/cost/model the pipeline reported for this case (run-details
    # footer + --json-output usage block); null when the provider reported none.
    total = usage.get("total_tokens")
    if isinstance(total, bool) or not isinstance(total, (int, float)):
        try:
            total = int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            total = 0
    payload["tokens"] = int(total) or None
    payload["cost_usd"] = result.get("cost_usd")
    payload["model"] = result.get("model")
    issues = review.get("key_issues_to_review") if isinstance(review, dict) else None
    findings = []
    if isinstance(issues, list):
        for issue in issues:
            if not isinstance(issue, dict):
                continue
            severity = _extract_severity(issue)
            entry = {
                "path": str(issue.get("relevant_file") or "").strip(),
                "line": issue.get("start_line"),
                "severity": severity,
                "summary": str(issue.get("issue_header") or "")[:200],
                "detail": str(issue.get("issue_content") or "")[:1500],
            }
            # Opt-in pre-existing tier / verifier metadata: pass through when present.
            for key in ("confidence", "origin", "verification"):
                if issue.get(key) is not None:
                    entry[key] = issue[key]
            findings.append(entry)
    payload["findings"] = findings
    payload["finding_count"] = len(findings)
    if findings:
        payload["max_severity"] = max(findings, key=lambda f: _severity_rank(f["severity"]))["severity"]

    summary_parts = []
    if isinstance(review, dict):
        for key in ("review_summary", "summary", "score", "security_concerns", "relevant_tests"):
            value = review.get(key)
            if value not in (None, "", "No"):
                summary_parts.append(f"{key}: {value}")
    if result.get("stdout_markdown"):
        summary_parts.append(result["stdout_markdown"][:800])
    if result.get("error"):
        summary_parts.append(f"error: {result['error']}")
        tail = (result.get("stderr_tail") or "").strip()
        if tail:
            summary_parts.append(f"stderr_tail: {tail[-400:]}")
    payload["summary"] = "\n".join(summary_parts)[:2000]
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one AI-Review eval case through the real pipeline")
    parser.add_argument("--case", required=True, dest="case_id", help="case id from review_cases.json / extra_cases.json")
    args = parser.parse_args()

    cases = _load_cases()
    case = cases.get(args.case_id)
    if case is None:
        payload = _build_payload(args.case_id, None, None)
        print(json.dumps(payload, ensure_ascii=False))
        return 0

    with tempfile.TemporaryDirectory(prefix="ai-review-eval-") as work_dir:
        result = eval_runner._run_pipeline_review(case, Path(work_dir))

    payload = _build_payload(args.case_id, case, result)
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
