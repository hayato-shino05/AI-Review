"""Dashboard analytics aggregation over the review-run store (/analytics)."""

from __future__ import annotations

import time
from collections import Counter
from datetime import datetime, timedelta, timezone

from fastapi.responses import JSONResponse, Response

from pr_agent.algo import review_run_store
from pr_agent.servers import dashboard as _dash
from pr_agent.servers.dashboard_runs import (
    _coerce_int,
    _run_is_success,
    _runs_path,
)


def _run_date(ts) -> str | None:
    """Extract YYYY-MM-DD from an ISO timestamp; None if unparseable."""
    if not isinstance(ts, str) or len(ts) < 10:
        return None
    head = ts[:10]
    try:
        datetime.strptime(head, "%Y-%m-%d")
    except ValueError:
        return None
    return head


_SEVERITY_COUNT_KEYS = ("p0_count", "p1_count", "p2_count", "p3_count")
_SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_SEVERITY_NAME = {v: k for k, v in _SEVERITY_RANK.items()}


def _run_findings_total(r: dict) -> int:
    """Sum of the per-severity finding counts, matching findings_by_severity."""
    total = 0
    for k in _SEVERITY_COUNT_KEYS:
        v = r.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            total += int(v)
    return total


def _avg_duration(values: list) -> float | None:
    vals = [v for v in values
            if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(vals) / len(vals), 2) if vals else None


