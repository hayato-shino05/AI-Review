# Shino AI Review (PR-Agent Custom Engine)

Customized Qodo PR-Agent automated AI code reviewer, customized for tri-lingual review (`ja`, `vi`, `en`), GitHub App integration with RS256 token authentication, pixel-perfect benchmark formatting (Greptile PR Body review block + Cubic XML violation review summaries), and a hardened review pipeline: elite tri-lingual review instructions on every entry path, a second-pass finding verifier, confidence gating, fuzzy dedup, prompt-bound secret redaction, skip-unchanged fingerprinting, and a CI severity gate.

## Overview

Shino AI Review is a GitHub App webhook server built on FastAPI with `uvloop`/`httptools`, backed by a Rust native core (`libshino_native.so`), an OpenRouter `:free` model chain, and a 9Router model gateway. It reviews pull requests using a two-axis isolated audit (Standards vs Spec Conformance), a 3-layer skeptic filter, path-based rules discovery, linked issue context, calibrated confidence scoring, large-PR risk-priority chunking, and a generate→verify review loop. Reviews are published as persistent GitHub PR reviews with inline comments and an interactive retrigger badge.

## Architecture

- **FastAPI + uvloop/httptools**: async webhook server serving GitHub webhooks at `/api/v1/github_webhooks` and the `/retrigger` endpoint, run under gunicorn on port 3000 and proxied by nginx on port 80.
- **Rust Native Core** (`native_rust/` → `libshino_native.so` via `rust_accel.py`): ctypes wrapper with pure-Python fallback. Exposes `shino_score_file` (risk-priority scoring), `shino_estimate_tokens`, `shino_repair_yaml` (native YAML auto-repair), and `shino_extract_defs` (symbol/definition extraction).
- **9Router** (`model_routing.py` + `.secrets.toml` model chain): fail-fast fallback across OpenRouter `:free` models — primary `nemotron-3-ultra-550b-a55b:free`, then ernie-5.5-flash-preview, nemotron-3.5-super-vl, nemotron-3.5-lightning, nemotron-3-nano-omni-30b-a3b-reasoning (`model_weak` for cheap passes), gemma-4-31b-it, gemma-4-26b-a4b-it. `retry_same_model_on_timeout = false`; `model_routing.py` additionally routes small PRs to a cheaper primary model based on diff hunk/file limits.
- **Elite Review Upgrade** (`pr_agent/servers/review_upgrade.py`): `INSTRUCTIONS_VI/JA/EN` blocks — 4-tier triage, severity ladder, evidence labels, anti-false-positive invariants, engine-rendered YAML output contract — applied on every review entry path (webhook, `/retrigger`, CLI, Rust gateway) via `pr_agent/agent/pr_agent.py::_apply_review_upgrade_for_command`. Learned repo invariants are distilled from `repo_memory/<repo>/feedback.jsonl`, sanitized (untrusted label, instruction-override/role-spoof stripping) before injection.
- **Finding Verifier + Confidence Gating** (`pr_agent/algo/finding_verifier.py`, `pr_agent/tools/pr_reviewer.py`): a second cheap-model (`model_weak`) pass re-reads each key finding against the diff with a refute-first rubric, assigns per-finding confidence 0–1, drops REFUTED findings, and fails open on error (180s total deadline). Findings below `finding_confidence_threshold` (default 0.4) are demoted to `[Informational]` or dropped per `finding_confidence_action`.
- **Fuzzy Dedup** (`pr_agent/algo/fuzzy_dedup.py`, `inline_comment_dedup.py`): token-Jaccard ≥ 0.63, same file within ±40 lines, ≥ 4 shared tokens; `key_issue` vs `suggestion` fingerprint kinds never cross-suppress; every suppression is logged.
- **Diff Secret Redaction** (`pr_agent/algo/diff_redaction.py`): provider-key prefixes, quoted/unquoted secret assignments, Bearer tokens, credentialed connection strings, and PEM private-key blocks are replaced with `[REDACTED]` before diff text reaches the LLM; line-count preserving so hunk headers and line numbers stay valid. Applied at all prompt assembly points plus `pr_line_questions`.
- **Skip-unchanged + Circuit Breaker + Repo Memory** (`pr_agent/algo/review_fingerprint.py`, `circuit_state.py`, `repo_memory.py`): a content fingerprint of the PR's own diff (hunk headers and context excluded) skips auto-triggered reviews when nothing review-relevant changed — manual runs never skip. Per-model circuit breakers persist across processes via `$SHINO_CIRCUIT_STATE_FILE` (default `<repo_memory>/.circuit_state.json`); repo memory location resolves via `AI_REVIEW_REPO_MEMORY`.
- **Context Enrichment** (`shino_context_enricher.py`): path-based rules discovery (`.shino/rules.yaml`, `.coderabbit.yaml`, `.greptile/rules.md`), linked issue context (`Closes #N` → acceptance criteria), developer feedback learning (false positive / intentional suppression), calibrated confidence score (1/5 – 5/5), and real diff summary. Runs on both the single-shot and chunked review paths.
- **Chunked Reviews**: sequential chunk loop with an `<already_found_findings>` rolling summary (untrusted-labeled) so later chunks do not repeat earlier findings; `semantic_chunking` (default off) keeps import-linked files contiguous; Rust-native `shino_score_file` sorts files by risk.
- **Static Triage (opt-in, not yet wired)** (`pr_agent/algo/static_triage.py`): standalone linter triage module gated by `SHINO_STATIC_TRIAGE` (default off); 15 linter integrations (ruff, bandit, flake8, pylint, mypy, eslint, tsc, semgrep, phpcs, phpstan, shellcheck, rubocop, golangci-lint, clang-tidy, clang-format). Not yet integrated into the review pipeline.
- **CI Severity Gate** (`pr_agent/cli.py`): `SHINO_REVIEW_CI_GATE=off|findings|strict` maps review output to exit codes 0 (pass), 2 (actionable findings), 8 (hard fail / blocking severity). Default off.
- **3-Layer Skeptic Filter**: diff-line grounding / hallucination filter, overlap deduplication, chill/balanced/assertive profile noise filter, and developer suppression.
- **Herdr TUI Monitor** (`monitor.py`): live terminal dashboard showing service status, port health (3000/80/20128), active model, timeout, language, and recent review activity streamed from `pr-agent.log`.

