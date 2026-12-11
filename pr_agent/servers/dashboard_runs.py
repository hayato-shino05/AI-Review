"""Review-run store endpoints: /runs, /pr, plus sanitizers shared with
the analytics module. All state and helpers are read through the root
``dashboard`` namespace at call time so tests keep monkeypatching there."""

from __future__ import annotations

import json
import re
import time
from collections import Counter
from pathlib import Path

from fastapi.responses import JSONResponse, Response

from pr_agent.servers import dashboard as _dash

_RUNS_REL_PATH = Path("repo_memory") / "review_runs.jsonl"
_RUNS_TAIL_LINES = 500
_RUNS_TAIL_BYTES = 512 * 1024
_RUN_TEXT_FIELDS = ("ts", "repo", "pr", "level", "trigger", "command",
                    "outcome", "model", "error", "head_sha", "author",
                    "verdict", "gate_status")
_RUN_COUNT_FIELDS = ("findings_count", "p0_count", "p1_count", "p2_count",
                     "p3_count")
_RUN_TOKEN_FIELDS = ("prompt_tokens", "completion_tokens",
                     "cache_read_tokens", "cache_creation_tokens",
                     "total_tokens")
_FINDING_KEYS = ("severity", "file", "line", "title", "finding_id",
                 "content", "reasoning", "reproduction", "fix_prompt",
                 "category", "confidence", "end_line",
                 "suggestion")
_FINDING_MAX_ITEMS = 20
_FINDING_FIELD_MAX = 500
# Per-field caps mirror review_run_store's truncation bounds; everything is
# stringified on the way out, so these bound the serialized size.
_FINDING_FIELD_MAX_CHARS = {
    "content": 800,
    "reasoning": 400,
    "reproduction": 600,
    "fix_prompt": 600,
    "category": 40,
    "confidence": 40,
    "end_line": 20,
    "suggestion": 800,
}


def _runs_path() -> Path:
    return _dash._REPO_ROOT / _RUNS_REL_PATH


def _tail_lines(path: Path, max_lines: int) -> list[str]:
    """Return the last ``max_lines`` lines of ``path`` without loading it all."""
    try:
        size = path.stat().st_size
        offset = max(0, size - _dash._RUNS_TAIL_BYTES)
        with path.open("rb") as f:
            # The tail may begin mid-line; the first line is partial only when
            # the byte before the offset is not a newline (offset 0 is a boundary).
            partial_first = False
            if offset > 0:
                f.seek(offset - 1)
                partial_first = f.read(1) != b"\n"
            f.seek(offset)
            raw = f.read()
    except OSError:
        return []
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    # Drop the partial first line; keep it when the seek landed on a boundary.
    if partial_first and lines:
        lines = lines[1:]
    return lines[-max_lines:]


