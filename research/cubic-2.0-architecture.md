# Cubic 2.0 — how their review engine actually works (primary sources)

Sources: cubic.dev/blog/cubic-2.0, /blog/learnings-from-building-ai-agents,
inngest.com interview with founder Paul Sanglé-Ferrière (2025-11).

## Verified architecture facts

1. **AI Wiki / pre-mapped codebase** — repo is mapped ONCE ahead of time and
   reused as context across reviews (public wikis e.g. cubic.dev/wikis/firecrawl).
   Reviews do NOT rebuild repo understanding per PR. Cache window skips re-clone
   on back-to-back pushes.
2. **Context PULLING, not pushing** — agent gets a small bootstrap context then
   calls tools to fetch what it needs ("let the model determine what context is
   necessary"). Explicit rejection of hand-crafted context pushing.
3. **Tool set: few + simple** — simplified LSP + basic terminal only; tools used
   <10% of the time are removed. Custom tools split to single purpose.
4. **Specialized micro-agents** — Planner, Security, Duplication, Editorial run
   as separate focused agents (parallel), each narrow scope. Replaced single
   mega-prompt after it produced noise.
5. **Reasoning before findings** — output schema {reasoning, finding, confidence}.
   Reasoning logs enabled FP-pattern diagnosis; contributed to -51% false
   positives (measured over hundreds of real PRs).
6. **Filtering stage** — gathered context feeds a filtering pass before comments
   post; this is where FP suppression lives, not the prompt.
7. **Live documentation** — fetches docs matching the repo's actual lib versions.
8. **Infra**: dozens of parallel agents per PR, execution-level dedup of context
   gathering, per-customer rate limits.

## What this explains about head-to-head losses (PR#271-273)

- Cubic's P1s (fulfillHold assigns loan to staff `$user->id`; returned loans show
  approve buttons) require the agent to PULL the callee implementation
  (HoldService::fulfillHold) and caller/UI state — exactly what pull-context does.
- Our deterministic existence checks cover file/symbol/column/route existence —
  Cubic's graph/wiki covers the same plus call-graph semantics.
- Their FP advantage comes from filtering stage + reasoning logs, not prompt luck.

## Implications for AI-Review (evidence-based, not guessed)

| Cubic mechanism | Our equivalent | Gap |
|---|---|---|
| AI wiki (persistent repo map) | _RepoIndex rebuilt per review, clone per review | No persistence/cache; no call-graph |
| Context pulling (agent tools) | Fixed REPO KNOWLEDGE push block | No on-demand fetch; misses semantic callees |
| Micro-agents (planner/security/dup/editorial) | Single reviewer + verifier | No specialization; ensemble passes=3 already REFUTED but that was same-prompt repeats, not role-split |
| Reasoning logs {reasoning,finding,confidence} | [measured]/[inferred]/[guess] labels + verifier | Partial — no per-finding reasoning field in schema |
| Filtering stage pre-post | finding_verifier (post-hoc) | Verifier exists; could be strengthened with repo evidence it currently lacks |
| Live docs fetch | none | Out of scope for now |

## Candidate upgrades (ranked by evidence)

- **P3.7 Call-graph context injection**: for each `X::method()`/`func()` call in
  diff, resolve definition via index and inject signature + first ~40 lines.
  Deterministic version of "pull the callee" — would have caught fulfillHold
  staff-account bug (signature shows $user param usage) without agentic loop.
- **P3.8 Repo index persistence**: cache _RepoIndex (file list, symbol map,
  model fillables, route table) per repo+base_sha on disk; reuse across reviews.
  Cheap, mirrors their clone cache.
- **P3.9 Reasoning field in finding schema**: require `reasoning` per finding
  (they proved it reduces arbitrary conclusions); feed to verifier as evidence.
- **P3.10 Role-split passes** (NOT ensemble): security-focused pass vs
  correctness pass vs tests pass, merge findings — mirrors micro-agents.
  Higher cost; eval before default.
- Defer: full agentic tool-loop (big architectural change, needs infra for
  retries/rate limits per their own lessons).