## Core Features

- **Two-Axis Isolated Audit**: Axis 1 checks standards/clean code (12 Fowler Code Smells, 5-Question Test Gate); Axis 2 checks spec conformance (acceptance criteria, missing requirements, scope creep).
- **Elite Review Instructions Everywhere**: severity ladder ([BLOCKING]/[IMPORTANT]/[NIT]/[QUESTION]), 4-tier triage ([Actionable]/[Informational]/[Already-Addressed]/[False-Positive]), evidence labels ([measured]/[inferred]/[guess]), and an engine-rendered YAML output contract — injected for `vi`, `ja`, `en` on webhook, `/retrigger`, CLI, and the Rust gateway path.
- **Generate→Verify Loop**: a second cheap-model pass verifies each finding against the diff (refute-first), assigns calibrated confidence 0–1, and drops refuted findings before publishing; sub-threshold findings are demoted or dropped.
- **Structured XML Violation Tags**: machine-parsable `<review_findings>` blocks for AI coding subagent remediation handoff.
- **Review Loop Governance**: max 3 rounds hard stop, scoped commit review from round 2 onwards, batch review thread resolution via GitHub GraphQL aliases.
- **Large PR Risk-Priority Chunking**: Rust-native `shino_score_file` sorts files by risk so high-risk files are reviewed first; chunked runs carry a rolling prior-findings summary.
- **Skip-unchanged Reviews**: auto-triggered runs skip the LLM pass when the PR's own diff fingerprint is unchanged; manual runs always review.
- **Prompt Secret Redaction**: credential-shaped content is `[REDACTED]` before any diff text reaches a model provider.
- **Interactive Re-trigger Button**: SVG retrigger badge (dark/light mode) linking to `/retrigger` webhook endpoint.
- **CI Severity Gate**: `SHINO_REVIEW_CI_GATE` turns `pr-agent review` into a CI check with exit codes 0/2/8.
- **Tri-lingual Review**: `vi`, `ja`, `en` only.
- **GitHub App Auth**: RS256 token authentication via `private-key.pem`, webhook secret, app ID.

