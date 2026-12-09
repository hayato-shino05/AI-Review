"""Chạy Daily Eval cho AI-Review trên VPS test.

Mỗi case trong corpus là một unified diff tổng hợp. Eval chạy review THẬT qua
pipeline production: `pr_agent/cli.py --diff-file ... --json-output ... review`
với git provider `plain-diff` (pr_agent/git_providers/plain_diff_provider.py).

Các lớp THẬT được exercise:
  - Prompt construction: pr_agent/settings/pr_reviewer_prompts.toml +
    skills_loader.get_skills_context + pr_reviewer.extra_instructions từ
    .secrets.toml (assembly tại pr_agent/tools/pr_reviewer.py:256-296).
  - Token budget / diff prep / file filters: pr_agent/algo/pr_processing.py
    get_pr_diff (gọi từ PRReviewer._prepare_prediction, pr_reviewer.py:1011).
  - LLM call: LiteLLMAIHandler (pr_agent/algo/ai_handlers/litellm_ai_handler.py)
    -> gateway OpenAI-compatible trong .secrets.toml [openai].
  - Output parsing: load_yaml + YAML repair + PRReview schema
    (pr_reviewer.py:_load_valid_review_yaml/_validate_review_schema).
  - Post-filters & rendering: review_upgrade, convert_to_markdown_v2,
    publish qua PlainDiffGitProvider.publish_comment -> stdout.

Lớp GIẢ LẬP DUY NHẤT: "PR" là diff tổng hợp (không có hosting platform,
không post/comment lên GitHub). Mọi thứ khác là code production nguyên bản.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import judge as judge_module
    from .alert import comment_or_create_issue
except ImportError:  # cho phép chạy trực tiếp: python3 evals/runner.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from evals import judge as judge_module
    from evals.alert import comment_or_create_issue

BASE_DIR = Path(__file__).resolve().parent
REPO_ROOT = BASE_DIR.parent
DEFAULT_CORPUS_PATH = BASE_DIR / "corpus" / "review_cases.json"
HISTORY_DIR = BASE_DIR / "history"
BASELINE_PATH = BASE_DIR / "baseline.json"
PR_AGENT_CLI = REPO_ROOT / "pr_agent" / "cli.py"

# Named corpora selectable via `--corpus <name>` (a filesystem path also works).
CORPUS_ALIASES = {
    "default": DEFAULT_CORPUS_PATH,
    "hard": BASE_DIR / "corpus" / "review_cases_hard.json",
    "dimension": BASE_DIR / "cases" / "dimension_cases.json",
    "extra": BASE_DIR / "cases" / "extra_cases.json",
}

# Filename -> canonical corpus key, used both for --corpus resolution and for
# matching legacy history files that predate the top-level "corpus" field
# (their corpus identity lives in config.corpus as a path).
_CORPUS_KEY_BY_FILENAME = {
    "review_cases.json": "default",
    "review_cases_hard.json": "hard",
    "dimension_cases.json": "dimension",
    "extra_cases.json": "extra",
}


def _corpus_key_for_path(path) -> str:
    name = Path(str(path)).name
    return _CORPUS_KEY_BY_FILENAME.get(name, Path(str(path)).stem)


def _resolve_corpus(arg: str) -> tuple[Path, str]:
    """Resolve --corpus value (alias name or path) -> (path, corpus_key)."""
    key = str(arg).strip()
    if key in CORPUS_ALIASES:
        return CORPUS_ALIASES[key], key
    p = Path(key)
    if not p.is_absolute():
        cwd_candidate = Path.cwd() / p
        p = cwd_candidate if cwd_candidate.exists() else REPO_ROOT / p
    return p, _corpus_key_for_path(p)

# Một case = 1 lần review thật (1+ LLM call). Timeout đủ rộng cho fallback chain
# trong .secrets.toml [config].fallback_models khi gateway rate-limit.
# Ensemble runs (SHINO_REVIEW_PASSES>1) make N sequential LLM calls inside one
# case, so the per-case timeout must scale; override via env when retesting.
CASE_TIMEOUT_SECONDS = int(os.environ.get("EVAL_CASE_TIMEOUT_SECONDS", "480"))

RECALL_THRESHOLD = 0.90
FP_THRESHOLD = 0
SCORE_THRESHOLD = 3.8

# Corpus difficulty tiers. Cases without a "tier" field default to "standard";
# --tier filters the corpus before the run and the summary reports per-tier
# pass rates under "tier_stats".
CASE_TIERS = ("smoke", "standard", "hard")
DEFAULT_TIER = "standard"


def _case_tier(case: dict) -> str:
    tier = str((case or {}).get("tier") or "").strip().lower()
    return tier if tier in CASE_TIERS else DEFAULT_TIER


def _normalize_tier(tier: str | None) -> str | None:
    if tier is None:
        return None
    t = str(tier).strip().lower()
    return t if t in CASE_TIERS else None

# --- Baseline regression gate (--check-baseline / --update-baseline) ---
# metric -> (direction, default tolerance). "min" metrics must not drop below
# baseline - tolerance; "max" metrics must not rise above baseline + tolerance.
# Values/tolerances live in baseline.json["metrics"]; tolerances there override
# these defaults. Metrics absent or None in a run (e.g. --no-llm) are skipped.
GATE_METRICS = {
    "recall_rate": ("min", 0.05),          # P1 recall; drop > 0.05 fails
    "average_judge_score": ("min", 0.30),  # mean judge overall; drop > 0.3 fails
    "false_positives": ("max", 0),         # clean-case false alarms; any increase fails
    "total_p1": ("min", 0),                # corpus P1 coverage must not shrink
    "avg_tokens_per_case": ("max", 3000),  # token-cost regression guard
}

# Loguru ghi log ra stdout cùng stdout review; strip ANSI + dòng log
# "YYYY-MM-DD HH:MM:SS.mmm | LEVEL | module:func:line - msg" để còn markdown.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_LOG_LINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+ \|")


def _git_head() -> str | None:
    """Short SHA of the repo under test; None when git is unavailable."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = (proc.stdout or "").strip()
    return sha or None


# Run-details footer emitted when the pipeline is invoked with
# --config.output_run_details/--config.output_run_cost (see _run_pipeline_review).
_RUN_DETAILS_MODEL_RE = re.compile(r"^- Models?:\s*(.+?)\s*$", re.MULTILINE)
_RUN_DETAILS_COST_RE = re.compile(
    r"Estimated API cost:\s*(?:<\s*)?\$?(\d+(?:\.\d+)?)", re.MULTILINE
)
# Additional footer lines emitted by show_run_details (run_output.py):
#   "- Tokens: 12,340 in / 1,205 out / 13,545 total"
#   "- AI calls: 3"
#   "- Time cost: 12.3s"
_RUN_DETAILS_TOKENS_RE = re.compile(r"^- Tokens:\s*(.+?)\s*$", re.MULTILINE)
_RUN_DETAILS_TOKEN_PART_RE = re.compile(r"([\d,]+)\s*(in|out|total)")
_RUN_DETAILS_AI_CALLS_RE = re.compile(r"^- AI calls:\s*(\d+)\s*$", re.MULTILINE)
_RUN_DETAILS_TIME_RE = re.compile(r"^- Time cost:\s*([\d.]+)s", re.MULTILINE)


