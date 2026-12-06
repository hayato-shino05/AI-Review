# Marketplace Readiness Assessment — AI-Review GitHub App

Date: 2026-12-05 · Branch: `main` · Scope: P2-5 (`research/atoz-feature-backlog.md`)
Status: **NOT READY** — several P0 blockers before a public Marketplace listing.

This is an honest gap analysis for listing the app on the GitHub Marketplace. It is
based on a direct audit of `pr_agent/servers/github_app.py`,
`pr_agent/git_providers/github_provider.py`, `pr_agent/servers/utils.py`,
`pr_agent/servers/ops_panel.py`, `pr_agent/servers/dashboard.py`,
`pr_agent/identity_providers/default_identity_provider.py`,
`pr_agent/algo/repo_memory.py`, `.secrets.toml` (key names only), and `deploy/`.

---

## 1. Current state audit

### Webhook handling (`pr_agent/servers/github_app.py`)

| Endpoint | Signature verified | Behavior |
|---|---|---|
| `POST /api/v1/github_webhooks` (`handle_github_webhooks`, line 223) | **Yes** — `get_body()` (line 265) rejects missing `x-hub-signature-256` (403), refuses to run at all if `GITHUB.WEBHOOK_SECRET` unset, and `verify_signature()` (`servers/utils.py:98`) uses `hmac.compare_digest` on the raw body. | Dispatches to `handle_request` in a background task. |
| `POST /api/v1/marketplace_webhooks` (`handle_marketplace_webhooks`, line 247) | **No** — deliberately bypasses signature check (comment lines 249–253). | Parses JSON, logs body, returns. No state changes, no API calls. |
| `GET /` (line 1085) | n/a | `{"status": "ok"}`. |
| `GET /retrigger` (line 1113) | Optional `RETRIGGER_TOKEN` env token; **open by default** — logs a one-time warning (lines 1122–1128). | Triggers `/review` on arbitrary `repo`/`pr` (bounded by slug regex + optional `AI_REVIEW_ALLOWED_REPOS`). |
| `GET /panel`, `GET /api/v1/logs/stream` (`servers/ops_panel.py:212,222`) | **No auth at all.** | Serves live log stream over SSE to anyone who can reach the port. |

### Events handled (`_dispatch_request`, lines 697–739)

- `pull_request_review` + `submitted` → re-review on `changes_requested` (author-type filtered via `GITHUB_APP.REVIEW_AUTHOR_TYPES`/`REVIEW_STATES`).
- `pull_request` actions `opened`/`reopened`/`ready_for_review`/etc. → auto commands (`handle_pr_actions`).
- `pull_request` + `synchronize` → incremental push review (opt-in `handle_push_trigger`).
- `pull_request` + `closed` → analytics only.
- `issue_comment` + `created` → `/review`, `/ask`, etc.; `edited` is a no-op.
- `pull_request_review_comment` is **captured for learnings** (`_capture_repo_learning`, line 321) on any `created` action, but command dispatch through `handle_comments_on_pr` is not designed for it.
- `check_run` payloads are referenced (`'check_run' in body` guards, `_check_run_provider`) but there is **no `check_run` webhook handler** — the comment at line 713 says "added inside handle_checks" yet no such function exists in this file.

Required GitHub App event subscriptions: `pull_request`, `issue_comment`, `pull_request_review`, `pull_request_review_comment`, and (for Marketplace) `marketplace_purchase`.

### Authentication (`git_providers/github_provider.py`)

