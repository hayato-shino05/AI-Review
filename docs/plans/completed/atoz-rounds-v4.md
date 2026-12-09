# AtoZ Rounds v4 — SonarQube-inspired Upgrade Program

Branch: `feat/atoz-rounds-v4` (from `main` @ c5acaa8)
Protocol: `/atoz` — same contract as v3. Research target: SonarQube/SonarCloud.

## SonarQube feature map -> candidate ports

- Quality Gate: configurable pass/fail conditions on "new code" (bugs=0,
  vulnerabilities=0, security hotspots reviewed, coverage/duplication,
  rating thresholds) -> deterministic gate verdict per review.
- Issue taxonomy: BUG / VULNERABILITY / CODE_SMELL + severity
  BLOCKER..INFO + likelihood/impact + effort estimate.
- Security Hotspots: findings needing human review (not auto-bugs).
- New Code vs Overall: metrics scoped to changed lines only.
- Measures/Rules: per-rule (per-category) frequency dashboards.
- PR decoration: commit status + PR comment summary (already partially have).

## Contract (same as v3)
- Done: tested code on branch; pytest >= baseline 1132; node --check clean;
  docs synced; closing report [measured]. Out of scope: merge/deploy/push-ask.

## Round 1 — Quality Gate + A-E Ratings (delivered)

- `pr_agent/algo/quality_gate.py` (new): `sanitize_conditions`,
  `finding_metrics`, `evaluate_gate` (error-predicate semantics — gate fails
  when ANY condition true), `compute_ratings` (A-E per
  security/reliability/maintainability from worst severity),
  `gate_enabled`, `should_skip_small`, `resolve_conditions`,
  `describe_failure`. Built-in preset when enabled w/o conditions:
  `p0_count>0 or score<3.0`.
- `repo_review_config._sanitize`: `qualityGate` block
  `{enabled, conditions[], ignoreSmallPrs.maxHunks}`.
- `configuration.toml`: `quality_gate_enabled=false`,
  `quality_gate_ignore_small_max_hunks=0` (opt-in, zero default change).
- `pr_reviewer.py`: `_evaluate_quality_gate` after merge-readiness score;
  footer "Quality gate: PASSED/FAILED — …" + "Quality: Sec/Rel/Main" ratings;
  `_publish_review_commit_status` fails status on gate failure;
  `_auto_approve_block_reason` → "quality gate failed"; structured snapshot
  gains `quality_gate`/`quality_ratings`.
- `review_run_store`: `gate`/`ratings` params → `gate_status`,
  `gate_failed_count`, `ratings` on run records; `pr_agent.py` passes them.
- `dashboard.py`: `_normalize_run` passthrough + `_sanitize_ratings`.
- Web: artifact panel gate badge (pass/fail/skip) + `Q A/B/C` ratings meta +
  JSON export fields; i18n EN/VI; CSS `.art-gate-pass/-fail`.
- Tests: `tests/quality_gate_test.py` (16 tests). Suite: 1148 passed.

## Round 2 — Issue taxonomy + Security Hotspots + gate analytics (delivered)

- `quality_gate.py`: `issue_type()` maps findings to Sonar types —
  `vulnerability` (security flag/category), `bug` (bug/edge_case),
  `code_smell` (rest). New condition metrics `bug_count`,
  `vulnerability_count`, `code_smell_count`, `hotspot_count`.
- Security Hotspots: security finding with an explicit non-CONFIRMED
  verifier verdict counts as `hotspot_count` (needs human review);
  absent verification keeps benefit of the doubt.
- `dashboard.py` analytics: `quality` block — gate evaluated/passed/
  failed/skipped + pass_rate + per-day trend + A-E rating distribution
  per quality. `_normalize_run` already exposes the fields.
- Stats UI: "Quality gate" panel (pass rate, failed, skipped + rating
  distribution vchips), i18n EN/VI.
- Bugfix: `"" in "ABCDE"` is True in Python — empty rating letters leaked
  into records/analytics; switched all three checks to set membership.
- Tests: +3 quality_gate, +2 dashboard analytics. Suite: 1153 passed.

## Round 3 — Review-output surfacing (delivered)

- `pr_reviewer.py` imports `is_security_hotspot`; inline comment bodies
  gain a `· security hotspot` sub-tag; `_prepare_pr_review` computes
  `self._hotspot_count` from `finding_metrics`; footer appends
  "· N security hotspot(s) need review"; structured snapshot gains
  `security_hotspots`.
- Tests: +4. Suite: 1154 passed.

## Round 4 — Eval quality-gate rollup (delivered)

- `evals/runner.py`: `_extract_quality` reads `quality_gate` /
  `quality_ratings` / `security_hotspots` from the `--json-output`
  structured payload → per-case `{gate_status, gate_failed, ratings,
  security_hotspots}`.
- `quality` key propagated through `_run_pipeline_review` returns
  (timeout + success paths), `_run_case` result, and exception path.
- `_aggregate_quality` → run-level `summary.quality`:
  `{cases, gate_passed, gate_failed, gate_skipped, hotspots}` so
  `evals/compare.py` and history JSON carry gate pass-rate across cases.
- Tests: `TestExtractQuality` + `TestAggregateQuality` (+6). Suite:
  1159 passed.

## Round 5 — Hotspot section + issue-type footer + closeout (delivered)

- `quality_gate.py`: `hotspot_findings()` — compact `{file, line, header}`
  rows for hotspot surfacing (limit-capped; `hotspot_count` metric still
  reports the true total).
- `pr_reviewer.py`: `_prepare_pr_review` stores `_finding_metrics` +
  `_hotspot_findings`; review body gains a collapsible
  "⚠️ Security hotspots (N) — need human review" `<details>` section
  (`file:line — header` rows, cap 10); footer gains Sonar issue-type mix
  `· Issues: N bug/N vuln/N smell` (hotspots subtracted from vuln count
  to keep numbers disjoint).
- README quality-gate bullet documents hotspot section + issue mix.
- Tests: +1 quality_gate (`test_hotspot_findings_rows_and_limit`).
  Suite: 1160 passed.

## Remaining SonarQube candidates (backlog)

- ~~Issue taxonomy BUG/VULN/CODE_SMELL~~ done as derived metrics; visible
  per-finding type badge in markdown/footer still open.
- ~~Security Hotspots~~ done: gate metric + inline tag + dedicated
  collapsible section + footer count.
- New-code vs overall measures — partially via per-day gate trend.
- Coverage/duplication/complexity — NOT portable without external tools
  (deterministic-only constraint from research).

