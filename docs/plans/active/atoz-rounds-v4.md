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

## Remaining SonarQube candidates (backlog)

- Issue taxonomy BUG/VULN/CODE_SMELL + likelihood/impact/effort fields.
- Security Hotspots concept (needs-review-not-bug findings).
- New-code vs overall measures (per-file/per-rule frequency dashboards).
- Coverage/duplication/complexity — NOT portable without external tools
  (deterministic-only constraint from research).