- `GITHUB.DEPLOYMENT_TYPE=app` → `Auth.AppInstallationAuth(Auth.AppAuth(app_id, private_key), installation_id)` (lines 2193–2211). Uses PyGithub's `AppInstallationAuth`, which correctly mints **installation tokens** from the RS256 app JWT and caches/refreshes them — the JWT is never used for repo API calls. **Correct pattern.**
- `installation_id` comes from `starlette_context` per request (`context["installation_id"] = body["installation"]["id"]`, line 235) — multi-installation aware *in theory*.
- Secrets in `.secrets.toml` (names only): `[openai] key, api_base`; `[github] deployment_type, app_id, installation_id, webhook_secret, user_token, private_key`; `[config] model, fallback_models, ...`. `private-key.pem` also sits at repo root. **`user_token` is still configured** alongside app auth — a personal access token fallback that must not ship in a marketplace build.
- `private_key` is embedded as a multi-line PEM string in `.secrets.toml` — fine for self-host, but there is no documented per-installation secret model (there shouldn't be — one app, one key — but it must be called out in setup docs).

### GitHub API surface used (→ required App permissions)

- **Pull requests: Read & write** — post reviews, inline comments, reactions (`add_eyes_reaction`, `react_to_outcome`).
- **Issues: Read & write** — issue comments on PR conversation tab.
- **Contents: Read** — clones repos with the installation token embedded in the URL (`_prepare_clone_url_with_token`, line 2767).
- **Checks: Read & write** — `start_check_run`/`finish_check_run`/`update_check_run_progress` when `github.publish_as_check_run` is on (lines 872–1016).
- **Commit statuses: Read** (inferred) — review state markers and status checks.
- **GraphQL: Pull requests write** — `resolveReviewThread` mutation (lines 1463–1505, batched 20/call). Needs `pull_requests: write` GraphQL scope (covered by Pull requests RW permission).
- Metadata: read (implicit).

### LLM data flow (marketplace review risk — prominent)

- Configured model chain in `.secrets.toml`: `openai/openrouter/...` free-tier models via `api_base = http://127.0.0.1:20128/v1` — a **local 9Router proxy that forwards to OpenRouter `:free` models**. Fallbacks include NVIDIA Nemotron, Baidu Ernie, Google Gemma free endpoints.
- **PR diffs, file contents, PR titles/bodies, and comment text are sent to third-party LLM providers** (OpenRouter and whichever upstreams serve `:free` models). For a Marketplace listing this must be disclosed in a privacy policy and ideally in the listing description; free-tier `:free` routes may themselves log/train on data depending on provider terms — this is the single largest marketplace-review and user-trust risk.
- A single shared operator API key (`[openai] key`) serves all tenants; there is no per-installation BYOK path.

### Multi-tenancy / state

- `repo_memory/` is a **single shared root** (`pr_agent/algo/repo_memory.py:25–40`) with per-repo subdirs (`<owner>_<repo>/feedback.jsonl`, `learnings/`, `review_runs.jsonl`, `delta_state.json`, `failure_alerts.json`). Keying is by repo slug — no cross-repo leak *by design*, but all tenants share one filesystem, one process, and one LLM quota.
- Repo settings (`.pr_agent.toml` / `.github/pr_agent.toml` in the customer's repo) are fetched via the provider and applied with `apply_repo_settings` (`git_providers/utils.py:297`), which mutates Dynaconf settings. Request-scoped `context["settings"]` (deepcopy of `global_settings`, line 236) plus `_restore_per_directory_settings()` mitigate leakage, but any path that misses `context["settings"]` leaks one tenant's repo config into another tenant's review — the `/retrigger` handler comments (lines 1136–1141) explicitly acknowledge this hazard.
- `DefaultIdentityProvider.verify_eligibility` returns `ELIGIBLE` for **everyone** — any GitHub user can `/review`, `/ask`, `/improve` on any installed repo. There is no allowlist of users/orgs/teams.
- In-memory per-PR locks (`_pr_review_locks`, `_review_gate` concurrency cap of 3) and `_completed_webhook_deliveries` dedup are process-local — fine for correctness, but a restart drops queued work (P2-7) and multi-replica deployment would break coalescing/dedup.

### Single-tenant assumptions found

1. **`/retrigger` hardcodes `context["installation_id"] = 178546449` and `context["sender"] = "shino-review"`** (`github_app.py:1135–1136`). Any repo allowed by `AI_REVIEW_ALLOWED_REPOS` is retriggered *as the operator's own installation* — under marketplace multi-install this is broken (wrong installation token for other tenants' repos) and a confused-deputy risk.
2. **`/panel` + `/api/v1/logs/stream` are unauthenticated** (`ops_panel.py`) — live logs expose repo names, PR numbers, and log lines containing code/command context to anyone who can reach the port. Must be bound off public ingress or auth-gated before listing.
3. **Single webhook secret, single app keypair** — correct for one Marketplace app, but means the deployment is inherently single-app; fine, but docs must not suggest multi-app.
4. **`user_token` fallback** in `[github]` — if `deployment_type` ever flips to `user`, reviews run under one operator's PAT across all tenants. Must be removed/forbidden for marketplace builds.
5. **`AI_REVIEW_ALLOWED_REPOS` env allowlist** on `/retrigger` is the only tenant scoping anywhere; the app itself reviews *every* repo it's installed on with no per-installation opt-in.

---

## 2. Gap analysis — what Marketplace listing requires

GitHub Marketplace requirements (apps.github.com/marketplace/listing): working app with clear value prop, privacy policy URL, support contact/URL, terms of service (or GitHub's standard terms), listing assets (icon 128×128+, description ≤1024 chars, screenshots), webhook endpoint(s) that respond correctly, and no deceptive data practices. For OAuth/user-data apps: user authorization flow.

| Requirement | Status | Gap |
|---|---|---|
| Webhook signature verification | ✅ Implemented (HMAC-SHA256, constant-time) | None for PR webhooks. Marketplace webhook endpoint is unsigned — acceptable only because it's a no-op; must stay that way or get its own verification. |
| Installation tokens (not JWT for repo calls) | ✅ `AppInstallationAuth` used correctly | None. |
| Marketplace webhook events (`marketplace_purchase`) | ⚠️ Endpoint exists, handler is log-only no-op | Must handle `marketplace_purchase` (purchased/cancelled/pending_change) — at minimum ack 200 (already does), but should record install/uninstall for lifecycle management and support. |
| User authorization / OAuth flow | ❌ None — no `/login/oauth` callback, no user-token exchange, no "connect GitHub user" step | For a bot-only review app that acts on installation permissions, **no user OAuth is required** — but this must be a deliberate, documented decision. If any feature later needs user identity (e.g., per-user settings), OAuth + `user:email` scope review applies. |
| Permissions justification | ⚠️ Implicit | Listing form requires written justification per permission (Pull requests RW, Issues RW, Checks RW, Contents R, Metadata R). Contents read is needed for cloning — justify or scope down if diff-only review is possible. |
| Privacy policy + ToS URLs | ❌ None in repo | Must be published; **must disclose LLM data sharing** (OpenRouter/9Router, `:free` model providers) — see risk below. |
| Support contact / docs URL | ❌ None | Need public docs site or repo docs + support email/URL. |
| Listing assets | ❌ None | Icon, screenshots, description, category. |
| Data handling disclosure | ❌ Undocumented | Code/diffs leave the deployment to third-party LLMs. Free-tier `:free` OpenRouter routes may log prompts; operator's `[openai] key` is shared across tenants. This is the **highest marketplace-review risk**. |
| Rate-limit handling | ⚠️ Partial | `_is_github_rate_limit_error`/`RateLimitExceeded` handling exists in provider (lines 80–100, 418–421, 470, 503–539); secondary-rate-limit sleep at line 1601. No proactive `X-RateLimit-Remaining` budgeting across tenants; single shared installation-token pool per installation is fine, but the LLM gateway (9Router→OpenRouter free tier) is the real bottleneck — free tier rate limits are undocumented in repo and will fail under multi-tenant load. |
| Multi-tenant safety | ❌ Not safe today | See §1 single-tenant assumptions: hardcoded installation_id in `/retrigger`, unauthenticated log stream, open `/retrigger`, shared repo_memory root, no per-installation isolation or kill-switch. |
| Abuse / cost controls | ⚠️ Partial | Global concurrency cap (`max_concurrent_reviews=3`, lines 156–220) bounds LLM spend per process; per-repo `.pr_agent.toml` can raise it — a malicious/buggy tenant config could exhaust the shared LLM quota. No per-installation quota. |
| `check_run` webhook handler | ❌ Referenced but missing | If `check_run` events are subscribed for CI-failure-triggered reviews, the handler doesn't exist — subscribing would be dead weight; either implement or don't subscribe. |
| Marketplace webhook handling | ⚠️ No-op | Acceptable for v1 (GitHub only requires 2xx), but lifecycle events (install/uninstall/refund) should eventually drive provisioning/cleanup of `repo_memory/<repo>` dirs and billing state. |

---

## 3. Prioritized checklist

### P0 — blockers (must fix before submitting listing)

| # | Item | Location / effort |
|---|---|---|
| ~~P0-1~~ | **DONE (self-host)** — `/panel`, `/api/v1/logs/stream`, `/retrigger` now behind nginx `auth_basic`; app binds `PR_AGENT_HOST=127.0.0.1` so direct-IP access is closed. Marketplace builds still need the same treatment per-deployment. | `ops_panel.py`, `github_app.py` (`PR_AGENT_HOST`), nginx — S |
| ~~P0-2~~ | **DONE (code)** — installation_id now resolved via webhook-learned `repo_memory/installations.json` + GitHub API fallback, fails closed. `sender` still literal (log context only). Remaining for marketplace: require `RETRIGGER_TOKEN` non-optional. | `github_app.py` `_resolve_retrigger_installation_id` — M |
| P0-3 | **Privacy policy + data-flow disclosure** — publish URL disclosing: code/diffs/comments sent to LLM providers via OpenRouter (`:free` routes) and 9Router; what GitHub data is stored (`repo_memory/` per-repo dirs, learnings, run logs); retention/deletion; operator contact. Free-tier `:free` provider logging terms must be reviewed — if unacceptable, move to paid/keyed models before listing. | new `docs/privacy-policy.md` or hosted page — S (docs) + decision |
| P0-4 | **Per-installation data isolation decision** — `repo_memory/` is shared filesystem keyed by repo slug. **Slug→path sanitization DONE**: `repo_memory.safe_repo_stem()` (shared by `pr_feedback` `<owner>_<repo>/` dirs and `repo_learnings` `<owner>__<repo>.jsonl`) rejects `.`/`..`/separators, and `repo_memory.repo_memory_path()` fail-closes on any resolved path escaping the root. `review_run_store`/`circuit_state`/`delta_state` store repo as data, not paths — audited clean. **Remaining**: no cross-tenant `get_settings()` leakage audit, and no automatic uninstall→deletion (no `installation.deleted` handler exists). Manual flow: on uninstall, for each repo mapped to the `installation_id` in `repo_memory/installations.json`, delete `repo_memory/<owner>_<repo>/` and `repo_memory/learnings/<owner>__<repo>.jsonl`, then remove the repo's entries from `installations.json`. Optional future hook: env `SHINO_DELETE_REPO_MEMORY_ON_UNINSTALL` is **not implemented** (no webhook handler to attach it to). | `pr_agent/algo/repo_memory.py`, `tools/pr_feedback.py`, `algo/repo_learnings.py` — M |
| ~~P0-5~~ | **DONE (code)** — `SHINO_REQUIRE_APP_DEPLOYMENT` env flag (truthy: `1`/`true`/`yes`/`on`, default OFF): when set and `GITHUB.DEPLOYMENT_TYPE != 'app'`, `GithubProvider._get_github_client` raises `ValueError` before any auth branch (user_token fallback unreachable); `github_app` startup logs an error when the env is set but deployment isn't app. `deployment_type='app'` never consults `user_token` (separate `elif 'user'` branch). For marketplace builds: set `SHINO_REQUIRE_APP_DEPLOYMENT=1` and remove `user_token` from `.secrets.toml`. | `github_provider.py` (`REQUIRE_APP_DEPLOYMENT_ENV`, `_get_github_client`), `github_app.py` startup check — S |
| P0-6 | **Support contact + docs URL + listing assets** — icon (128×128), 3–5 screenshots, ≤1024-char description, category (Developer tools / Code review), support email/URL, docs covering install, permissions, `.pr_agent.toml` config, data handling. | `docs/`, assets — S |

### P1 — needed for a credible listing

| # | Item | Location / effort |
|---|---|---|
| P1-1 | **Handle `marketplace_purchase` events** — ack is already 200; add minimal lifecycle handling (log structured event, optional repo_memory provisioning note, uninstall cleanup hook). | `github_app.py:247–262` — S |
| P1-2 | **Permissions justification text** — written rationale per permission for the listing form (Pull requests RW: reviews/comments/thread-resolution; Issues RW: conversation comments; Checks RW: check-run publishing; Contents R: repo clone for context; Metadata R). Consider making Contents/Checks optional via config if listing review pushes back. | listing form + `configuration.toml` docs — S |
| P1-3 | **Per-installation abuse/quota controls** — global LLM concurrency cap exists but is process-global and tenant-config-overridable; add per-installation (or per-repo) review-rate limit and a documented "contact us to raise limits" story. | `github_app.py:_review_execution_slot`, settings — M |
| P1-4 | **Explicit decision: no user OAuth** — document that the app acts purely on installation tokens (bot identity `<app>[bot]`); if OAuth is later needed for user settings, that's a new permission review. | docs — S |
| P1-5 | **Rate-limit & LLM-gateway resilience doc/metrics** — GitHub side has retry/secondary-limit handling; the 9Router→OpenRouter `:free` path has no documented quota, timeout budget is 300s/call, and multi-tenant load will hit free-tier ceilings. Either provision paid fallback keys per deployment or document degraded-mode behavior. | `.secrets.toml` model config, `docs/` — M |
| P1-6 | **ToS / acceptable-use** — standard GitHub ToS acceptance or custom ToS URL; include no-training-on-customer-code clause *only if* the LLM path actually guarantees it (verify provider terms first — don't claim it blindly). | docs — S |

### P2 — nice-to-have

| # | Item | Effort |
|---|---|---|
| P2-1 | `check_run` webhook handler (subscribe only if CI-failure-triggered reviews are a feature) or remove dead references. | M |
| P2-2 | `pull_request_review_comment` command support parity (currently learnings-only). | M |
| P2-3 | Per-installation settings overrides (`repo_memory/dashboard_overrides.toml` is global today). | M |
| P2-4 | Marketplace webhook payload retention/audit log for support disputes. | S |
| P2-5 | Public status page / incident contact for webhook downtime (GitHub retries deliveries, but users see missing reviews). | S |

---

## 4. Verdict: is it safe for multi-user marketplace use today?

**No.** The core review pipeline is reasonably well-built (signature verification,
installation-token auth, per-PR coalescing, concurrency cap, delivery dedup), but
the deployment shell has single-tenant assumptions that are unsafe or broken under
multiple installations:

- `/retrigger` impersonates one hardcoded installation (`178546449`) — wrong
  credentials for any other tenant, and an open endpoint by default.
- `/panel` + log stream are unauthenticated.
- `DefaultIdentityProvider` makes every GitHub user eligible to spend the
  operator's shared LLM quota on any installed repo.
- `repo_memory/` and settings mutation assume one operator's repos; tenant
  isolation relies on conventions, not enforcement.
- All tenants share one LLM gateway key/quota with no per-installation limits.

**Minimum viable marketplace posture**: fix P0-1/P0-2/P0-5 (auth + impersonation +
deployment-type lockdown), publish P0-3/P0-6 (privacy + assets), decide the
per-installation isolation story (P0-4/P1-3), then submit. The LLM data-sharing
disclosure (P0-3) is the item most likely to draw reviewer scrutiny — resolve the
`:free` provider data-terms question *before* writing the policy, not after.