def _coerce_int(v):
    if isinstance(v, bool):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _coerce_float(v):
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _sanitize_findings(v) -> list:
    """Whitelist + bound the findings array before it leaves the API.

    The writer already caps at 20 items, but the jsonl file is local state and
    could be corrupted — re-validate shape and truncate string fields.
    """
    if not isinstance(v, list):
        return []
    out = []
    for item in v[:_FINDING_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        f = {}
        for k in _FINDING_KEYS:
            val = item.get(k)
            if val is None or isinstance(val, bool):
                continue
            if not isinstance(val, (str, int, float)):
                continue
            cap = _FINDING_FIELD_MAX_CHARS.get(k, _FINDING_FIELD_MAX)
            f[k] = str(val)[:cap]
        if f:
            out.append(f)
    return out


_TRIAGE_ITEM_KEYS = ("severity", "file", "title")
_TRIAGE_MAX_ITEMS = 10
_TRIAGE_FIELD_MAX = 300


def _sanitize_triage(v) -> dict | None:
    """Whitelist the compact triage payload stored on run records."""
    if not isinstance(v, dict):
        return None
    items = v.get("items")
    if not isinstance(items, list):
        return None
    out_items = []
    for item in items[:_TRIAGE_MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        it = {}
        for k in _TRIAGE_ITEM_KEYS:
            val = item.get(k)
            if val is None or isinstance(val, bool):
                continue
            if not isinstance(val, (str, int, float)):
                continue
            it[k] = str(val)[:_TRIAGE_FIELD_MAX]
        if it:
            out_items.append(it)
    count = _coerce_int(v.get("count"))
    return {"count": count if count is not None else len(out_items),
            "items": out_items}


def _sanitize_outdated(v) -> dict | None:
    """Whitelist the outdated-rate payload stored on run records."""
    if not isinstance(v, dict):
        return None
    rate = _coerce_float(v.get("rate"))
    resolved = _coerce_int(v.get("resolved"))
    total = _coerce_int(v.get("total"))
    if rate is None and resolved is None and total is None:
        return None
    return {"rate": rate, "resolved": resolved, "total": total}


def _normalize_run(d: dict) -> dict:
    rec = {k: d.get(k) for k in _RUN_TEXT_FIELDS}
    for k in _RUN_COUNT_FIELDS:
        rec[k] = _coerce_int(d.get(k))
    rec["duration_s"] = _coerce_float(d.get("duration_s"))
    rec["score"] = _coerce_float(d.get("score"))
    rec["cost_usd"] = _coerce_float(d.get("cost_usd"))
    for k in _RUN_TOKEN_FIELDS:
        rec[k] = _coerce_int(d.get(k))
    rec["findings"] = _sanitize_findings(d.get("findings"))
    rec["triage"] = _sanitize_triage(d.get("triage"))
    rec["outdated"] = _sanitize_outdated(d.get("outdated"))
    rec["stage_tokens"] = _sanitize_stage_tokens(d.get("stage_tokens"))
    rec["gate_failed_count"] = _coerce_int(d.get("gate_failed_count"))
    rec["ratings"] = _sanitize_ratings(d.get("ratings"))
    # Keep the documented field order stable for consumers.
    return {
        "ts": rec["ts"], "repo": rec["repo"], "pr": rec["pr"],
        "level": rec["level"], "trigger": rec["trigger"],
        "command": rec["command"], "outcome": rec["outcome"],
        "findings_count": rec["findings_count"], "p0_count": rec["p0_count"],
        "p1_count": rec["p1_count"], "p2_count": rec["p2_count"],
        "p3_count": rec["p3_count"],
        "duration_s": rec["duration_s"], "model": rec["model"],
        "error": rec["error"], "head_sha": rec["head_sha"],
        "author": rec["author"], "score": rec["score"],
        "verdict": rec["verdict"],
        "findings": rec["findings"], "triage": rec["triage"],
        "outdated": rec["outdated"],
        "prompt_tokens": rec["prompt_tokens"],
        "completion_tokens": rec["completion_tokens"],
        "cache_read_tokens": rec["cache_read_tokens"],
        "cache_creation_tokens": rec["cache_creation_tokens"],
        "total_tokens": rec["total_tokens"],
        "cost_usd": rec["cost_usd"],
        "stage_tokens": rec["stage_tokens"],
        "gate_status": rec["gate_status"],
        "gate_failed_count": rec["gate_failed_count"],
        "ratings": rec["ratings"],
    }


_STAGE_TOKEN_VALUE_KEYS = ("calls", "prompt_tokens", "completion_tokens",
                           "total_tokens", "cache_read_tokens",
                           "cache_creation_tokens")
_MAX_STAGE_TOKEN_STAGES = 32


_RATING_KEYS = ("security", "reliability", "maintainability")


def _sanitize_ratings(v) -> dict | None:
    """Whitelist the A-E quality ratings stored on run records."""
    if not isinstance(v, dict):
        return None
    out = {}
    for k in _RATING_KEYS:
        r = str(v.get(k) or "")[:1].upper()
        if r in {"A", "B", "C", "D", "E"}:
            out[k] = r
    return out or None


def _sanitize_stage_tokens(v) -> dict | None:
    """Whitelist the per-stage token map stored on run records."""
    if not isinstance(v, dict):
        return None
    out: dict[str, dict] = {}
    for stage, entry in v.items():
        if len(out) >= _MAX_STAGE_TOKEN_STAGES:
            break
        if not isinstance(entry, dict):
            continue
        name = str(stage or "other")[:64]
        bucket = {}
        for k in _STAGE_TOKEN_VALUE_KEYS:
            n = _coerce_int(entry.get(k))
            if n is not None:
                bucket[k] = n
        if bucket:
            out[name] = bucket
    return out or None


def _run_findings_summary(r: dict) -> dict | None:
    """Counts/severities/categories for ``?findings=summary`` list mode."""
    findings = r.get("findings")
    if not isinstance(findings, list) or not findings:
        return None
    by_sev: Counter = Counter()
    by_cat: Counter = Counter()
    for f in findings:
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity") or "").strip().upper()
        if sev:
            by_sev[sev] += 1
        cat = str(f.get("category") or "").strip().lower()
        if cat:
            by_cat[cat] += 1
    total = _coerce_int(r.get("findings_count"))
    return {"total": total if total is not None else len(findings),
            "by_severity": dict(by_sev),
            "by_category": dict(by_cat.most_common(8))}


def _parse_review_runs_tail() -> list[dict]:
    runs = []
    for line in _dash._tail_lines(_runs_path(), _RUNS_TAIL_LINES):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(d, dict):
            continue
        runs.append(_normalize_run(d))
    runs.reverse()  # file is append-ordered; surface newest first
    return runs


def _read_review_runs() -> list[dict]:
    """Parsed tail of review_runs.jsonl, newest first. Never raises.

    Memoized on the file's (size, mtime_ns): appends are picked up on the
    next request, so callers never see staler-than-one-stat data.
    """
    return _dash._file_cached(_runs_path(), "runs", _parse_review_runs_tail)


@_dash.router.get("/api/dashboard/runs")
async def review_runs(repo: str = "", pr: str = "", outcome: str = "",
                      limit: int = 100, findings: str = ""):
    limit = max(1, min(int(limit or 100), _RUNS_TAIL_LINES))
    key = ("runs", str(_runs_path()), repo, pr, outcome, limit, findings)
    hit = _dash._ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    runs = _dash._read_review_runs()
    if repo:
        want = repo.strip().lower()
        runs = [r for r in runs
                if str(r.get("repo") or "").lower() == want]
    if pr:
        want = pr.strip()
        runs = [r for r in runs if str(r.get("pr") or "") == want]
    if outcome:
        want = outcome.strip().lower()
        runs = [r for r in runs
                if str(r.get("outcome") or "").lower() == want]
    out = runs[:limit]
    if findings == "summary":
        out = [{**r, "findings": [],
                "findings_summary": _run_findings_summary(r)} for r in out]
    resp = JSONResponse(out)
    _dash._ttl_set(key, resp.body)
    return resp


# ---------------------------------------------------------------------------
# PR detail (Cubic/Greptile-style): GitHub PR metadata + per-file patches plus
# the latest review run's findings for the same repo+pr. The GitHub fetch
# fails soft — any API/credential error still returns 200 with meta=None so
# the UI degrades to the findings-only view. Tokens are never logged.
# ---------------------------------------------------------------------------

_PR_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_PR_DETAIL_FILES_MAX = 100
_PR_DETAIL_PATCH_BUDGET = 150_000
_PR_DETAIL_TTL_S = 60.0
# GitHub caps compare files at 300 with no pagination — a full page means the
# touched set may be incomplete, so the scope verdict is inconclusive.
_PR_STALE_FILES_MAX = 300


def _norm_repo_path(p) -> str:
    p = str(p or "")
    return p[2:] if p.startswith("./") else p


def _stale_scope(repo: str, run_sha: str, head_sha: str, finding_files: set) -> dict:
    """Classify whether commits since the artifact's run touched finding files.

    Returns {"scope": "findings"|"none"|"unknown", ...}; "unknown" covers API
    failures and the 300-file compare cap — callers should treat it as stale.
    """
    try:
        compare = _dash._github_client().get_repo(repo).compare(run_sha, head_sha)
        files = list(compare.files)
        if len(files) >= _PR_STALE_FILES_MAX:
            return {"scope": "unknown"}
        touched = set()
        for f in files:
            for attr in ("filename", "previous_filename"):
                name = getattr(f, attr, None)
                if name:
                    touched.add(_norm_repo_path(name))
        overlap = sorted(touched & {_norm_repo_path(x) for x in finding_files})
        return {"scope": "findings" if overlap else "none",
                "overlap": overlap, "touched": len(touched)}
    except Exception:
        return {"scope": "unknown"}


def _github_client():
    """Build an authenticated PyGithub client from the configured credentials.

    Prefers the GitHub App installation token (app_id + private_key +
    installation_id) and falls back to ``github.user_token``. Raises when no
    usable credential is configured.
    """
    from github import Auth, Github
    from pr_agent.config_loader import get_settings

    gh = get_settings().github
    app_id = getattr(gh, "app_id", None)
    private_key = getattr(gh, "private_key", None)
    installation_id = getattr(gh, "installation_id", None)
    if app_id and private_key and installation_id:
        auth = Auth.AppInstallationAuth(
            Auth.AppAuth(app_id=str(app_id), private_key=private_key),
            installation_id=int(installation_id),
        )
    else:
        token = getattr(gh, "user_token", None)
        if not token:
            raise ValueError("no GitHub credentials configured")
        auth = Auth.Token(token)
    return Github(auth=auth)


def _cap_file_patches(files: list) -> list:
    """Attach capped ``patch`` text to raw file entries.

    Patches are included while the accumulated patch text stays under
    ``_PR_DETAIL_PATCH_BUDGET`` chars; the first file that would overflow —
    and every file after it — gets ``patch=""`` and
    ``patch_truncated=True``. Filename/status/stats are always kept.
    """
    out = []
    budget = _dash._PR_DETAIL_PATCH_BUDGET
    exhausted = False
    for f in files:
        patch = str(getattr(f, "patch", None) or "")
        entry = {
            "filename": getattr(f, "filename", "") or "",
            "status": getattr(f, "status", "") or "",
            "additions": getattr(f, "additions", 0) or 0,
            "deletions": getattr(f, "deletions", 0) or 0,
            "patch": "",
            "patch_truncated": False,
        }
        if not exhausted and patch and len(patch) <= budget:
            entry["patch"] = patch
            budget -= len(patch)
        elif patch:
            exhausted = True
            entry["patch_truncated"] = True
        out.append(entry)
    return out


def _fetch_pr_detail(repo: str, pr_number: int):
    """Return ``(meta, files)`` for a pull request; raises on API errors."""
    client = _github_client()
    pull = client.get_repo(repo).get_pull(pr_number)
    user = getattr(pull, "user", None)
    base = getattr(pull, "base", None)
    head = getattr(pull, "head", None)
    meta = {
        "title": getattr(pull, "title", None),
        "state": getattr(pull, "state", None),
        "user": getattr(user, "login", None),
        "additions": getattr(pull, "additions", None),
        "deletions": getattr(pull, "deletions", None),
        "changed_files": getattr(pull, "changed_files", None),
        "html_url": getattr(pull, "html_url", None),
        "base_ref": getattr(base, "ref", None),
        "head_ref": getattr(head, "ref", None),
        "head_sha": getattr(head, "sha", None),
    }
    # PaginatedList slicing fetches only the pages needed for the cap.
    files = _cap_file_patches(pull.get_files()[:_PR_DETAIL_FILES_MAX])
    return meta, files


def _latest_pr_success_runs(repo: str, pr: str) -> list:
    """Successful run records for repo+pr, newest first."""
    want_repo = repo.lower()
    matched = [
        r for r in _dash._read_review_runs()
        if str(r.get("repo") or "").lower() == want_repo
        and str(r.get("pr") or "") == pr
        and _run_is_success(r)
    ]
    return matched


@_dash.router.get("/api/dashboard/pr")
async def pr_detail(repo: str = "", pr: str = "", patches: str = ""):
    repo = (repo or "").strip()
    pr = (pr or "").strip()
    if not _PR_REPO_RE.match(repo) or not pr.isdigit():
        return JSONResponse({"error": "repo must be 'owner/name' and pr a number"},
                            status_code=400)
    key = ("pr-detail", repo.lower(), pr, patches)
    hit = _dash._ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    successes = _latest_pr_success_runs(repo, pr)
    findings = []
    for r in successes:
        f = r.get("findings")
        if isinstance(f, list) and f:
            findings = f
            break
    else:
        if successes:
            f = successes[0].get("findings")
            findings = f if isinstance(f, list) else []
    score = None
    run_sha = None
    if successes:
        s = successes[0].get("score")
        score = s if isinstance(s, (int, float)) and not isinstance(s, bool) else None
        run_sha = successes[0].get("head_sha") or None
    try:
        meta, files = _dash._fetch_pr_detail(repo, int(pr))
        error = None
    except Exception as e:
        meta, files = None, []
        error = f"{type(e).__name__}: {e}"
    if patches == "summary" and files:
        files = [{k: f.get(k) for k in
                  ("filename", "status", "additions", "deletions")}
                 for f in files]
    stale = None
    head_sha = (meta or {}).get("head_sha")
    if head_sha and run_sha and str(run_sha) != str(head_sha):
        ffiles = {f.get("file") for f in findings
                  if isinstance(f, dict) and f.get("file")}
        stale = _stale_scope(repo, str(run_sha), str(head_sha), ffiles)
    resp = JSONResponse({
        "meta": meta,
        "files": files,
        "findings": findings,
        "score": score,
        "stale": stale,
        "error": error,
        "time": time.time(),
    })
    _dash._ttl_set(key, resp.body, ttl_s=_PR_DETAIL_TTL_S)
    return resp


def _run_is_success(r: dict) -> bool:
    return str(r.get("outcome") or "").strip().lower() == "success"
