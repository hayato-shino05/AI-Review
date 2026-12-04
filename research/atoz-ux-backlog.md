# AtoZ UX backlog — Shino Review ops console

Date: 2026-02-27 · Branch: `feat/atoz-overhaul` · Scope: `web/` SPA + `pr_agent/servers/dashboard.py` API
Benchmark: Cubic (cubic.dev), Linear, Vercel, GitHub. Constraint: Operate-mode — one accent, one family, density as design, no decoration that doesn't carry information.

The console's object model is wrong for the primary job. Reviews are events
parsed from a log tail (`/api/dashboard/activity`, `dashboard.py:162`), not
first-class objects with findings. Cubic's model — a PR inbox where each row
is a review with status, findings, and a diff — is the correct IA for an
AI-review ops console. Every gap below is scored against that.

---

## 1. Information architecture — inbox-first vs tab-per-screen

**Recommendation: keep tabs as the nav shell, but make Reviews an inbox, not an
event feed, and promote queue/circuit health into it.** The tab-per-screen
shell itself is fine (matches Vercel's project→tab model and is cheap), but the
Reviews tab currently shows raw log lines (`app.js:447-457`) where the user
needs PR-grouped review objects.

| Item | Problem | Reference | Implementation | Effort | Priority |
|---|---|---|---|---|---|
| PR inbox on Reviews tab | A review = many log lines; user can't answer "what happened to PR #N" without filtering | Cubic PR inbox (one row per review, status rail); GitHub notifications inbox | Group `_rvEvents` (`app.js:423-459`) by `repo+pr` into rows: repo, PR, latest status (running/queued/failed/done), last event time, error badge, retrigger action. Status derived from existing fields: `command`, `level`, elapsed. Row click → detail (see item 2). Keep flat-event view as a secondary "raw" toggle or move to Stream-adjacent panel | M | **P0** |
| Queue items link to inbox rows | Now tab queue (`renderQueue`, `app.js:343`) is a dead-end table; repo/pr shown but not clickable | Linear: any entity reference navigates | Make `th.repo`/`th.pr` cells in `renderQueue` anchor to `#/reviews?q=<repo> #<pr>` — deep link already works via `params.get("q")` (`app.js:405`) | S | **P0** |
| Rename "Now" semantics | "Now" mixes service health + queue + breakers + event tail; breakers/chain are context, not "now" | Vercel: Observability vs Deployment split | Keep as-is but tighten: queue panel becomes "In flight" and gains a link "all reviews →" to the inbox. No new tab | S | P1 |

## 2. Missing screens

**Recommendation: add a review-detail route (`#/reviews/<repo>/<pr>`) — this is
the single highest-value missing screen.** Cubic's whole product is the review
detail; ours is invisible.

| Item | Problem | Reference | Implementation | Effort | Priority |
|---|---|---|---|---|---|
| Review detail route | Cannot see findings, severity, file/line, evidence, or verification verdict for a given PR | Cubic review detail + grouped diffs; GitHub PR "Files changed" | New route in `route()` dispatch (`app.js:279`), `renderReviewDetail(repo, pr)`. Data sources, in order of feasibility: (a) filter `_rvEvents` by repo+pr — free, shows timeline+commands; (b) `repo_memory/<owner_repo>/feedback.jsonl` — check whether finding verdicts are persisted there; (c) GitHub API for the review comment the bot posted (needs token — may not be available server-side; verify). If no local findings store exists, **backend work is required**: persist per-review findings JSON under `repo_memory/<repo>/reviews/` in `pr_reviewer.py`/`finding_verifier.py` | L | **P0** (UI part M if (a)+(b) suffice; L if persistence needed) |
| Findings severity rail | No severity distribution anywhere — `num_max_findings`, verifier kept/dropped exist in data but aren't surfaced per review | Cubic status rail (P0/P1/P2 counts per PR); Linear label counts | On inbox rows and detail view: severity counts from parsed finding lines or verifier stats. Requires the findings data from item above | M | P1 |
| Rules/memory viewer | `learnings_enabled`, `repo_memory/learnings/`, `feedback.jsonl`, spec suites are all invisible — user can't audit what the reviewer "knows" | Cubic AI Wiki / memory panel; GitHub repo settings | New tab or Settings sub-panel: list `repo_memory/learnings/*` files + `feedback.jsonl` tail + `.circuit_state.json` raw. New endpoint `/api/dashboard/memory` in `dashboard.py` reading the same paths `_SETTINGS_GROUPS`-style whitelist | M | P1 |
| Per-repo analytics | No way to compare repos: which repo generates most errors, longest reviews, most findings | Vercel per-project analytics; Linear team filters | Derivable from `/activity` events (`repo` field already parsed, `dashboard.py:153`) + eval runs. Add `?repo=` aggregation endpoint or compute client-side; add repo filter dropdown to Reviews toolbar | M | P1 |

## 3. Data viz derivable today (no new instrumentation)

All from: log tail parse (`_parse_log_events`), `evals/history/*.json`
(`/api/dashboard/eval`), `repo_memory/.circuit_state.json` (`/api/dashboard/circuits`).

| Item | Problem | Reference | Implementation | Effort | Priority |
|---|---|---|---|---|---|
| Error/warning rate over time | `stat.errors` (`app.js:327`) is a point-in-time tail count; can't see if errors are trending | Vercel Observability error rate chart; Linear cycle analytics | Extend `_parse_log_events` to bucket events by minute over the 512KB tail; render as the existing `.bars` component (`app.js:494-499`) on Now tab. No schema change — `ts` already parsed (`dashboard.py:150`) | M | P1 |
| Queue wait time | `th.elapsed` only shows running reviews; queued time invisible | GitHub Actions queue times; Linear SLA | `queue` endpoint lacks timestamps — `github_app._pr_review_locks` entries would need `enqueued_at`; small backend add, then show "waiting X" column | S (backend) + S (UI) | P1 |
| Model latency / timeout / fallback rate | Breaker `kind` (server vs quota) is shown but no rate of fallback usage or timeouts per model | Vercel function metrics; Cubic model health | Log messages for model calls/fallbacks are already in the tail — grep-check which message patterns exist (e.g. "fallback", "timeout") and bucket them like error rate. If patterns are sparse, mark as "needs instrumentation" and skip | M | P2 |
| Findings-by-severity over time | No severity data exists locally at all (see item 2) | Cubic findings analytics | Blocked on findings persistence; if item 2 detail is built, this becomes an aggregate panel on Benchmark or a new Analytics section | L | P2 |

## 4. Interaction

| Item | Problem | Reference | Implementation | Effort | Priority |
|---|---|---|---|---|---|
| Command palette (⌘K) | 6 tabs + filters + retrigger = discoverability is poor; only shortcut is `r` (`app.js:765-767`) | Linear ⌘K, Vercel ⌘K, GitHub command bar | Vanilla `<dialog>`/overlay in `app.js`: fuzzy-match over nav routes, saved filter presets, "retrigger <repo> #<pr>", "go to Stream", language toggle. ~150 lines, no deps | M | **P0** |
| Keyboard navigation on tables | Can't move between inbox rows/retrigger without mouse | GitHub PR list `j/k`, Linear `j/k` | `keydown` handler: `j/k` row focus, `enter` open, `r` already reloads — repurpose to "retrigger focused row" on Reviews, keep reload on `R`? Careful: `r` is taken. Use `x` or keep `r`=reload and add `R`? Simplest: `j/k/enter` only | S | P1 |
| Saved filters | Reviews `?q=` is free-text only; users retype "repo:kondate level:ERROR" daily | Linear saved views; GitHub search qualifiers | Parse `q` into qualifiers client-side (`repo:`, `level:`, `pr:`); persist last-used filter per tab in `localStorage` (pattern already used for `ui_lang`, `app.js:170`) | S | P1 |
| Deep-link extension | Hash router supports `#/route?q=` but detail routes and filter state aren't normalized — `history.replaceState` on filter input (`app.js:416`) works, but tab state (eval range, log filter) is lost on reload | Vercel/GitHub URL-state convention | Formalize: all view state → query params; `renderReviews` already reads `params`; extend to `renderEval` (range), log filter (maybe not — ephemeral). Document in route table | S | P1 |
| Real-time beyond logs | Queue/circuit/overview poll at 10-20s; a review finishing shows stale "running" for up to 20s | Cubic live status rail; Linear realtime | `/api/v1/logs/stream` SSE already exists (`app.js:716`) — add a second lightweight SSE or piggyback: emit queue-change events server-side when `_pr_review_locks` mutates; client re-fetches `/queue` on event instead of polling | M | P1 |
| Row-level loading/error states | `loadOverviewData` failure only shows errBox in panels not yet loaded (`app.js:315-319`); stale data silently persists | Vercel: stale-data indicator | Add "updated Xs ago" timestamp per panel (`data-loaded` already tracked) + dim stale data on poll failure | S | P2 |

## 5. Visual/craft upgrades (Operate-mode legal — information only)

Ranked by scannability-per-pixel. All use existing tokens in `app.css`; no new colors, no icons-as-decoration.

1. **Severity as text+weight, not pills** — findings/review rows should prefix `P0`/`P1`/`P2` in `.st` colors already defined (`--err`/`--warn`/`--text-3`). Currently zero severity surfacing exists. (Depends on item 2 data; if unavailable, use log `level` consistently — already done.)
2. **Tabular-nums + right-align all numeric columns** — `.num` class exists (`app.css:42`) but `th.elapsed`, counts, durations are mixed alignment; enforce `.num` on every numeric `td` in `app.js` tables for column scanning (GitHub/Vercel convention).
3. **Density toggle is wrong direction — instead: consistent row height** — `.tbl td` padding 9px (`app.css:140`) vs `.breaker` 8px vs `.stat` 14px; pick one rhythm (10px) so tables scan as one grid. S effort, pure CSS.
4. **Sticky table headers on long lists** — Reviews capped at 80 rows (`app.js:449`), eval ledger 40; `position: sticky` on `.tbl th` inside `.panel` costs nothing and prevents header loss on scroll (Linear does this).
5. **Accent discipline audit** — `--accent` currently marks: brand dot, active nav underline, latest eval bar, toast border, primary button, `::selection`. That's already disciplined; the one violation risk is adding severity colors as new hues — keep severity on existing `--err/--warn/--text-3` ramp. No change needed; document as constraint for future work.

## 6. i18n completeness audit

`I18N` covers en/vi for all *visible labels*, but the following remain
**hardcoded English regardless of locale**:

| Location | String(s) | Note |
|---|---|---|
| `app.js:331-337` (`renderStats`) | Stat tooltips: "Wall-clock time since the service process started", "Reviews in flight plus reruns…", "Models currently in circuit-open cooldown…", "ERROR/CRITICAL lines counted in the tail…" | `title=` attributes, visible on hover |
| `app.js:373-375` (`renderBreakers`) | "Circuit open: model is in cooldown…", "Circuit closed: model is healthy", kind tooltip | `title=` attributes |
| `app.js:384-385` (`renderChain`) | "Primary model — first choice…", "Fallback N — used when earlier models fail" | `title=` attributes |
| `app.js:453,511-515,599` | Column `title=` explanations ("Pull request number parsed from the webhook api_url", "Fraction of seeded true-positive bugs…", etc.) | `title=` attributes |
| `app.js:197-201` | `LVL_TITLES` — "Informational log", "Something degraded…", "Operation failed — check Stream tab" | Comment says "English only, per UI policy" — **policy decision, flag for confirmation**; if policy is VI parity, these need keys |
| `app.js:622,624-668` | `SETTING_FALLBACK` + all 40 `SETTING_HINTS` strings | Entire settings tooltip layer is EN-only; largest gap |
| `app.js:408` | `aria-label="Filter reviews"` | Screen-reader only |
| `app.js:599` | `★` "Best recall" marker + `title=` | Symbol is locale-neutral; title needs key |
| `index.html:14-19` | Nav `title=` attributes ("Service health, queue, breakers" etc.) | Static HTML, outside `data-i18n` mechanism — needs `data-i18n-title` support or JS pass |
| `index.html:26,28` | `title="Green = API reachable…"`, `title="Reload view (R)"` | Same static-HTML gap |

Also: `fmtDelta`, `fmtDur` units (s/m/h), "pt" suffix (`app.js:569`) are
locale-neutral-ish but VI convention may prefer different formatting —
low priority. `t()` falls back to key name on miss (`app.js:174`), so any new
key added to `en` without `vi` silently shows English — add a dev-time check
or test asserting key parity between `I18N.en` and `I18N.vi`.

---

## Priority summary

**P0**
1. PR inbox grouping on Reviews tab (`app.js:404-459`) — the object model fix.
2. Review detail route `#/reviews/<repo>/<pr>` — requires findings data decision (persist locally vs GitHub fetch); biggest single win, also unblocks severity rail + findings-over-time.
3. Queue→inbox deep links (`app.js:343-361`) — S effort, makes Now actionable.
4. ⌘K command palette — discoverability for an ops console used daily.

**P1**: per-repo filter/analytics, error-rate-over-time chart (derivable now),
saved filter qualifiers, SSE-driven queue updates, memory/learnings viewer,
`j/k` nav, URL-state normalization, i18n tooltip/`SETTING_HINTS` audit.

**P2**: model latency/fallback rates (may need instrumentation), findings-by-severity
trend (blocked on P0 detail data), stale-data indicators, density rhythm pass.

## Explicitly rejected (decoration, not information)

- New accent colors, gradients, icon tiles, sparklines without axes meaning,
  dark/light theme toggle, card-grid "dashboard-ification" of the stats strip.
- A separate "Analytics" tab before the inbox exists — analytics on data the
  user can't drill into is noise (Vercel lesson: observability follows the
  object, not the other way around).
