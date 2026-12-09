# AI-Review Eval Harness

Proof mechanism for the review pipeline (see PLAN.md "proof-gated" rule).
Two complementary harnesses live here:

- `runner.py` — **real-pipeline eval**: runs each corpus case through the actual
  production review path (`pr_agent/cli.py review` via the plain-diff provider,
  real prompt assembly, token budget, LLM call through the 9Router gateway) and
  scores the output with an LLM judge (`judge.py`). Writes one JSON summary per
  run to `history/eval-<timestamp>.json`.
- `case_runner.py` + `harness_eval.js` + `specs/` — **spec/case engine**: runs
  named specs whose assertions are judged by the local gateway; artifacts land
  in `runs/<timestamp>/` (`summary.json`, `metrics.json`, `gate.json`).

## runner.py modes

| Flags | Behavior |
| --- | --- |
| *(none)* | Full real-pipeline run; prints summary JSON; non-zero violations create a GitHub issue via `alert.py`. |
| `--dry-run` | Same, but never creates the GitHub issue. |
| `--no-llm` | Validates corpus diffs against the real unidiff parser only — zero LLM calls, no history write. |
| `--case ID` | Run a subset of cases (repeatable). |
| `--corpus NAME_OR_PATH` | Corpus to run: `default` (`corpus/review_cases.json`, 4 cases), `hard` (`corpus/review_cases_hard.json`, 31 cases), `dimension` (`cases/dimension_cases.json`), `extra` (`cases/extra_cases.json`), or a path to any corpus JSON. Non-default corpora are tagged with their `corpus` key in history and are **excluded from `--check-baseline` gating** unless `--gate` is passed. |
| `--gate` | Force baseline gating (`--check-baseline`/`--update-baseline`) for a non-default corpus. |
| `--tier smoke\|standard\|hard` | Run only cases carrying that `tier` in the corpus JSON (cases without `tier` count as `standard`). The summary reports per-tier pass rates under `tier_stats`. |
| `--model MODEL` | Override `config.model` for the review pipeline (model-comparison runs); the configured fallback chain still applies on failure. The requested model is recorded in `config.model`, and each result's `model` field carries the model the pipeline actually used (post-fallback). |
| `--check-baseline` | After the run, compare summary metrics vs `baseline.json["metrics"]`; exit 1 on regression. |
| `--update-baseline` | Rewrite `baseline.json["metrics"]` from the run just completed (intentional upgrades). |

Every history file (`history/eval-<timestamp>.json`) records top-level
`run_at`/`timestamp`, `mode`, `git_sha` (short SHA), `corpus` (canonical key),
`config` (full snapshot incl. `git_commit`, plus `model`/`tier` when those
flags were used), `results`, `tier_stats` (per-tier pass rates), `tokens`
(run-level token/cost totals), `avg_tokens_per_case` (mean total tokens over
cases with usage; `null` when none reported) and `stage_tokens` (run-level
per-stage token aggregate over `results[].stage_tokens`), and — for
real-pipeline runs — `flaky_cases`:
ids whose verdict flipped (PASS→FAIL **or** FAIL→PASS) vs the most recent
prior run of the same corpus, with `flaky_count` alongside. Flipped results
are also marked in place (`"flaky": true`, `"prior_verdict"`). Detection is
deliberately deterministic: newest prior same-corpus run only, exact verdict
comparison, no score thresholds.

### Per-case tokens, cost & model

Each `results[]` entry carries `token_usage` (prompt/completion/total tokens
from the pipeline's `--json-output` usage block), `judge_usage` (token usage
reported by the judge call, when the gateway returns it), `cost_usd` and
`model` parsed from the pipeline's run-details footer — the runner invokes the
CLI with `--config.output_run_details=true --config.output_run_cost=true` for
exactly this purpose. `case_runner.py` surfaces the same data to the spec
engine as `tokens`/`cost_usd`/`model` payload fields.

### Model comparison

Run the same corpus under different models, then diff the history files:

```sh
python evals/runner.py --dry-run --model openrouter/model-a
python evals/runner.py --dry-run --model openrouter/model-b
python evals/compare.py evals/history/eval-<a>.json evals/history/eval-<b>.json
# or label rows explicitly:  python evals/compare.py modelA=evals/history/eval-<a>.json ...
```

`evals/compare.py` (stdlib only) prints a markdown table — run, model, cases,
pass rate, recall, judge score, avg tokens, avg duration, cost, flaky count —
or JSON with `--json`; `--out FILE` writes to disk. It reads any runner.py
summary JSON, including legacy history files (missing fields render as `—`).

Requires the 9Router gateway reachable at `127.0.0.1:20128` (see `judge.py`)
for real-pipeline and judge calls. Per-case timeout: `EVAL_CASE_TIMEOUT_SECONDS`
(default 480s).

## baseline.json — regression gate