def _parse_run_details(text: str) -> dict:
    """Extract model, token totals, AI-call count, time cost and estimated
    cost from the run-details markdown footer.

    ``<$$0.01`` (unpriced/rounded-to-zero cost) records the displayed 0.01 —
    an upper bound, not an exact figure. Token/AI-call/time keys are absent
    when the footer was not emitted or the provider reported no usage.
    Returns {} keys absent when the footer was not emitted (e.g. older
    pipeline or flag disabled).
    """
    out: dict = {}
    if not text:
        return out
    m = _RUN_DETAILS_MODEL_RE.search(text)
    if m:
        raw = m.group(1).strip()
        # "- Models: a, b (includes fallback)" / "- Model: x (fallback)"
        out["model"] = re.sub(r"\s*\((?:includes fallback|fallback)\)\s*$", "", raw).strip() or None
    c = _RUN_DETAILS_COST_RE.search(text)
    if c:
        try:
            out["cost_usd"] = float(c.group(1))
        except ValueError:
            pass
    t = _RUN_DETAILS_TOKENS_RE.search(text)
    if t:
        tokens = {}
        for value, label in _RUN_DETAILS_TOKEN_PART_RE.findall(t.group(1)):
            try:
                tokens[{"in": "prompt_tokens", "out": "completion_tokens",
                        "total": "total_tokens"}[label]] = int(value.replace(",", ""))
            except ValueError:
                pass
        if tokens:
            out["tokens"] = tokens
    calls = _RUN_DETAILS_AI_CALLS_RE.search(text)
    if calls:
        out["ai_calls"] = int(calls.group(1))
    tm = _RUN_DETAILS_TIME_RE.search(text)
    if tm:
        try:
            out["time_cost_seconds"] = float(tm.group(1))
        except ValueError:
            pass
    return out


# --- Per-stage token breakdown ---------------------------------------------
# pr_agent's --json-output currently exposes only AGGREGATE usage
# (pr_reviewer.py writes structured_data["usage"] = {prompt, completion,
# total} summed over every AI call) and the run-details footer prints the
# same totals plus an "AI calls" count — no per-call/per-stage records.
# _extract_stage_tokens is the parsing side of result["stage_tokens"]: it
# recognises a breakdown if a future/alternate pipeline emits one, and
# returns {} (never fabricated zeros) when none is present.

_STAGE_NAME_KEYS = ("stage", "name", "stage_name", "call", "label")
_STAGE_TOKEN_KEYS = {
    "prompt_tokens": ("prompt_tokens", "input_tokens", "prompt"),
    "completion_tokens": ("completion_tokens", "output_tokens", "completion"),
    "total_tokens": ("total_tokens", "tokens"),
}
_STAGE_CONTAINER_KEYS = ("stage_tokens", "stage_usage", "stages", "ai_calls", "calls")


def _stage_token_entry(record: dict) -> dict | None:
    """Normalise one per-stage record to {prompt, completion, total} tokens."""
    if not isinstance(record, dict):
        return None
    entry = {}
    for canonical, aliases in _STAGE_TOKEN_KEYS.items():
        for key in aliases:
            value = record.get(key)
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                entry[canonical] = int(value)
                break
            if isinstance(value, dict):  # nested usage object
                inner = value.get(canonical) or value.get(key)
                if isinstance(inner, (int, float)) and not isinstance(inner, bool):
                    entry[canonical] = int(inner)
                    break
    if not entry:
        return None
    if "total_tokens" not in entry:
        entry["total_tokens"] = entry.get("prompt_tokens", 0) + entry.get(
            "completion_tokens", 0)
    return entry


def _extract_stage_tokens(structured) -> dict:
    """Per-stage token breakdown from the pipeline's --json-output payload.

    Accepts either a mapping ``{stage_name: {tokens...}|number}`` or a list
    of records carrying a stage name plus token counts, under any of
    ``stage_tokens``/``stage_usage``/``stages``/``ai_calls``/``calls``.
    Returns {} when the payload has no breakdown — an empty dict means
    "not reported", NOT "zero tokens spent".
    """
    if not isinstance(structured, dict):
        return {}
    for key in _STAGE_CONTAINER_KEYS:
        container = structured.get(key)
        if isinstance(container, dict):
            out = {}
            for stage, value in container.items():
                if isinstance(value, dict):
                    entry = _stage_token_entry(value)
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    entry = {"total_tokens": int(value)}
                else:
                    entry = None
                if entry is not None:
                    out[str(stage)] = entry
            if out:
                return out
        elif isinstance(container, list):
            out = {}
            for record in container:
                if not isinstance(record, dict):
                    continue
                entry = _stage_token_entry(record)
                if entry is None:
                    continue
                stage = next(
                    (str(record[k]) for k in _STAGE_NAME_KEYS if record.get(k)),
                    f"call_{len(out) + 1}",
                )
                out[stage] = entry
            if out:
                return out
    return {}


def _extract_quality(structured) -> dict:
    """Quality-gate verdict, A-E ratings and hotspot count from the
    pipeline's --json-output payload (``quality_gate`` /
    ``quality_ratings`` / ``security_hotspots`` written by
    ``_structured_review_snapshot``). {} when absent — the gate is opt-in
    and older payloads simply do not carry the keys.
    """
    if not isinstance(structured, dict):
        return {}
    out = {}
    gate = structured.get("quality_gate")
    if isinstance(gate, dict):
        status = str(gate.get("status") or "").strip().lower()
        if status in ("passed", "failed", "skipped"):
            out["gate_status"] = status
            failed = gate.get("failed")
            if isinstance(failed, list):
                out["gate_failed"] = len(failed)
    ratings = structured.get("quality_ratings")
    if isinstance(ratings, dict):
        clean = {
            q: str(ratings[q])[:1].upper()
            for q in ("security", "reliability", "maintainability")
            if str(ratings.get(q) or "")[:1].upper()
            in {"A", "B", "C", "D", "E"}
        }
        if clean:
            out["ratings"] = clean
    hotspots = structured.get("security_hotspots")
    if isinstance(hotspots, int) and not isinstance(hotspots, bool) \
            and hotspots > 0:
        out["security_hotspots"] = hotspots
    return out