## Directory Structure

```
/opt/AI-Review/
├── pr_agent/
│   ├── algo/              # shino review engine: rust_accel, model_routing, shino_context_enricher, git_patch_processing,
│   │                      #   review_merge, finding_verifier, fuzzy_dedup, diff_redaction,
│   │                      #   review_fingerprint, circuit_state, repo_memory, static_triage, chunk_context, ...
│   ├── servers/           # webhook servers: github_app.py (FastAPI + /retrigger), review_upgrade.py (elite
│   │                      #   instructions + learned invariants), gunicorn_config.py, ...
│   ├── agent/             # PRAgent orchestration + CLI review-upgrade hook
│   ├── git_providers/     # GitHub/GitLab/Bitbucket/Azure DevOps providers
│   └── ...
├── native_rust/           # Rust native core (Cargo.toml, src/lib.rs, target/release/libshino_native.so)
├── rust_gateway/          # Rust webhook/retrigger gateway (spawns `pr-agent review` CLI)
├── skills/                # shino-review, architecture-standards, security-hardening skills
├── evals/                 # eval harness: runner.py, case_runner.py, judge.py, harness_eval.js, specs/, cases/
├── repo_memory/           # per-repo learned invariants + feedback.jsonl + .circuit_state.json
├── monitor.py             # Herdr TUI health dashboard
├── docs/                  # architecture.ja.md, skills-and-operations.ja.md, upgrade-notes.md
├── .secrets.toml          # runtime config (model chain, fallbacks, timeouts, GitHub app keys)
├── requirements.txt       # Python dependencies
└── README.md              # this file
```

## Installation & Running

```bash
# Create and activate virtual environment
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Build the Rust native core
cd native_rust
cargo build --release
cd ..

# Configure runtime
# Edit .secrets.toml with model, fallback models, timeout, language, and GitHub App credentials.
# Never commit real API keys or private keys.

# Run the webhook server
export PORT=3000
python3 -m pr_agent.servers.github_app
```

### systemd service

The service runs as `pr-agent.service` (enabled):

```ini
[Unit]
Description=Qodo PR-Agent Webhook Server
After=network.target

[Service]
Type=simple
ExecStart=/usr/sbin/chroot /opt/devbox /bin/bash -c "cd /opt/AI-Review && source venv/bin/activate && export PORT=3000 && exec python3 -m pr_agent.servers.github_app"
Restart=always
RestartSec=5
Environment=PORT=3000

[Install]
WantedBy=multi-user.target
```

Manage it with:

```bash
sudo systemctl start pr-agent
sudo systemctl status pr-agent
sudo journalctl -u pr-agent -f
```

### Health monitor

Run the Herdr TUI monitor for live health status:

```bash
python3 monitor.py
```

The dashboard shows service running state (PID, CPU, memory, uptime), port 3000 / nginx 80 / 9Router 20128 health, active model, fallback, AI timeout, language, and recent review activity from `pr-agent.log`.

### Re-trigger a review

Post a review comment with `@shino-review review` on a PR, or open the `/retrigger` webhook endpoint:

```text
/retrigger?repo=<owner>/<repo>&pr=<PR_NUMBER>
```

The retrigger button in the PR review summary (dark/light SVG badge) links to this endpoint.

## Configuration (`.secrets.toml`)

Sample structure (do not store real API keys or private keys here):