`baseline.json` has two independent sections:

- `suites` / `specs` / `cases` — spec-hash snapshot consumed by the external
  Node eval engine (`--diff` gate); **do not hand-edit**, regenerate via that
  engine.
- `metrics` — the regression baseline for `runner.py --check-baseline`.

`metrics.values` is seeded from the best/latest passing real-pipeline history
run. Currently gated metrics and tolerances:

| Metric | Direction | Tolerance | Meaning |
| --- | --- | --- | --- |
| `recall_rate` | min | 0.05 | P1 recall must not drop > 0.05 |
| `average_judge_score` | min | 0.30 | mean judge `overall` must not drop > 0.3 |
| `false_positives` | max | 0 | any increase in clean-case false alarms fails |
| `total_p1` | min | 0 | P1 corpus coverage must not shrink |
| `avg_tokens_per_case` | max | 3000 | mean total tokens/case must not rise > 3000 (skipped until baseline regenerated) |

A run **fails the gate** (exit 1) when any metric regresses beyond its
tolerance. `tolerances` in `baseline.json` override the runner defaults
(`GATE_METRICS` in `runner.py`). Metrics that are `None` in a run (e.g.
`--no-llm`) are skipped.

### Judge calibration & corpus notes (2026-12)

- `judge.py` gained an anti-ceiling guard: rubric rules 5–6 require the judge's
  `reason` to cite concrete diff evidence (file/function/line), and
  `apply_evidence_cap()` deterministically caps `overall` at 4.0 for PASS
  verdicts scoring ≥ 4.5 with no evidence in `reason` (clean-control ground
  truths exempt). This intentionally lowers `average_judge_score` vs the old
  all-5.0 runs — **regenerate the baseline** (`--dry-run --update-baseline`)
  after the next real-pipeline run before treating score deltas as regressions.
- `false_positives` now counts every case with `severity: "none"` (previously
  only the literal id `CLEAN-CODE-01`), so the hard corpus's clean traps
  (FP-XSS-01, CLEAN-GO-01, CLEAN-PY-01) are measured too.
- `corpus/review_cases_hard.json` grew 15 → 24 cases: JS async lost-update,
  SQLi via ORDER BY interpolation, IDOR/authz bypass, Go `sql.Rows` leak,
  ReDoS, TS off-by-one, Go nil-deref, plus 2 clean FP-trap cases.
- `corpus/review_cases_hard.json` grew 24 → 31 cases (2026-12): new bug
  classes not previously covered — `JAVA-INT-OVERFLOW-01` (int overflow
  wrapping to a small positive that bypasses a money cap),
  `PHP-DESER-01` (`unserialize` on a client cookie → object injection),
  `GO-TOCTOU-01` (`os.Stat`→`os.Open` race + `..` path traversal),
  `PY-HANDLE-01` (bare `open()` regressing a `with` block → fd leak),
  `PY-UTF8-01` (UTF-8 byte-slice decode without error handler →
  `UnicodeDecodeError` on split codepoints), `PHP-XXE-01`
  (`LIBXML_NOENT|LIBXML_DTDLOAD` on untrusted XML → file read/SSRF), and
  `CLEAN-TIMING-01` (correct `timingSafeEqual` webhook check — new FP
  trap). All new cases carry a `bug_class` label; existing cases were
  backfilled with one too. `bug_class`/`tags` are optional schema keys —
  `runner.py` ignores unknown keys and now echoes both into each history
  `results[]` entry for per-class recall analysis.
- History files (`history/eval-*.json`) now include a top-level `config`
  object: corpus path + case count, `dry_run`/`no_llm`, per-case timeout,
  recall/FP/score thresholds, judge model, git commit SHA, and
  `shino_review_passes`/`eval_case_timeout_seconds` env overrides when
  set. Dashboard `_eval_summary` reads only named top-level fields, so the
  extra section is backward compatible.

### Updating the baseline

Only after an intentional, reviewed quality change:

```sh
python evals/runner.py --dry-run --update-baseline
```

This rewrites `metrics.values`/`updatedAt` from the latest run and preserves
everything else in the file. Commit the updated `baseline.json` with the change
that justified it.

## CI

`.github/workflows/eval.yml` runs on the self-hosted `ai-review` runner:

- **Nightly** (`17 2 * * *` UTC): real-pipeline run with `--check-baseline`.
  A regression fails the workflow; history is uploaded as an artifact either way.
- **Manual** (`workflow_dispatch`): `mode` input = `real-pipeline` (gated, same
  as nightly) or `no-llm` (parser-only smoke, no external calls).

Note: `runner.py` exit code reflects only the baseline gate. The absolute
thresholds (`RECALL_THRESHOLD`/`FP_THRESHOLD`/`SCORE_THRESHOLD` → `violations`)
still drive the GitHub-issue alert path and are suppressed under `--dry-run`.