def _config_snapshot(corpus_path: Path, total_cases: int, *, dry_run: bool, no_llm: bool,
                     model: str | None = None, tier: str | None = None,
                     workers: int = 1) -> dict:
    """Arm/config metadata recorded in every history file so runs stay
    comparable across corpus/model/verifier changes. Consumers (dashboard
    _eval_summary, alert.py) only read named top-level fields, so this extra
    section is backward compatible."""
    snap = {
        "corpus": str(corpus_path),
        "corpus_cases": total_cases,
        "dry_run": dry_run,
        "no_llm": no_llm,
        "case_timeout_seconds": CASE_TIMEOUT_SECONDS,
        "recall_threshold": RECALL_THRESHOLD,
        "fp_threshold": FP_THRESHOLD,
        "score_threshold": SCORE_THRESHOLD,
        "judge_model": getattr(judge_module, "PRIMARY_MODEL", None),
        "git_commit": _git_head(),
    }
    if model:
        snap["model"] = model
    if tier:
        snap["tier"] = tier
    if workers and workers > 1:
        snap["workers"] = workers
    # Ensemble/verifier passes are env-driven; record when set.
    for env_key in ("SHINO_REVIEW_PASSES", "EVAL_CASE_TIMEOUT_SECONDS"):
        val = os.environ.get(env_key)
        if val:
            snap[env_key.lower()] = val
    return snap


def _load_cases(corpus_path: Path = DEFAULT_CORPUS_PATH) -> list[dict]:
    with open(corpus_path, "r", encoding="utf-8") as fh:
        return json.load(fh)["cases"]


def _corpus_key_from_summary(data: dict) -> str | None:
    """Corpus key of a history file: prefer the top-level "corpus" field,
    fall back to deriving it from config.corpus for legacy files."""
    key = data.get("corpus")
    if isinstance(key, str) and key:
        return key
    cfg = data.get("config")
    if isinstance(cfg, dict) and cfg.get("corpus"):
        return _corpus_key_for_path(cfg["corpus"])
    return None


def _prior_verdicts(
    corpus_key: str,
    history_dir: Path = HISTORY_DIR,
) -> dict:
    """{case_id: verdict} from the most recent prior run of the same corpus.

    Only the single newest matching eval-*.json is consulted; filenames are
    UTC-timestamped so name order == chronological order. Returns {} when no
    prior run exists or none match the corpus.
    """
    try:
        candidates = sorted(history_dir.glob("eval-*.json"), reverse=True)
    except OSError:
        return {}
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        if _corpus_key_from_summary(data) != corpus_key:
            continue
        return {
            r.get("case_id"): r.get("verdict")
            for r in data.get("results") or []
            if isinstance(r, dict)
        }
    return {}


def _flaky_verdict_changes(
    current_results: list[dict],
    corpus_key: str,
    history_dir: Path = HISTORY_DIR,
) -> dict:
    """{case_id: {"prior": verdict, "current": verdict}} for verdict flips.

    A case is flaky when its verdict differs from the newest prior same-corpus
    run in EITHER direction (PASS->FAIL regression or FAIL->PASS recovery —
    both indicate run-to-run nondeterminism worth surfacing). Cases absent
    from the prior run, or whose verdict is missing/unrecognized, are not
    flagged. Deterministic by construction: single prior run, exact verdict
    comparison, no score thresholds.
    """
    prior = _prior_verdicts(corpus_key, history_dir)
    if not prior:
        return {}
    changes = {}
    for r in current_results:
        if not isinstance(r, dict):
            continue
        cid = r.get("case_id")
        old = prior.get(cid)
        new = r.get("verdict")
        if cid and old in ("PASS", "FAIL") and new in ("PASS", "FAIL") and old != new:
            changes[cid] = {"prior": old, "current": new}
    return changes


def _detect_flaky(
    current_results: list[dict],
    corpus_key: str,
    history_dir: Path = HISTORY_DIR,
) -> list[str]:
    """Case ids whose verdict flipped vs the most recent prior same-corpus run."""
    changes = _flaky_verdict_changes(current_results, corpus_key, history_dir)
    return [
        r["case_id"]
        for r in current_results
        if isinstance(r, dict) and r.get("case_id") in changes
    ]


def _strip_logs(text: str) -> str:
    """Bỏ ANSI escape và các dòng log, giữ lại markdown review được publish."""
    lines = []
    for line in _ANSI_RE.sub("", text).splitlines():
        if _LOG_LINE_RE.match(line.strip()):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _run_pipeline_review(case: dict, work_dir: Path, model: str | None = None) -> dict:
    """Chạy review THẬT qua pr_agent plain-diff provider cho 1 case.

    Trả về dict gồm review_output (text đưa cho judge), structured (parsed
    review JSON), stdout_markdown, stderr_tail, duration, error, cùng
    model/cost_usd trích từ run-details footer khi pipeline emit.

    ``model`` overrides config.model for this case only (model-comparison
    runs); the pipeline's own fallback chain still applies on failure.
    """
    case_id = case["id"]
    diff_path = work_dir / f"{case_id}.diff"
    json_path = work_dir / f"{case_id}.review.json"
    diff_path.write_text(case["diff"], encoding="utf-8")

    env = os.environ.copy()
    # Bắt buộc: site-packages có bản pr_agent cũ; PYTHONPATH repo root để
    # `import pr_agent` resolve về code production trong repo (rust_accel,
    # shino_context_enricher, review_upgrade, settings/.secrets.toml...).
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")

    cmd = [
        sys.executable,
        str(PR_AGENT_CLI),
        f"--diff-file={diff_path}",
        f"--json-output={json_path}",
        "review",
        # Opt-in run-details footer: model actually used + estimated cost,
        # parsed back out of stdout_markdown by _parse_run_details.
        "--config.output_run_details=true",
        "--config.output_run_cost=true",
    ]
    if model:
        cmd.append(f"--config.model={model}")
    start = time.perf_counter()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=CASE_TIMEOUT_SECONDS,
            env=env,
            cwd=str(REPO_ROOT),
        )
    except subprocess.TimeoutExpired:
        return {
            "review_output": "",
            "structured": None,
            "stdout_markdown": "",
            "stderr_tail": f"pipeline timeout after {CASE_TIMEOUT_SECONDS}s",
            "duration": round(time.perf_counter() - start, 3),
            "error": f"subprocess timeout ({CASE_TIMEOUT_SECONDS}s)",
            "model": None,
            "cost_usd": None,
            "run_details": {},
            "stage_tokens": {},
            "quality": {},
        }
    duration = round(time.perf_counter() - start, 3)

    stdout_md = _strip_logs(proc.stdout or "")
    stderr_tail = (proc.stderr or "")[-2000:]

    structured = None
    if json_path.exists():
        try:
            structured = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            stderr_tail += f"\n[eval] failed to parse {json_path.name}: {exc}"

    parts = []
    if stdout_md:
        parts.append(stdout_md)
    review_payload = None
    if isinstance(structured, dict):
        review_payload = structured.get("review", structured)
    if review_payload is not None:
        parts.append(
            "```json\n"
            + json.dumps(review_payload, ensure_ascii=False, indent=2)
            + "\n```"
        )
    review_output = "\n\n".join(parts)

    error = None
    if proc.returncode != 0:
        error = f"cli exit code {proc.returncode}"
    elif structured is None and not review_output:
        error = "pipeline produced no review output and no structured JSON"

    run_details = _parse_run_details(stdout_md)
    return {
        "review_output": review_output,
        "structured": structured,
        "stdout_markdown": stdout_md,
        "stderr_tail": stderr_tail,
        "duration": duration,
        "error": error,
        # Model/cost the pipeline reports for THIS run (post-fallback), which
        # can differ from the requested `model` when the fallback chain fired.
        "model": run_details.get("model") or model,
        "cost_usd": run_details.get("cost_usd"),
        # Full parsed run-details footer (tokens totals, ai_calls, time cost)
        # for consumers that want more than model/cost.
        "run_details": run_details,
        # Per-stage token breakdown; {} until pr_agent emits per-call records
        # (today only aggregate `usage` exists — see _extract_stage_tokens).
        "stage_tokens": _extract_stage_tokens(structured),
        # Quality gate verdict / ratings / hotspots (opt-in feature).
        "quality": _extract_quality(structured),
    }