```toml
[config]
ai_timeout = 180
response_language = "vi"
model = "openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"
fallback_models = [
    "openai/openrouter/baidu/ernie-5.5-flash-preview:free",
    "openai/openrouter/nvidia/nemotron-3.5-super-vl:free",
    "openai/openrouter/nvidia/nemotron-3.5-lightning:free",
    "openai/openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "openai/openrouter/google/gemma-4-31b-it:free",
    "openai/openrouter/google/gemma-4-26b-a4b-it:free",
]
model_weak = "openai/openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"
custom_model_max_tokens = 28000
num_retries = 0
retry_same_model_on_timeout = false
max_skills_tokens = 10000

[openai]
key = "<REDACTED>"
api_base = "http://127.0.0.1:20128/v1"

[github]
deployment_type = "app"
app_id = 5611054
webhook_secret = "<REDACTED>"
user_token = ""
private_key = """
-----BEGIN RSA PRIVATE KEY-----
<REDACTED>
-----END RSA PRIVATE KEY-----
"""

[pr_reviewer]
inline_key_issues = true
persistent_inline_comments = true
final_update_message = false
enable_large_pr_chunking = true
max_number_of_calls = 5
num_max_findings = 6
finding_verification_enabled = true
finding_verification_batch_size = 15
finding_verification_timeout_seconds = 120
finding_verification_total_timeout_seconds = 180
finding_confidence_threshold = 0.4
finding_confidence_action = "demote"
chunk_prior_findings_summary = true
semantic_chunking = false
enable_review_skip = true

[skills]
enabled = true
paths = ["/opt/AI-Review/skills", "skills"]
max_skills_tokens = 8000
```

Replace `<REDACTED>` values with actual credentials at runtime only. Never commit real keys.

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `SHINO_REVIEW_CI_GATE` | `off` (then `[config].ci_gate`) | `off`/`findings`/`strict` — map `review`/`review_pr` output to exit codes 0/2/8. `SHINO_REVIEW_SCORE_FLOOR` (default 50) sets the hard-fail score floor. |
| `SHINO_OPENROUTER_DATA_COLLECTION` | `deny` | OpenRouter `provider.data_collection` policy sent with requests; `allow` opts in to provider training use. |
| `SHINO_LLM_NUM_RETRIES` | falls back to `[config].num_retries`, then `1` | Per-call client retries; caps LiteLLM client retries so they do not multiply the handler retry loop. |
| `SHINO_STATIC_TRIAGE` | `off` | Opt-in linter triage (`pr_agent/algo/static_triage.py`); not yet integrated into the review pipeline. Companion knobs: `SHINO_STATIC_TRIAGE_TOOLS`, `_TIMEOUT`, `_BUDGET`, `_MAX_FILES`, `_MAX_FINDINGS`, `_PROMPT_CHARS`, `_LINE_TOLERANCE`, `_OVERLAP`. |
| `AI_REVIEW_REPO_MEMORY` | repo-relative `repo_memory/` | Root directory for per-repo `feedback.jsonl` learned invariants and `.circuit_state.json`. |
| `SHINO_CIRCUIT_STATE_FILE` | `<repo_memory>/.circuit_state.json` | Persistent per-model circuit-breaker state file. `SHINO_CIRCUIT_PERSIST=0` disables persistence. |

## Evaluation (`evals/`)

- `evals/runner.py` — daily eval: runs each corpus case through the real pipeline (`pr_agent/cli.py --diff-file ... review`, plain-diff provider) and writes `evals/history/eval-*.json`.
- `evals/case_runner.py` — single-case bridge used by the Node engine.
- `evals/harness_eval.js` — judged driver for `evals/specs/ai-review-pipeline.json`; injects a judgeFn that calls the local gateway, writes `evals/runs/<ts>/summary.json`.
- `evals/specs/` — structural invariant suites pinning the upgrade modules (model chain, review hook, verifier, fuzzy dedup, diff redaction, wiring); executed by the external eval engine (`/opt/devbox/root/.claude/evals/runner.js`, referenced by `harness_eval.js`). `evals/cases/` + `evals/corpus/` hold the diffs and ground truth.
