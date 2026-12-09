#!/usr/bin/env python3
"""Compare eval run summaries (evals/history/eval-*.json or any runner.py
summary JSON) side by side — e.g. the same corpus run under different models
(``runner.py --model ...``) or at different commits.

Usage:
    python evals/compare.py RUN.json [RUN.json ...]
    python evals/compare.py NAME=RUN.json NAME2=RUN2.json
    python evals/compare.py RUN.json --json
    python evals/compare.py RUN.json --out comparison.md
    python evals/compare.py A.json B.json --per-case

Each input may be prefixed ``NAME=`` to override the row label; otherwise the
label is the run's configured/observed model, falling back to the file stem.
Stdlib only; never writes into evals/history.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _num(value):
    """Coerce to float; None/invalid -> None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _mean(values) -> float | None:
    vals = [v for v in (_num(x) for x in values) if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _case_token_total(result: dict) -> float | None:
    u = result.get("token_usage")
    if not isinstance(u, dict):
        return None
    total = _num(u.get("total_tokens"))
    if total is not None:
        return total
    prompt = _num(u.get("prompt_tokens")) or 0.0
    completion = _num(u.get("completion_tokens")) or 0.0
    return prompt + completion if (prompt or completion) else None


def _case_duration(result: dict) -> float | None:
    return _num(result.get("case_duration_seconds")) or _num(
        result.get("pipeline_duration_seconds"))


def _run_model(data: dict) -> str | None:
    """Best model label for a run: requested config.model, else the set of
    models the pipeline actually reported per case."""
    cfg = data.get("config")
    if isinstance(cfg, dict) and cfg.get("model"):
        return str(cfg["model"])
    models = sorted({
        str(r.get("model"))
        for r in data.get("results") or []
        if isinstance(r, dict) and r.get("model")
    })
    if models:
        return ", ".join(models)
    return None


def summarize_run(data: dict, label: str | None = None,
                  fallback: str | None = None) -> dict:
    """Aggregate one runner.py summary dict into a comparison row."""
    results = [r for r in (data.get("results") or []) if isinstance(r, dict)]
    n = len(results)
    passed = sum(1 for r in results if r.get("verdict") == "PASS")
    tokens = [_case_token_total(r) for r in results]
    tokens = [t for t in tokens if t is not None]
    durations = [_case_duration(r) for r in results]
    durations = [d for d in durations if d is not None]
    costs = [_num(r.get("cost_usd")) for r in results]
    costs = [c for c in costs if c is not None]
    # Corpus key: top-level "corpus" (new runs) else derive from
    # config.corpus path (legacy files predate the field).
    corpus = data.get("corpus")
    if not corpus:
        cfg = data.get("config")
        cpath = cfg.get("corpus") if isinstance(cfg, dict) else None
        if cpath:
            corpus = Path(str(cpath)).stem
    return {
        "label": label or _run_model(data) or corpus or fallback or "run",
        "model": _run_model(data),
        "corpus": corpus,
        "run_at": data.get("run_at") or data.get("timestamp"),
        "cases": n or _num(data.get("total_cases")),
        "pass_rate": round(passed / n, 4) if n else None,
        "passed": passed,
        "recall_rate": _num(data.get("recall_rate")),
        "judge_score": _num(data.get("average_judge_score")),
        "false_positives": _num(data.get("false_positives")),
        "flaky_count": _num(data.get("flaky_count"))
        if data.get("flaky_count") is not None
        else (len(data.get("flaky_cases") or []) or None),
        "avg_tokens": round(sum(tokens) / len(tokens)) if tokens else None,
        "total_tokens": int(sum(tokens)) if tokens else None,
        "avg_tokens_per_case": _num(data.get("avg_tokens_per_case")),
        "stage_tokens": (data.get("stage_tokens")
                         if isinstance(data.get("stage_tokens"), dict) else None),
        "avg_duration_s": _mean(durations),
        "cost_usd": round(sum(costs), 6) if costs else None,
    }


def _pct_delta(value, baseline) -> float | None:
    """Relative change of `value` vs `baseline`; None when either side is
    missing or the baseline is zero (a % of zero is undefined)."""
    v = _num(value)
    b = _num(baseline)
    if v is None or b is None or b == 0:
        return None
    return (v - b) / b


def compare_runs(rows: list[dict]) -> list[dict]:
    """Annotate each summarized row with deltas vs the FIRST row (baseline).

    Adds ``delta_tokens_pct`` / ``delta_cost_pct`` (relative change vs the
    baseline run's total_tokens / cost_usd) and ``delta_pass_rate``
    (absolute pass-rate difference, as a fraction — render as percentage
    points). The baseline row itself gets None deltas. Rows are copied, not
    mutated; input order is preserved (callers sort before calling).
    """
    out = []
    base = rows[0] if rows else {}
    for i, r in enumerate(rows):
        row = dict(r)
        if i == 0:
            row["delta_tokens_pct"] = None
            row["delta_cost_pct"] = None
            row["delta_pass_rate"] = None
        else:
            row["delta_tokens_pct"] = _pct_delta(
                r.get("total_tokens"), base.get("total_tokens"))
            row["delta_cost_pct"] = _pct_delta(
                r.get("cost_usd"), base.get("cost_usd"))
            bp, rp = _num(base.get("pass_rate")), _num(r.get("pass_rate"))
            row["delta_pass_rate"] = (
                rp - bp if bp is not None and rp is not None else None
            )
        out.append(row)
    return out


def to_markdown(rows: list[dict]) -> str:
    # ASCII-only headers: stdout may be a cp1252 console on Windows.
    header = ("| Run | Model | Cases | Pass rate | Recall | Judge | "
              "Avg tokens | Avg duration | Cost | Flaky | "
              "dTokens | dCost | dPass |")
    sep = "|" + "---|" * 13
    lines = [header, sep]
    for r in rows:
        def fmt_pct(v):
            return "-" if v is None else f"{v * 100:.0f}%"

        def fmt_num(v):
            return "-" if v is None else f"{v:,}"

        def fmt_dur(v):
            return "-" if v is None else f"{v:.0f}s"

        def fmt_cost(v):
            return "-" if v is None else f"${v:.4f}"

        def fmt_judge(v):
            return "-" if v is None else f"{v:.2f}"

        def fmt_delta_pct(v):
            return "-" if v is None else f"{v * 100:+.1f}%"

        def fmt_delta_pp(v):
            # pass-rate delta is an absolute difference -> percentage points
            return "-" if v is None else f"{v * 100:+.0f}pp"

        lines.append(
            f"| {r.get('label') or '-'} | {r.get('model') or '-'} | "
            f"{fmt_num(r.get('cases'))} | {fmt_pct(r.get('pass_rate'))} | "
            f"{fmt_pct(r.get('recall_rate'))} | {fmt_judge(r.get('judge_score'))} | "
            f"{fmt_num(r.get('avg_tokens'))} | {fmt_dur(r.get('avg_duration_s'))} | "
            f"{fmt_cost(r.get('cost_usd'))} | {fmt_num(r.get('flaky_count'))} | "
            f"{fmt_delta_pct(r.get('delta_tokens_pct'))} | "
            f"{fmt_delta_pct(r.get('delta_cost_pct'))} | "
            f"{fmt_delta_pp(r.get('delta_pass_rate'))} |"
        )
    lines.append("")
    stage_rows = [r for r in rows if r.get("stage_tokens")]
    if stage_rows:
        lines.append("Stage tokens (total per stage):")
        for r in stage_rows:
            stages = r["stage_tokens"]
            parts = sorted(
                ((str(k), _num((v or {}).get("total_tokens")) or 0)
                 for k, v in stages.items()),
                key=lambda kv: -kv[1])
            detail = ", ".join(f"{k}={int(v):,}" for k, v in parts if v)
            lines.append(f"- {r.get('label') or '-'}: {detail or '—'}")
    return "\n".join(lines)


def _per_case_diffs(data_a: dict, data_b: dict,
                    label_a: str = "A", label_b: str = "B") -> list[dict]:
    """Case-by-case diff between two runner.py summaries.

    Returns one row per case present in either run where the verdict or the
    overall score changed: {case_id, verdict_a, verdict_b, overall_a,
    overall_b, delta}. Cases identical in both runs are omitted.
    """
    def _index(data):
        return {
            r.get("case_id"): r
            for r in (data.get("results") or [])
            if isinstance(r, dict) and r.get("case_id")
        }

    idx_a, idx_b = _index(data_a), _index(data_b)
    rows = []
    for cid in sorted(set(idx_a) | set(idx_b)):
        ra, rb = idx_a.get(cid), idx_b.get(cid)
        va = ra.get("verdict") if ra else None
        vb = rb.get("verdict") if rb else None
        oa = _num(ra.get("overall")) if ra else None
        ob = _num(rb.get("overall")) if rb else None
        if va == vb and oa == ob:
            continue
        rows.append({
            "case_id": cid,
            "verdict_a": va,
            "verdict_b": vb,
            "overall_a": oa,
            "overall_b": ob,
            "delta": (ob - oa) if oa is not None and ob is not None else None,
        })
    return rows


def per_case_markdown(diffs: list[dict], label_a: str, label_b: str) -> str:
    """Compact markdown table for one baseline-vs-run per-case diff."""
    lines = [f"Per-case diff ({label_a} -> {label_b}):"]
    if not diffs:
        lines.append("- no per-case differences")
        return "\n".join(lines)
    lines.append("| Case | Verdict | Overall | dOverall |")
    lines.append("|" + "---|" * 4)
    for d in diffs:
        va = d.get("verdict_a") or "-"
        vb = d.get("verdict_b") or "-"
        verdict = f"{va}->{vb}" if va != vb else va
        oa = d.get("overall_a")
        ob = d.get("overall_b")
        delta = d.get("delta")
        lines.append(
            f"| {d.get('case_id')} | {verdict} | "
            f"{oa if oa is not None else '-'} -> {ob if ob is not None else '-'} | "
            f"{'-' if delta is None else f'{delta:+.2f}'} |"
        )
    return "\n".join(lines)


def _parse_input(arg: str) -> tuple[str | None, Path]:
    if "=" in arg and not Path(arg).exists():
        name, _, rest = arg.partition("=")
        if name and rest:
            return name, Path(rest)
    return None, Path(arg)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare eval runs (runner.py history JSON) by model/run",
    )
    parser.add_argument("runs", nargs="+", metavar="[NAME=]RUN.json",
                        help="eval-*.json history files; optional NAME= prefix sets the row label")
    parser.add_argument("--json", action="store_true", help="emit JSON rows instead of markdown")
    parser.add_argument("--out", metavar="PATH", help="write output to file instead of stdout")
    parser.add_argument(
        "--per-case", action="store_true",
        help="also diff results case-by-case: each run after the first is "
             "compared against the first (baseline) run — verdict flips and "
             "overall-score deltas per case_id")
    args = parser.parse_args(argv)

    rows = []
    datas = []  # (label, raw summary dict) parallel to rows, for --per-case
    errors = []
    for arg in args.runs:
        label, path = _parse_input(arg)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{arg}: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{arg}: not a JSON object")
            continue
        row = summarize_run(data, label=label, fallback=path.stem)
        rows.append(row)
        datas.append((row.get("label") or "run", data))

    for e in errors:
        print(f"[compare] skip {e}", file=sys.stderr)
    if not rows:
        print("[compare] no valid run files", file=sys.stderr)
        return 2

    compared = compare_runs(rows)
    if args.per_case and len(datas) > 1:
        base_label, base_data = datas[0]
        per_case = [
            {
                "baseline": base_label,
                "run": run_label,
                "diffs": _per_case_diffs(base_data, data,
                                         label_a=base_label, label_b=run_label),
            }
            for run_label, data in datas[1:]
        ]
    else:
        per_case = []

    if args.json:
        payload = compared
        if args.per_case:
            payload = {"runs": compared, "per_case": per_case}
        output = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        output = to_markdown(compared)
        if args.per_case:
            sections = [
                per_case_markdown(pc["diffs"], pc["baseline"], pc["run"])
                for pc in per_case
            ]
            output = output.rstrip() + "\n\n" + "\n\n".join(sections)
    if args.out:
        Path(args.out).write_text(output + "\n", encoding="utf-8")
    else:
        print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