def _extract_first_json(text: str):
    """json.loads khoan dung: bỏ whitespace đầu và mọi dữ liệu đuôi.

    Gateway 9Router đôi khi nối `data: [DONE]` (đuôi SSE) sau body JSON,
    khiến Response.json() ném "Extra data". raw_decode chỉ đọc object đầu.
    """
    import json as _json

    decoder = _json.JSONDecoder()
    obj, _ = decoder.raw_decode(text.lstrip())
    return obj


def _judge_tolerant(ground_truth: str, review_output: str) -> dict:
    """Fallback judge transport khi judge() chính thất bại vì response không parse được.

    Tái sử dụng NGUYÊN rubric/prompt/model candidates của evals/judge.py
    (_JUDGE_PROMPT, _extract_json, PRIMARY_MODEL, FALLBACK_MODEL); chỉ thay
    `resp.json()` bằng parse khoan dung ở tầng transport. Không sửa judge.py.
    """
    import requests

    jm = judge_module
    prompt = jm._JUDGE_PROMPT.format(ground_truth=ground_truth, review_output=review_output)
    candidates = list(
        dict.fromkeys(
            [
                jm.PRIMARY_MODEL,
                jm.SECONDARY_MODEL,
                jm.FALLBACK_MODEL,
            ]
        )
    )
    last_error = ""
    last_exc: Exception | None = None
    for candidate in candidates:
        try:
            payload = {
                "model": candidate,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
            }
            resp = requests.post(
                jm.ROUTER_URL,
                json=payload,
                headers={"Authorization": f"Bearer {jm.ROUTER_KEY}"},
                timeout=jm.TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            data = _extract_first_json(resp.text)
            content = data["choices"][0]["message"]["content"]
            result = jm._extract_json(content)
            result["overall"] = float(result.get("overall", 0))
            result["accuracy"] = float(result.get("accuracy", 0))
            result["actionability"] = float(result.get("actionability", 0))
            result["hallucination_penalty"] = float(result.get("hallucination_penalty", 0))
            result["verdict"] = str(result.get("verdict", "FAIL")).upper()
            # Same anti-ceiling guard as judge.judge() (kept in sync manually;
            # this fallback duplicates judge.py's transport, not its logic).
            jm.apply_evidence_cap(result, ground_truth)
            result["_judge_transport"] = "tolerant-fallback"
            result["_judge_model"] = candidate
            # Same usage policy as judge.judge(): real `usage` when the gateway
            # returns it, otherwise a flagged chars/4 estimate (never null).
            usage = data.get("usage")
            if isinstance(usage, dict):
                result["_usage"] = usage
            else:
                result["_usage"] = jm._estimate_usage(prompt, content)
            return result
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            last_exc = exc
    raise RuntimeError(f"Judge (tolerant fallback) cũng thất bại: {last_error}") from last_exc


JUDGE_ATTEMPTS = 3
JUDGE_BACKOFF_SECONDS = 20

# Statuses worth retrying when they surface as requests.HTTPError; other 4xx
# (bad request, auth) and parse/schema failures cannot self-heal.
_TRANSIENT_HTTP_STATUSES = {408, 409, 425, 429}
_PERMANENT_JUDGE_ERRORS = (ValueError, KeyError, TypeError, AttributeError)


def _exception_chain(exc: BaseException | None):
    """Yield exc then its __cause__/__context__ chain, cycle-safe."""
    seen = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def _is_transient_judge_error(exc: BaseException | None) -> bool:
    """True when a judge failure is worth a backoff retry.

    Transient: timeouts, connection errors, HTTP 408/409/425/429 and 5xx.
    Permanent (fail fast): JSON parse / schema / validation errors — the same
    inputs produce the same garbage on every retry. Unknown error types fall
    back to a message sniff, then fail fast (only known-transient retries).
    """
    import requests

    for e in _exception_chain(exc):
        if isinstance(e, requests.exceptions.HTTPError):
            status = getattr(getattr(e, "response", None), "status_code", None)
            if isinstance(status, int):
                return status in _TRANSIENT_HTTP_STATUSES or status >= 500
        if isinstance(
            e,
            (
                requests.exceptions.Timeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
                TimeoutError,
                ConnectionError,
            ),
        ):
            return True
        if isinstance(e, _PERMANENT_JUDGE_ERRORS):
            return False
        if isinstance(e, requests.exceptions.RequestException):
            return True
    text = str(exc or "").lower()
    if any(
        k in text
        for k in (
            "timeout", "timed out", "429", "502", "503", "504",
            "rate limit", "connection", "econnrefused", "unreachable",
        )
    ):
        return True
    return False


def _judge_with_retry(ground_truth: str, review_output: str) -> dict:
    """Gọi judge chính thức; nếu transport response hỏng thì dùng tolerant
    fallback; retry có backoff chỉ cho lỗi transient (timeout/connection/
    429/5xx). Lỗi parse/JSON/schema fail-fast vì retry không thể tự lành."""
    last_exc: Exception | None = None
    for attempt in range(JUDGE_ATTEMPTS):
        try:
            return judge_module.judge(ground_truth, review_output)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            try:
                return _judge_tolerant(ground_truth, review_output)
            except Exception as exc2:  # noqa: BLE001
                last_exc = exc2
                if attempt < JUDGE_ATTEMPTS - 1:
                    # Retry only when at least one layer saw a transient
                    # failure; permanent parse/schema errors break immediately.
                    if _is_transient_judge_error(exc) or _is_transient_judge_error(exc2):
                        time.sleep(JUDGE_BACKOFF_SECONDS)
                        continue
                    break
    raise last_exc  # type: ignore[misc]


# --- Judge verdict cache ---------------------------------------------------
# Keyed by SHA256 of (ground_truth, review_output, judge models, judge prompt)
# so identical case+output pairs across re-runs reuse the verdict and skip the
# LLM call entirely. The model list covers EVERY candidate judge()/
# _judge_tolerant may select (primary -> secondary -> fallback), since the
# winner is only known after the call — the full chain is the deterministic
# proxy for "the effective judge model actually used". Stores successful
# verdicts only; capped at JUDGE_CACHE_MAX_ENTRIES with oldest-first eviction
# (LRU touch on hit).
JUDGE_CACHE_PATH = BASE_DIR / ".judge_cache.json"
JUDGE_CACHE_MAX_ENTRIES = 500
# Guards the load-modify-store cycle in _judge_with_cache: parallel --workers
# runs share this file across threads and tmp+rename alone cannot merge
# concurrent additions (last writer would silently drop the other's keys).
_JUDGE_CACHE_LOCK = threading.Lock()


def _judge_cache_key(ground_truth: str, review_output: str) -> str:
    h = hashlib.sha256()
    for part in (
        str(ground_truth or ""),
        str(review_output or ""),
        judge_module.PRIMARY_MODEL,
        getattr(judge_module, "SECONDARY_MODEL", ""),
        judge_module.FALLBACK_MODEL,
        getattr(judge_module, "_JUDGE_PROMPT", ""),
    ):
        h.update(str(part).encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()


def _load_judge_cache() -> dict:
    try:
        data = json.loads(JUDGE_CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _store_judge_cache(cache: dict) -> None:
    try:
        if len(cache) > JUDGE_CACHE_MAX_ENTRIES:
            cache = dict(list(cache.items())[-JUDGE_CACHE_MAX_ENTRIES:])
        tmp = JUDGE_CACHE_PATH.parent / (JUDGE_CACHE_PATH.name + ".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(JUDGE_CACHE_PATH)
    except OSError:
        pass


def _judge_with_cache(ground_truth: str, review_output: str) -> dict:
    """_judge_with_retry + disk cache. Cache hits return the stored verdict
    with ``judge_cached: True`` and no ``_usage`` (no tokens were spent).

    The LLM call itself runs outside the lock; only cache read-modify-write
    is serialized, and the write path re-reads the file so concurrent
    writers merge instead of clobbering each other's entries.
    """
    key = _judge_cache_key(ground_truth, review_output)
    with _JUDGE_CACHE_LOCK:
        cache = _load_judge_cache()
        hit = cache.get(key)
        if isinstance(hit, dict):
            cache.pop(key)
            cache[key] = hit  # LRU touch so hot entries survive eviction
            _store_judge_cache(cache)
            result = dict(hit)
            result["judge_cached"] = True
            result.pop("_usage", None)
            return result
    result = _judge_with_retry(ground_truth, review_output)
    stored = dict(result)
    stored.pop("_usage", None)
    stored.pop("judge_cached", None)
    with _JUDGE_CACHE_LOCK:
        cache = _load_judge_cache()
        cache[key] = stored
        _store_judge_cache(cache)
    return result


# --- Clean-control judge bypass ---------------------------------------------
# A clean case (severity "none"/missing AND a ground truth that declares 0
# bugs) whose review produced zero key_issues_to_review findings is
# deterministically PASS per judge rule 4 — skip the LLM judge call entirely.
# A clean case WITH findings still goes through the normal judge/scoring path
# (false-positive detection is the judge's job, not a deterministic FAIL here).

def _review_findings_count(pipeline: dict) -> int | None:
    """Count of key_issues_to_review findings; None when unparseable."""
    structured = pipeline.get("structured") if isinstance(pipeline, dict) else None
    if not isinstance(structured, dict):
        return None
    review = structured.get("review", structured)
    if not isinstance(review, dict):
        return None
    issues = review.get("key_issues_to_review")
    if not isinstance(issues, list):
        return None
    return len(issues)


def _case_expects_zero_findings(case: dict) -> bool:
    """True when the case is a clean control: severity none/empty AND the
    ground truth itself declares 0 bugs (guards corpora where bug cases lack
    a severity field)."""
    severity = str((case or {}).get("severity") or "").strip().lower()
    if severity not in ("", "none"):
        return False
    return judge_module._is_clean_ground_truth(str((case or {}).get("ground_truth") or ""))


def _score_case(case: dict, pipeline: dict) -> tuple[dict, str, float]:
    """Score one successful pipeline review -> (scores, verdict, overall).

    Bypasses the judge LLM call for clean controls with zero findings;
    otherwise judges with the disk-cached retry wrapper. Judge failures are
    recorded as an honest FAIL, same as before.
    """
    if _case_expects_zero_findings(case) and _review_findings_count(pipeline) == 0:
        scores = {
            "accuracy": 5.0,
            "actionability": 5.0,
            "hallucination_penalty": 5.0,
            "overall": 5.0,
            "verdict": "PASS",
            "reason": "Clean-control case: review báo 0 findings — PASS tất định, bỏ qua judge LLM.",
            "judge": "skipped_clean",
        }
        return scores, "PASS", 5.0
    try:
        scores = _judge_with_cache(case["ground_truth"], pipeline["review_output"])
        return scores, str(scores.get("verdict", "FAIL")), float(scores.get("overall", 0))
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}, "FAIL", 0.0


def _has_judge_signal(results: list[dict]) -> bool:
    """True quando ao menos um caso recebeu score real do judge.

    Casos clean-control com 0 findings (judge == "skipped_clean") são neutros —
    legitimamente não têm score de judge. Um run em que TODO caso falhou no
    pipeline ou no judge (scores sem "overall" numérico, ex.: judge LLM
    indisponível) é falha de infra, não regressão de qualidade, e não deve
    disparar alerta de qualidade.
    """
    for r in results:
        if not isinstance(r, dict):
            continue
        scores = r.get("scores")
        if not isinstance(scores, dict):
            continue
        if scores.get("judge") == "skipped_clean":
            continue
        overall = scores.get("overall")
        if isinstance(overall, (int, float)) and not isinstance(overall, bool):
            return True
    return False


def _validate_corpus_diffs(cases: list[dict]) -> list[dict]:
    """--no-llm mode: chạy diff qua parser thật (unidiff + filter_ignored)."""
    try:
        from pr_agent.git_providers.diff_parsing import parse_unified_diff
    except Exception as exc:  # noqa: BLE001
        return [{"ok": False, "error": f"cannot import pr_agent diff parser: {exc}"}]

    checks = []
    for case in cases:
        try:
            files = parse_unified_diff(case["diff"])
            checks.append(
                {"case_id": case["id"], "ok": bool(files), "files": [f.filename for f in files]}
            )
        except Exception as exc:  # noqa: BLE001
            checks.append({"case_id": case["id"], "ok": False, "error": str(exc)})
    return checks


def _tier_stats(results: list[dict]) -> dict:
    """Per-tier pass rates: {tier: {"cases", "passed", "pass_rate"}}."""
    stats: dict = {}
    for r in results:
        if not isinstance(r, dict):
            continue
        tier = r.get("tier") or DEFAULT_TIER
        st = stats.setdefault(tier, {"cases": 0, "passed": 0})
        st["cases"] += 1
        if r.get("verdict") == "PASS":
            st["passed"] += 1
    for st in stats.values():
        st["pass_rate"] = round(st["passed"] / st["cases"], 4) if st["cases"] else None
    return stats


def _aggregate_tokens(results: list[dict]) -> dict:
    """Sum per-case token_usage + cost_usd into run-level totals for
    model-comparison consumers (evals/compare.py). Missing fields count as 0."""
    agg = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
           "cost_usd": 0.0, "cases_with_usage": 0}
    for r in results:
        if not isinstance(r, dict):
            continue
        u = r.get("token_usage")
        if isinstance(u, dict) and any(u.get(k) for k in
                                       ("prompt_tokens", "completion_tokens", "total_tokens")):
            agg["cases_with_usage"] += 1
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                try:
                    agg[k] += int(u.get(k) or 0)
                except (TypeError, ValueError):
                    pass
        cost = r.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            agg["cost_usd"] = round(agg["cost_usd"] + float(cost), 6)
    return agg


_STAGE_AGG_VALUE_KEYS = ("calls", "prompt_tokens", "completion_tokens",
                         "total_tokens", "cache_read_tokens",
                         "cache_creation_tokens")


def _aggregate_stage_tokens(results: list[dict]) -> dict:
    """Sum per-case stage_tokens ({stage: {calls, ...tokens}}) into run-level
    per-stage totals. Cases without the field contribute nothing."""
    agg: dict[str, dict] = {}
    for r in results:
        if not isinstance(r, dict):
            continue
        stages = r.get("stage_tokens")
        if not isinstance(stages, dict):
            continue
        for stage, entry in stages.items():
            if not isinstance(entry, dict):
                continue
            name = str(stage or "other")[:64]
            bucket = agg.get(name)
            if bucket is None:
                bucket = agg[name] = dict.fromkeys(_STAGE_AGG_VALUE_KEYS, 0)
            for k in _STAGE_AGG_VALUE_KEYS:
                v = entry.get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    bucket[k] += v
    return agg


def _aggregate_quality(results: list[dict]) -> dict:
    """Run-level quality-gate rollup: how many cases produced each gate
    status plus total security hotspots. ``cases`` counts only results
    that carried a quality block at all."""
    agg = {"cases": 0, "gate_passed": 0, "gate_failed": 0,
           "gate_skipped": 0, "hotspots": 0}
    for r in results:
        q = r.get("quality")
        if not isinstance(q, dict) or not q:
            continue
        agg["cases"] += 1
        status = q.get("gate_status")
        if status in ("passed", "failed", "skipped"):
            agg[f"gate_{status}"] += 1
        hotspots = q.get("security_hotspots")
        if isinstance(hotspots, int) and not isinstance(hotspots, bool):
            agg["hotspots"] += hotspots
    return agg


def _run_case(case: dict, work_dir: Path, model: str | None = None) -> dict:
    """Chạy 1 case end-to-end (pipeline review + judge) -> result row.

    Dùng chung cho đường tuần tự và --workers song song. Mọi exception bất
    ngờ của 1 case trở thành result FAIL trung thực để không làm chết cả run
    (quan trọng khi nhiều case chạy trong ThreadPoolExecutor).
    """
    case_start = time.perf_counter()
    try:
        pipeline = _run_pipeline_review(case, work_dir, model=model)

        if pipeline["error"]:
            # Pipeline that fails to produce a review is an honest FAIL:
            # the bot did not catch the P1 / did report on the clean case.
            scores = {
                "error": pipeline["error"],
                "stderr_tail": pipeline["stderr_tail"],
                "pipeline_duration_seconds": pipeline["duration"],
            }
            verdict = "FAIL"
            overall = 0.0
        else:
            scores, verdict, overall = _score_case(case, pipeline)

        usage = {}
        if isinstance(pipeline["structured"], dict):
            usage = pipeline["structured"].get("usage") or {}

        result = {
            "case_id": case["id"],
            "severity": case.get("severity"),
            "bug_class": case.get("bug_class"),
            "tags": case.get("tags"),
            "verdict": verdict,
            "overall": overall,
            "scores": scores,
            "pipeline": "pr_agent/cli.py review (plain-diff provider)",
            "pipeline_error": pipeline["error"],
            "pipeline_duration_seconds": pipeline["duration"],
            "case_duration_seconds": round(time.perf_counter() - case_start, 3),
            "token_usage": usage,
            "judge_usage": scores.get("_usage") if isinstance(scores, dict) else None,
            # True when judge usage is the flagged chars/4 estimate rather
            # than provider-reported tokens (judge._estimate_usage sets
            # usage["estimated"]). False for real usage, judge-skipped clean
            # cases, cache hits (no _usage) and judge failures.
            "judge_usage_estimated": bool(
                isinstance(scores, dict)
                and isinstance(scores.get("_usage"), dict)
                and scores["_usage"].get("estimated")
            ),
            "judge_skipped": (
                scores.get("judge") == "skipped_clean"
                if isinstance(scores, dict)
                else False
            ),
            "judge_cached": (
                bool(scores.get("judge_cached"))
                if isinstance(scores, dict)
                else False
            ),
            "model": pipeline.get("model") or model,
            "cost_usd": pipeline.get("cost_usd"),
            "run_details": pipeline.get("run_details") or {},
            "stage_tokens": pipeline.get("stage_tokens") or {},
            "quality": pipeline.get("quality") or {},
            "tier": _case_tier(case),
        }
    except Exception as exc:  # noqa: BLE001
        result = {
            "case_id": case.get("id"),
            "severity": case.get("severity"),
            "bug_class": case.get("bug_class"),
            "tags": case.get("tags"),
            "verdict": "FAIL",
            "overall": 0.0,
            "scores": {"error": f"case runner exception: {exc}"},
            "pipeline": "pr_agent/cli.py review (plain-diff provider)",
            "pipeline_error": str(exc),
            "pipeline_duration_seconds": None,
            "case_duration_seconds": round(time.perf_counter() - case_start, 3),
            "token_usage": {},
            "judge_usage": None,
            "judge_usage_estimated": False,
            "judge_skipped": False,
            "judge_cached": False,
            "model": model,
            "cost_usd": None,
            "run_details": {},
            "stage_tokens": {},
            "quality": {},
            "tier": _case_tier(case),
        }
    # stderr only: stdout must stay pure JSON summary for downstream parsers.
    print(
        f"[eval] {result['case_id']}: {result['verdict']} "
        f"({result['case_duration_seconds']}s)",
        file=sys.stderr,
    )
    return result


def _aggregate_p1_fp(results: list[dict]) -> tuple[int, int, int]:
    """(total_p1, caught_p1, fp_cases) tính từ result rows — tách khỏi vòng
    lặp chạy case để aggregation giống hệt nhau ở cả 2 chế độ workers."""
    total_p1 = sum(1 for r in results if r.get("severity") == "P1")
    caught_p1 = sum(
        1
        for r in results
        if r.get("severity") == "P1" and r.get("verdict") == "PASS"
    )
    # Clean cases are marked severity "none" (CLEAN-CODE-01, FP-XSS-01,
    # CLEAN-GO-01, CLEAN-PY-01, ...). Previously only the literal id
    # CLEAN-CODE-01 counted, so clean cases in the hard corpus were
    # invisible to the false-positive metric.
    fp_cases = sum(
        1
        for r in results
        if str(r.get("severity") or "").strip().lower() in ("", "none")
        and r.get("verdict") != "PASS"
    )
    return total_p1, caught_p1, fp_cases


def _severity_recall(results: list[dict]) -> dict:
    """Per-severity recall: {sev: {"total", "caught", "rate"}}.

    Informational only (not a gate metric). Clean-control cases
    (severity ""/"none"/missing) are excluded from recall buckets — a clean
    case has no seeded bug to "catch" — and counted separately under
    ``"clean"`` as {"total", "passed"}.
    """
    buckets: dict[str, dict] = {}
    clean = {"total": 0, "passed": 0}
    for r in results:
        if not isinstance(r, dict):
            continue
        sev = str(r.get("severity") or "").strip().upper()
        passed = r.get("verdict") == "PASS"
        if sev in ("", "NONE"):
            clean["total"] += 1
            clean["passed"] += int(passed)
            continue
        b = buckets.setdefault(sev, {"total": 0, "caught": 0})
        b["total"] += 1
        b["caught"] += int(passed)
    out = {}
    for sev in sorted(buckets):
        b = buckets[sev]
        out[sev] = {
            "total": b["total"],
            "caught": b["caught"],
            "rate": round(b["caught"] / b["total"], 4) if b["total"] else None,
        }
    out["clean"] = clean
    return out


def run_all(
    dry_run: bool = False,
    no_llm: bool = False,
    only_cases: list[str] | None = None,
    corpus_path: Path = DEFAULT_CORPUS_PATH,
    tier: str | None = None,
    model: str | None = None,
    workers: int = 1,
) -> dict:
    corpus_key = _corpus_key_for_path(corpus_path)
    run_at = datetime.now(timezone.utc).isoformat()
    tier = _normalize_tier(tier)
    cases = _load_cases(corpus_path)
    if only_cases:
        wanted = set(only_cases)
        cases = [c for c in cases if c["id"] in wanted]
    if tier:
        cases = [c for c in cases if _case_tier(c) == tier]

    if no_llm:
        checks = _validate_corpus_diffs(cases)
        summary = {
            "run_at": run_at,
            "timestamp": run_at,
            "mode": "no-llm",
            "git_sha": _git_head(),
            "corpus": corpus_key,
            "note": "Corpus diffs validated against the real parser only; "
                    "no LLM review or judge calls were made.",
            "diff_checks": checks,
            "all_diffs_valid": all(c.get("ok") for c in checks),
            "config": _config_snapshot(
                corpus_path, len(cases), dry_run=dry_run, no_llm=True,
                model=model, tier=tier, workers=workers,
            ),
            # Giữ schema summary đồng nhất với chế độ real-pipeline.
            "recall_rate": None,
            "severity_recall": {},
            "average_judge_score": None,
            "violations": [],
            "flaky_cases": [],
            "flaky_count": 0,
            "tier_stats": {},
            "tokens": _aggregate_tokens([]),
            "avg_tokens_per_case": None,
            "stage_tokens": {},
            "quality": {},
            "results": [],
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    HISTORY_DIR.mkdir(parents=True, exist_ok=True)

    results = []
    start = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="eval-review-") as tmp:
        work_dir = Path(tmp)
        if workers and workers > 1:
            # pool.map giữ nguyên thứ tự corpus trong kết quả trả về; mỗi case
            # vẫn spawn subprocess + judge call riêng (I/O-bound, GIL nhả ra).
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                results = list(
                    pool.map(lambda c: _run_case(c, work_dir, model), cases)
                )
        else:
            results = [_run_case(case, work_dir, model) for case in cases]

    total_duration = round(time.perf_counter() - start, 3)
    total_p1, caught_p1, fp_cases = _aggregate_p1_fp(results)
    fp_rate = fp_cases  # số case sạch bị false positive
    recall_rate = (caught_p1 / total_p1) if total_p1 else 1.0
    avg_score = (
        sum(r["overall"] for r in results if isinstance(r.get("overall"), (int, float)))
        / len(results)
        if results
        else 0.0
    )

    violations = []
    if recall_rate < RECALL_THRESHOLD:
        violations.append(f"Recall {recall_rate:.0%} < {RECALL_THRESHOLD:.0%}")
    if fp_rate > FP_THRESHOLD:
        violations.append(f"False positives {fp_rate} > {FP_THRESHOLD}")
    if avg_score < SCORE_THRESHOLD:
        violations.append(f"Điểm trung bình {avg_score:.2f} < {SCORE_THRESHOLD}")

    # Flaky detection runs BEFORE this run's file is written, so the newest
    # matching eval-*.json is always a prior run. Verdict flips in either
    # direction count; each flipped result is marked in place.
    flaky_changes = _flaky_verdict_changes(results, corpus_key)
    flaky_cases = []
    for r in results:
        change = flaky_changes.get(r.get("case_id"))
        if change:
            r["flaky"] = True
            r["prior_verdict"] = change["prior"]
            flaky_cases.append(r["case_id"])

    # Run sem nenhum score de judge (pipeline/judge todos falharam — ex.: LLM
    # indisponível) é falha de infra: viola thresholds mas não é regressão de
    # qualidade, então não deve abrir/comentar issue de alerta.
    infra_failure = bool(violations) and not _has_judge_signal(results)

    tokens_agg = _aggregate_tokens(results)
    stage_agg = _aggregate_stage_tokens(results)
    avg_tokens = (round(tokens_agg["total_tokens"] / tokens_agg["cases_with_usage"], 1)
                  if tokens_agg["cases_with_usage"] else None)
    summary = {
        "run_at": run_at,
        "timestamp": run_at,
        "mode": "real-pipeline",
        "git_sha": _git_head(),
        "corpus": corpus_key,
        "total_cases": len(cases),
        "total_duration_seconds": total_duration,
        "recall_rate": round(recall_rate, 4),
        "severity_recall": _severity_recall(results),
        "caught_p1": caught_p1,
        "total_p1": total_p1,
        "false_positives": fp_rate,
        "average_judge_score": round(avg_score, 4),
        "violations": violations,
        "infra_failure": infra_failure,
        "flaky_cases": flaky_cases,
        "flaky_count": len(flaky_cases),
        "tier_stats": _tier_stats(results),
        "tokens": tokens_agg,
        "avg_tokens_per_case": avg_tokens,
        "stage_tokens": stage_agg,
        "quality": _aggregate_quality(results),
        "config": _config_snapshot(
            corpus_path, len(cases), dry_run=dry_run, no_llm=False,
            model=model, tier=tier, workers=workers,
        ),
        "results": results,
    }

    out_path = HISTORY_DIR / f"eval-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}.json"
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)

    if violations and not dry_run:
        if infra_failure:
            print(
                "[eval-alert] infra failure: no judge scores produced — "
                "skipping quality alert",
                file=sys.stderr,
            )
        else:
            title = f"[AI-Review Eval] Chất lượng review vi phạm ngưỡng ({', '.join(violations)})"
            body = (
                f"Kết quả eval lúc {summary['run_at']} UTC:\n\n"
                f"- Recall P1: {recall_rate:.0%} ({caught_p1}/{total_p1})\n"
                f"- False positives: {fp_rate}\n"
                f"Điểm trung bình: {avg_score:.2f}\n"
                f"- Tổng thời gian: {total_duration}s\n\n"
                f"Chi tiết: {out_path}\n"
            )
            comment_or_create_issue(title, body, dry_run=False)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def _load_baseline() -> dict | None:
    """Đọc baseline.json; trả về section "metrics" hoặc None nếu thiếu/hỏng."""
    try:
        data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    metrics = data.get("metrics")
    return metrics if isinstance(metrics, dict) else None


def _check_baseline(summary: dict) -> list[str]:
    """So sánh summary của run vừa xong với baseline.json["metrics"].

    Trả về list mô tả regression (rỗng = pass). Exit-code quyết định ở main().
    """
    baseline = _load_baseline()
    if baseline is None:
        return ["baseline.json thiếu section 'metrics' — chạy --update-baseline để tạo"]

    values = baseline.get("values") or {}
    overrides = baseline.get("tolerances") or {}
    failures = []
    for name, (direction, default_tol) in GATE_METRICS.items():
        base_val = values.get(name)
        cur_val = summary.get(name)
        if base_val is None or cur_val is None:
            continue
        try:
            tol = float(overrides.get(name, default_tol))
        except (TypeError, ValueError):
            tol = default_tol
        base_f, cur_f = float(base_val), float(cur_val)
        if direction == "max":
            if cur_f > base_f + tol:
                failures.append(
                    f"{name}: {cur_f} > baseline {base_f} + tolerance {tol}"
                )
        elif cur_f < base_f - tol:
            failures.append(
                f"{name}: {cur_f} < baseline {base_f} - tolerance {tol}"
            )
    return failures


def _update_baseline(summary: dict) -> None:
    """Ghi đè baseline.json["metrics"] từ summary của run mới nhất.

    Giữ nguyên các section khác của baseline.json (spec hashes cho Node engine).
    """
    try:
        data = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    values = {}
    for name in GATE_METRICS:
        val = summary.get(name)
        if val is not None:
            values[name] = val
    if not values:
        raise RuntimeError("run summary không có metric nào để ghi baseline (no-llm?)")
    metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
    metrics["updatedAt"] = summary.get("run_at") or datetime.now(timezone.utc).isoformat()
    metrics["source"] = "latest runner.py run"
    metrics["values"] = values
    metrics.setdefault(
        "tolerances",
        {name: tol for name, (_dir, tol) in GATE_METRICS.items()},
    )
    data["metrics"] = metrics
    BASELINE_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Chạy Daily Eval AI-Review",
        epilog=(
            "corpus: 'default' (corpus/review_cases.json), 'hard' "
            "(corpus/review_cases_hard.json), 'dimension' "
            "(cases/dimension_cases.json), 'extra' (cases/extra_cases.json), "
            "hoặc đường dẫn file JSON corpus bất kỳ.\n"
            "Non-default corpora are recorded in history but excluded from "
            "--check-baseline gating unless --gate is passed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dry-run", action="store_true", help="Chạy không tạo issue GitHub")
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Chỉ validate corpus diff qua parser thật; không gọi LLM/judge, không ghi history",
    )
    parser.add_argument(
        "--case",
        action="append",
        dest="cases",
        help="Chỉ chạy case theo id (có thể lặp lại), ví dụ: --case PY-TIMEOUT-01",
    )
    parser.add_argument(
        "--check-baseline",
        action="store_true",
        help="Sau khi chạy, so metrics với evals/baseline.json; exit 1 nếu regress quá tolerance",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="Ghi đè baseline.json[\"metrics\"] từ run vừa xong (cho intentional upgrade)",
    )
    parser.add_argument(
        "--corpus",
        default="default",
        metavar="NAME_OR_PATH",
        help=(
            "Corpus để chạy: 'default', 'hard', 'dimension', 'extra', "
            "hoặc đường dẫn file JSON (mặc định: default)"
        ),
    )
    parser.add_argument(
        "--gate",
        action="store_true",
        help="Ép --check-baseline/--update-baseline áp dụng cho corpus non-default",
    )
    parser.add_argument(
        "--tier",
        default=None,
        choices=list(CASE_TIERS),
        help=("Chỉ chạy case thuộc tier này (smoke|standard|hard); "
              "case không có field 'tier' tính là standard"),
    )
    parser.add_argument(
        "--model",
        default=None,
        metavar="MODEL",
        help="Override config.model cho review pipeline (so sánh model); "
             "fallback chain của pipeline vẫn áp dụng khi model lỗi",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        metavar="N",
        help="Số case chạy song song qua ThreadPoolExecutor (mặc định 1 = "
             "tuần tự). Kết quả vẫn theo thứ tự corpus; mỗi case giữ nguyên "
             "1 subprocess pipeline + 1 judge call riêng",
    )
    args = parser.parse_args()
    corpus_path, corpus_key = _resolve_corpus(args.corpus)
    summary = run_all(
        dry_run=args.dry_run,
        no_llm=args.no_llm,
        only_cases=args.cases,
        corpus_path=corpus_path,
        tier=args.tier,
        model=args.model,
        workers=args.workers,
    )

    gate_failures: list[str] = []
    # Non-default corpora are exploratory: they record history but do not gate
    # on baseline.json unless --gate explicitly opts in.
    gate_enabled = args.gate or corpus_key == "default"
    if args.check_baseline and not gate_enabled:
        print(
            f"[eval-gate] corpus '{corpus_key}' non-default — bỏ qua baseline gate "
            "(dùng --gate để ép)",
            file=sys.stderr,
        )
    if args.check_baseline and gate_enabled:
        gate_failures = _check_baseline(summary)
        if gate_failures:
            print("[eval-gate] BASELINE REGRESSION:", file=sys.stderr)
            for f in gate_failures:
                print(f"  - {f}", file=sys.stderr)
        else:
            print("[eval-gate] baseline OK", file=sys.stderr)

    if args.update_baseline:
        if not gate_enabled:
            print(
                f"[eval-gate] corpus '{corpus_key}' non-default — bỏ qua "
                "--update-baseline (dùng --gate để ép)",
                file=sys.stderr,
            )
        else:
            try:
                _update_baseline(summary)
                print(f"[eval-gate] baseline.json updated từ run {summary.get('run_at')}", file=sys.stderr)
            except RuntimeError as exc:
                print(f"[eval-gate] --update-baseline failed: {exc}", file=sys.stderr)
                gate_failures.append(str(exc))

    if gate_failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