@_dash.router.get("/api/dashboard/analytics")
async def analytics(compact: bool = False):
    # Cache key carries the runs-file stat, so an unchanged file serves the
    # same payload no matter how often clients poll; the 30s TTL is only a
    # backstop for inputs outside the file (reaction learnings, day rollover).
    try:
        _st = _runs_path().stat()
        runs_sig = (_st.st_size, _st.st_mtime_ns)
    except OSError:
        runs_sig = None
    key = ("analytics", str(_runs_path()), runs_sig, bool(compact),
           datetime.now(timezone.utc).date().isoformat())
    hit = _dash._ttl_get(key)
    if hit is not None:
        return Response(content=hit, media_type="application/json")
    all_runs = _dash._read_review_runs()
    # Synthetic __close__ records (pull_request closed webhooks) are not
    # reviews: exclude them from every review aggregate and feed them to the
    # resolution section below instead.
    closures = [r for r in all_runs
                if str(r.get("command") or "") == review_run_store.PR_CLOSE_COMMAND]
    runs = [r for r in all_runs
            if str(r.get("command") or "") != review_run_store.PR_CLOSE_COMMAND]
    # compact mode skips the per-entity detail aggregates (per_repo /
    # per_author / per_model / findings_by_file) — empty inputs, empty output.
    detail_runs = runs if not compact else []
    total = len(runs)
    successes = sum(1 for r in runs if _run_is_success(r))
    severity = {"p1": 0, "p2": 0, "p3": 0}
    for r in runs:
        for k in severity:
            v = r.get(f"{k}_count")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                severity[k] += int(v)
    durations = [r["duration_s"] for r in runs
                 if isinstance(r.get("duration_s"), (int, float))
                 and not isinstance(r.get("duration_s"), bool)]
    avg_duration = round(sum(durations) / len(durations), 2) if durations else None
    # Latency percentiles (nearest-rank) — avg alone hides the tail that
    # matters for webhook UX on large PRs.
    dur_sorted = sorted(durations)

    def _pctile(p: int):
        if not dur_sorted:
            return None
        idx = max(0, min(len(dur_sorted) - 1,
                         (p * len(dur_sorted) + 99) // 100 - 1))
        return round(dur_sorted[idx], 2)

    latency = {"runs": len(durations),
               "p50": _pctile(50), "p90": _pctile(90), "p95": _pctile(95)}

    today = datetime.now(timezone.utc).date()
    per_day = { (today - timedelta(days=i)).isoformat(): 0
                for i in range(13, -1, -1) }
    findings_per_day = {d: 0 for d in per_day}
    for r in runs:
        d = _run_date(r.get("ts"))
        if d in per_day:
            per_day[d] += 1
            findings_per_day[d] += _run_findings_total(r)
    reviews_per_day = [{"date": d, "count": c}
                       for d, c in sorted(per_day.items())]
    findings_trend = [{"date": d, "count": c}
                      for d, c in sorted(findings_per_day.items())]

    repo_counts = Counter(
        str(r.get("repo")) for r in runs if r.get("repo"))
    model_counts = Counter(
        str(r.get("model")) for r in runs if r.get("model"))

    # --- Rich table aggregates (all derived from the same `runs` tail) ---
    per_repo_map: dict[str, dict] = {}
    for r in detail_runs:
        repo = str(r.get("repo") or "").strip()
        if not repo:
            continue
        agg = per_repo_map.get(repo)
        if agg is None:
            agg = {"repo": repo, "reviews": 0, "successes": 0,
                   "durations": [], "findings_total": 0,
                   "p0": 0, "p1": 0, "p2": 0, "p3": 0,
                   "last_seen": None}
            per_repo_map[repo] = agg
        agg["reviews"] += 1
        if _run_is_success(r):
            agg["successes"] += 1
        d = r.get("duration_s")
        if isinstance(d, (int, float)) and not isinstance(d, bool):
            agg["durations"].append(d)
        for i, k in enumerate(_SEVERITY_COUNT_KEYS):
            v = r.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                agg[f"p{i}"] += int(v)
                agg["findings_total"] += int(v)
        ts = r.get("ts")
        if isinstance(ts, str) and ts and (
                agg["last_seen"] is None or ts > agg["last_seen"]):
            agg["last_seen"] = ts
    per_repo = []
    for agg in per_repo_map.values():
        reviews = agg["reviews"]
        per_repo.append({
            "repo": agg["repo"],
            "reviews": reviews,
            "successes": agg["successes"],
            "success_rate": round(agg["successes"] / reviews, 4)
            if reviews else None,
            "avg_duration_s": _avg_duration(agg["durations"]),
            "findings_total": agg["findings_total"],
            "p0": agg["p0"], "p1": agg["p1"], "p2": agg["p2"],
            "p3": agg["p3"],
            "last_seen": agg["last_seen"],
        })
    per_repo.sort(key=lambda a: (-a["reviews"], a["repo"]))
    per_repo = per_repo[:20]

    # Per-PR-author rollup. Runs recorded before the author field existed
    # (or from providers that don't expose a login) are skipped.
    per_author_map: dict[str, dict] = {}
    for r in detail_runs:
        author = str(r.get("author") or "").strip()
        if not author:
            continue
        agg = per_author_map.get(author)
        if agg is None:
            agg = {"author": author, "reviews": 0, "successes": 0,
                   "findings_total": 0,
                   "p0": 0, "p1": 0, "p2": 0, "p3": 0,
                   "last_seen": None}
            per_author_map[author] = agg
        agg["reviews"] += 1
        if _run_is_success(r):
            agg["successes"] += 1
        for i, k in enumerate(_SEVERITY_COUNT_KEYS):
            v = r.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                agg[f"p{i}"] += int(v)
                agg["findings_total"] += int(v)
        ts = r.get("ts")
        if isinstance(ts, str) and ts and (
                agg["last_seen"] is None or ts > agg["last_seen"]):
            agg["last_seen"] = ts
    per_author = [{
        "author": a["author"],
        "reviews": a["reviews"],
        "successes": a["successes"],
        "findings_total": a["findings_total"],
        "p0": a["p0"], "p1": a["p1"], "p2": a["p2"], "p3": a["p3"],
        "last_seen": a["last_seen"],
    } for a in per_author_map.values()]
    per_author.sort(key=lambda a: (-a["reviews"], a["author"]))
    per_author = per_author[:20]

    per_model_map: dict[str, dict] = {}
    for r in detail_runs:
        model = str(r.get("model") or "").strip()
        if not model:
            continue
        agg = per_model_map.get(model)
        if agg is None:
            agg = {"model": model, "calls": 0, "successes": 0,
                   "durations": [], "findings_total": 0}
            per_model_map[model] = agg
        agg["calls"] += 1
        if _run_is_success(r):
            agg["successes"] += 1
        d = r.get("duration_s")
        if isinstance(d, (int, float)) and not isinstance(d, bool):
            agg["durations"].append(d)
        agg["findings_total"] += _run_findings_total(r)
    per_model = [{
        "model": a["model"],
        "calls": a["calls"],
        "failures": a["calls"] - a["successes"],
        "avg_duration_s": _avg_duration(a["durations"]),
        "findings_total": a["findings_total"],
    } for a in per_model_map.values()]
    per_model.sort(key=lambda a: (-a["calls"], a["model"]))
    per_model = per_model[:20]

    command_counts = Counter(
        str(r.get("command") or "").strip()
        for r in runs if str(r.get("command") or "").strip())
    per_command = [{"command": c, "count": n}
                   for c, n in sorted(command_counts.items(),
                                      key=lambda kv: (-kv[1], kv[0]))]

    # Outdated-rate / suggestion-adoption aggregate (P1-7): pool resolved and
    # tracked-finding counts across runs that carry the metric; older records
    # simply lack the field and contribute nothing.
    outdated_resolved = outdated_total = outdated_runs = 0
    for r in runs:
        o = r.get("outdated")
        if not isinstance(o, dict):
            continue
        res = _coerce_int(o.get("resolved"))
        tot = _coerce_int(o.get("total"))
        if res is not None and tot is not None and tot > 0:
            outdated_resolved += res
            outdated_total += tot
            outdated_runs += 1

    # Acceptance analytics (Graphite parity): the per-run `outdated` metric
    # (resolved/total of previously-reported findings) bucketed per day, plus
    # a per-category findings breakdown once findings carry `category`.
    acceptance_by_day: dict[str, dict] = {d: {"resolved": 0, "total": 0}
                                          for d in per_day}
    category_counts: Counter = Counter()
    for r in runs:
        o = r.get("outdated")
        if isinstance(o, dict):
            d = _run_date(r.get("ts"))
            if d in acceptance_by_day:
                res = _coerce_int(o.get("resolved"))
                tot = _coerce_int(o.get("total"))
                if res is not None and tot is not None and tot > 0:
                    acceptance_by_day[d]["resolved"] += res
                    acceptance_by_day[d]["total"] += tot
        findings = r.get("findings")
        if isinstance(findings, list):
            for f in findings:
                if not isinstance(f, dict):
                    continue
                cat = str(f.get("category") or "").strip().lower()
                if cat:
                    category_counts[cat] += 1
    acceptance_trend = [
        {"date": d, "resolved": v["resolved"], "total": v["total"],
         "rate": round(v["resolved"] / v["total"], 4) if v["total"] else None}
        for d, v in sorted(acceptance_by_day.items()) if v["total"]]
    findings_by_category = [
        {"category": c, "count": n}
        for c, n in sorted(category_counts.items(),
                           key=lambda kv: (-kv[1], kv[0]))[:12]]

    # Quality gate + ratings analytics (SonarQube parity): pass/fail/skip
    # counts over evaluated runs, a per-day gate trend, and the A-E rating
    # distribution per software quality. Absent fields -> quality=None.
    gate_counts: Counter = Counter()
    rating_counts = {q: Counter() for q in
                     ("security", "reliability", "maintainability")}
    gate_by_day: dict[str, dict] = {}
    for r in runs:
        gs = str(r.get("gate_status") or "").strip().lower()
        if gs in ("passed", "failed", "skipped"):
            gate_counts[gs] += 1
            d = _run_date(r.get("ts"))
            if d:
                slot = gate_by_day.setdefault(
                    d, {"passed": 0, "failed": 0, "skipped": 0})
                slot[gs] += 1
        ratings = r.get("ratings")
        if isinstance(ratings, dict):
            for q, counter in rating_counts.items():
                letter = str(ratings.get(q) or "").strip().upper()[:1]
                if letter in {"A", "B", "C", "D", "E"}:
                    counter[letter] += 1
    gate_evaluated = gate_counts["passed"] + gate_counts["failed"]
    quality = None
    if gate_counts or any(rating_counts[q] for q in rating_counts):
        quality = {
            "evaluated": gate_evaluated,
            "passed": gate_counts["passed"],
            "failed": gate_counts["failed"],
            "skipped": gate_counts["skipped"],
            "pass_rate": (round(gate_counts["passed"] / gate_evaluated, 4)
                          if gate_evaluated else None),
            "per_day": [{"date": d, **gate_by_day[d]}
                        for d in sorted(gate_by_day)],
            "ratings": {q: dict(sorted(rating_counts[q].items()))
                        for q in rating_counts if rating_counts[q]},
        }

    # Reaction learnings (R1.5): 👍/👎 signals captured from bot review
    # comments, counted per repo. kind="reaction" records only; other
    # learning kinds are feedback text, not votes.
    reactions = {"positive": 0, "negative": 0, "records": 0, "per_repo": {}}
    try:
        from pr_agent.algo.repo_memory import repo_memory_root
        from pr_agent.algo.feedback_store import iter_jsonl
        learn_dir = repo_memory_root() / "learnings"
        if learn_dir.is_dir():
            for jf in sorted(learn_dir.glob("*.jsonl")):
                repo = jf.stem
                for rec in iter_jsonl(jf):
                    if rec.get("kind") != "reaction":
                        continue
                    sent = str(rec.get("sentiment") or "").strip().lower()
                    if sent not in ("positive", "negative"):
                        continue
                    reactions[sent] += 1
                    reactions["records"] += 1
                    slot = reactions["per_repo"].setdefault(
                        repo, {"positive": 0, "negative": 0})
                    slot[sent] += 1
    except Exception:
        pass

    outcome_counts = Counter(
        (str(r.get("outcome") or "").strip().lower() or "unknown")
        for r in runs)
    per_outcome = [{"outcome": o, "count": n}
                   for o, n in sorted(outcome_counts.items(),
                                      key=lambda kv: (-kv[1], kv[0]))]

    error_counts = Counter()
    for r in runs:
        err = str(r.get("error") or "").strip()
        if err:
            error_counts[err[:160]] += 1
    top_errors = [{"error": e, "count": n}
                  for e, n in sorted(error_counts.items(),
                                     key=lambda kv: (-kv[1], kv[0]))[:10]]

    file_stats: dict[str, list] = {}
    for r in detail_runs:
        findings = r.get("findings")
        if not isinstance(findings, list):
            continue
        for f in findings:
            if not isinstance(f, dict):
                continue
            fname = str(f.get("file") or "").strip() or "(unknown)"
            stat = file_stats.get(fname)
            if stat is None:
                stat = [0, len(_SEVERITY_RANK)]
                file_stats[fname] = stat
            stat[0] += 1
            sev = str(f.get("severity") or "").strip().upper()
            rank = _SEVERITY_RANK.get(sev)
            if rank is not None and rank < stat[1]:
                stat[1] = rank
    findings_by_file = [{
        "file": fn,
        "count": st[0],
        "worst_severity": _SEVERITY_NAME.get(st[1]),
    } for fn, st in file_stats.items()]
    findings_by_file.sort(key=lambda a: (-a["count"], a["file"]))
    findings_by_file = findings_by_file[:15]

    # --- PR-closure resolution proxies -------------------------------------
    # __close__ records mark pull_request closed webhooks. There is no local
    # per-finding thread-resolution signal (finding lifecycle state lives in
    # the PR's hidden review-state marker, not in repo_memory), so v1 reports
    # honest proxies: for each distinct closed/merged PR we join the newest
    # successful review run and aggregate its finding total and score.
    # TODO(true-resolution): join finding_ids against review_finding_state
    # resolved markers (requires fetching PR review comments at close time).
    latest_success_by_pr: dict[tuple[str, str], dict] = {}
    for r in runs:  # newest first — first hit per PR is the latest success
        if not _run_is_success(r):
            continue
        repo_key = str(r.get("repo") or "").strip().lower()
        pr_key = str(r.get("pr") or "").strip()
        if repo_key and pr_key:
            latest_success_by_pr.setdefault((repo_key, pr_key), r)

    def _closure_key(c: dict) -> tuple[str, str]:
        return (str(c.get("repo") or "").strip().lower(),
                str(c.get("pr") or "").strip())

    merged_prs = closed_prs = 0
    reviews_on_merged = 0
    findings_on_merged: list[float] = []
    scores_on_merged: list[float] = []
    seen_closures: set[tuple[str, str]] = set()
    author_res: dict[str, dict] = {}
    for c in closures:
        outcome = str(c.get("outcome") or "").strip().lower()
        key = _closure_key(c)
        if not key[0] or not key[1] or key in seen_closures:
            continue
        seen_closures.add(key)
        if outcome == "merged":
            merged_prs += 1
        elif outcome == "closed":
            closed_prs += 1
        else:
            continue
        run = latest_success_by_pr.get(key)
        if run is None:
            continue
        if outcome == "merged":
            reviews_on_merged += 1
            findings_on_merged.append(float(_run_findings_total(run)))
            score = run.get("score")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                scores_on_merged.append(float(score))
            author = str(run.get("author") or "").strip()
            if author:
                agg = author_res.setdefault(
                    author, {"author": author, "merged_prs": 0,
                             "findings": [], "scores": []})
                agg["merged_prs"] += 1
                agg["findings"].append(float(_run_findings_total(run)))
                if isinstance(score, (int, float)) and not isinstance(score, bool):
                    agg["scores"].append(float(score))
    resolution = {
        "merged_prs": merged_prs,
        "closed_prs": closed_prs,
        "reviews_on_merged": reviews_on_merged,
        "avg_findings_on_merged": (
            round(sum(findings_on_merged) / len(findings_on_merged), 2)
            if findings_on_merged else None),
        # Mean merge-readiness score of the last successful review on each
        # merged PR (None when no merged PR carried a score).
        "score_on_merged": (
            round(sum(scores_on_merged) / len(scores_on_merged), 2)
            if scores_on_merged else None),
        "per_author": [{
            "author": a["author"],
            "merged_prs": a["merged_prs"],
            "avg_findings": round(sum(a["findings"]) / len(a["findings"]), 2),
            "avg_score": (round(sum(a["scores"]) / len(a["scores"]), 2)
                          if a["scores"] else None),
        } for a in sorted(author_res.values(),
                          key=lambda a: (-a["merged_prs"], a["author"]))[:10]],
    }

    # --- Token/cache usage --------------------------------------------------
    # Only runs carrying token fields contribute; records written before
    # usage tracking (or whose provider reported none) lack the keys and are
    # skipped, so `tokens` stays empty until real usage data exists.
    token_runs = [
        r for r in runs
        if any(isinstance(r.get(k), int) and not isinstance(r.get(k), bool)
               for k in _dash._RUN_TOKEN_FIELDS)
    ]
    tokens: dict = {}
    if token_runs:
        totals = {k: 0 for k in _dash._RUN_TOKEN_FIELDS}
        day_tokens = {d: dict.fromkeys(_dash._RUN_TOKEN_FIELDS, 0) for d in per_day}
        day_cost: dict[str, float] = {}
        model_tokens: dict[str, dict] = {}
        cost_total = 0.0
        has_cost = False
        for r in token_runs:
            day = _run_date(r.get("ts"))
            day_bucket = day_tokens.get(day) if day else None
            cost = r.get("cost_usd")
            cost_val = (float(cost) if isinstance(cost, (int, float))
                        and not isinstance(cost, bool) else None)
            for k in _dash._RUN_TOKEN_FIELDS:
                v = r.get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    totals[k] += v
                    if day_bucket is not None:
                        day_bucket[k] += v
            if cost_val is not None:
                cost_total += cost_val
                has_cost = True
                if day_bucket is not None:
                    day_cost[day] = day_cost.get(day, 0.0) + cost_val
            model = str(r.get("model") or "").strip()
            if model:
                mt = model_tokens.get(model)
                if mt is None:
                    mt = {"model": model, "runs": 0,
                          **dict.fromkeys(_dash._RUN_TOKEN_FIELDS, 0),
                          "cost_usd": 0.0, "has_cost": False}
                    model_tokens[model] = mt
                mt["runs"] += 1
                for k in _dash._RUN_TOKEN_FIELDS:
                    v = r.get(k)
                    if isinstance(v, int) and not isinstance(v, bool):
                        mt[k] += v
                if cost_val is not None:
                    mt["cost_usd"] += cost_val
                    mt["has_cost"] = True
        totals_out = dict(totals)
        if has_cost:
            totals_out["cost_usd"] = round(cost_total, 6)
        tokens["runs"] = len(token_runs)
        tokens["totals"] = totals_out
        tokens["per_day"] = [
            {"date": d,
             **{k: day_tokens[d][k] for k in _dash._RUN_TOKEN_FIELDS},
             **({"cost_usd": round(day_cost[d], 6)} if d in day_cost else {})}
            for d in sorted(day_tokens)
        ]
        per_model_tokens = []
        for mt in model_tokens.values():
            entry = {"model": mt["model"], "runs": mt["runs"]}
            entry.update({k: mt[k] for k in _dash._RUN_TOKEN_FIELDS})
            if mt["has_cost"]:
                entry["cost_usd"] = round(mt["cost_usd"], 6)
            per_model_tokens.append(entry)
        per_model_tokens.sort(key=lambda a: (-a["runs"], a["model"]))
        tokens["per_model"] = per_model_tokens[:20]
        # Per-stage breakdown (review/verify/business_logic/other) aggregated
        # from record["stage_tokens"]; absent on runs written before C2.
        stage_tokens: dict[str, dict] = {}
        for r in token_runs:
            stages = r.get("stage_tokens")
            if not isinstance(stages, dict):
                continue
            for stage, entry in stages.items():
                if not isinstance(entry, dict):
                    continue
                name = str(stage or "other")[:64]
                agg = stage_tokens.get(name)
                if agg is None:
                    agg = {k: 0 for k in _dash._RUN_TOKEN_FIELDS}
                    agg["calls"] = 0
                    stage_tokens[name] = agg
                agg["calls"] += int(entry.get("calls") or 0)
                for k in _dash._RUN_TOKEN_FIELDS:
                    v = entry.get(k)
                    if isinstance(v, int) and not isinstance(v, bool):
                        agg[k] += v
        if stage_tokens:
            tokens["per_stage"] = [
                {"stage": name, **stage_tokens[name]}
                for name in sorted(
                    stage_tokens,
                    key=lambda n: (-stage_tokens[n]["total_tokens"], n))[:20]
            ]
        prompt_total = totals["prompt_tokens"]
        if prompt_total > 0:
            tokens["cache_hit_rate"] = round(
                totals["cache_read_tokens"] / prompt_total, 4)
        # Cost/volume per PR — Graphite-style unit economics. Denominator is
        # distinct reviewed PRs (repo+pr pairs), not runs, so retriggers on
        # the same PR don't inflate the per-PR cost.
        unique_prs = {
            (str(r.get("repo") or "").strip().lower(),
             str(r.get("pr") or "").strip())
            for r in runs
            if str(r.get("repo") or "").strip() and str(r.get("pr") or "").strip()
        }
        n_prs = len(unique_prs)
        tokens["per_pr"] = {
            "prs": n_prs,
            "total_tokens": totals.get("total_tokens"),
            "tokens_per_pr": (round(totals["total_tokens"] / n_prs)
                              if n_prs and totals.get("total_tokens") else None),
            "cost_per_pr": (round(totals_out["cost_usd"] / n_prs, 6)
                            if n_prs and has_cost else None),
        }

    payload = {
        "reviews_total": total,
        "success_rate": round(successes / total, 4) if total else None,
        "successes": successes,
        "failures": total - successes,
        "findings_by_severity": severity,
        "findings_total": sum(severity.values()),
        "avg_duration_s": avg_duration,
        "latency": latency,
        "reviews_per_day": reviews_per_day,
        "top_repos": [{"repo": k, "count": v}
                      for k, v in repo_counts.most_common(10)],
        "model_usage": dict(model_counts.most_common()),
        "per_repo": per_repo,
        "per_author": per_author,
        "per_model": per_model,
        "per_command": per_command,
        "per_outcome": per_outcome,
        "top_errors": top_errors,
        "findings_by_file": findings_by_file,
        "findings_trend": findings_trend,
        "resolution": resolution,
        "tokens": tokens,
        "outdated": {
            "runs": outdated_runs,
            "resolved": outdated_resolved,
            "total": outdated_total,
            "rate": (round(outdated_resolved / outdated_total, 4)
                     if outdated_total else None),
        },
        "acceptance_trend": acceptance_trend,
        "findings_by_category": findings_by_category,
        "quality": quality,
        "reactions": reactions,
        "time": time.time(),
    }
    if compact:
        for k in ("per_repo", "per_author", "per_model", "findings_by_file"):
            payload.pop(k, None)
    resp = JSONResponse(payload)
    _dash._ttl_set(key, resp.body, ttl_s=_dash._ANALYTICS_TTL_S)
    return resp
