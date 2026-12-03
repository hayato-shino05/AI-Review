# Semantic Gap Research — evidence from Cubic + Greptile primary sources
# (2026-12-03)

## The killer data point (OpenAI, Dec 2025, cited by Cubic)

GPT-5 reviewing recent commits of popular OSS repos, human-graded:

| Condition | comments/PR | high-impact rate |
|---|---|---|
| diff only | 2.74 | 17% |
| whole repo + ability to run code | 0.61 | **49%** |

→ Repo access doesn't just add recall — it *reduces noise 4.5x* while tripling
precision. This is the single strongest argument for agentic context pull.

## Greptile v2→v3: the exact failure mode we have

v2 = rigid flowchart (diff → fixed context steps → comments). Their words:
"system searches codebase, finds file where onClick is defined, turns out it
calls a function in a third file — system will never see that third file."

v3 = agentic loop: codebase search + learned rules tools, multi-hop following
nested calls, bounded iterations. Result: "256% better".

**Our P3.11 API ROUTE CONTEXT is a deterministic v2-style approximation of
exactly this.** It cannot do hop-3+ or decide mid-review "I need X". The
fulfillHold bug needs: frontend call → route → controller → service body →
*understand $user->id is staff not patron*. Deterministic injection gets hops
1-2; the semantic judgment needs the model to see the body AND be prompted to
reason about actor identity.

## Cubic architecture (confirmed across 3 posts)

- Context PULL: model decides what to fetch; ~150k tokens selected per PR by
  an IR system (not push-everything)
- AI wiki: repo pre-mapped once, reused across reviews (flows, diagrams,
  per-area file lists) — also exposed via MCP for humans
- Micro-agents: Planner / Security / Duplication / Editorial — separate
  contexts, overlapping-token cost managed by caching
- Reasoning schema: {reasoning, finding, confidence} mandatory before finding
- Filtering stage: separate pass after generation
- Tools: simplified LSP + terminal only (<10% usage tools deleted)
- Learning loop: thumbs/replies + senior-reviewer weighting
- Live docs: fetches docs for the *version* of libs in use
- Context files: README/AGENTS.md/context.md/.ai/ auto-ingested
- Clone caching for back-to-back pushes

## Greptile "how to build" additions

- Codebase indexer/wiki injected into agent sandbox
- MCP gateway to docs + Jira/Linear/Confluence (tribal knowledge)
- Track reverts/incidents in wiki → prevent repeat mistakes
- **Autonomous testing**: dev server + browser computer-use for UI-state bugs
  (their example: button hidden on iPhone — same class as our
  "returned loans still show approve button")

## What this means for us — ranked by evidence × feasibility

| # | Upgrade | Evidence | Cost | Covers |
|---|---|---|---|---|
| P3.12 | Reasoning field in finding schema {reasoning, finding, confidence} | Cubic: foundation of their 51% FP cut | S | auditability + filtering |
| P3.13 | Multi-hop callee expansion (depth-2: resolve calls inside injected bodies) | Greptile v3 multi-hop | M | fulfillHold chain hops 3-4 |
| P3.14 | Fix API ROUTE CONTEXT live firing (custom Router:: discovery) | our own smoke vs live gap | S | all frontend→backend bugs |
| P3.15 | **Agentic verify pass**: extend finding_verifier — top findings get an LLM turn with file-read/search tools to confirm/refute | OpenAI 49% stat + Greptile v3 | L | ALL semantic classes incl. frontend-state |
| P3.16 | Context-file ingestion (README/AGENTS.md/docs/*.md → prompt) | Cubic + Greptile wiki | S | "does the wrong thing" intent bugs |
| P3.17 | Repo learnings store (prior findings/replies → repo_memory) | Cubic learning loop | M | repeat-mistake prevention |
| P3.18 | UI verification via tests/dev-server | Greptile autonomous testing | XL | frontend-state bugs (defer) |
| P3.10 | Micro-agent split (security/correctness/tests passes) | Cubic | L | precision per class |

## Recommended sequence

1. P3.14 (unblock what's built) + P3.16 (cheap context win) + P3.12 (schema)
2. P3.13 multi-hop (deterministic approximation of agentic loop)
3. P3.15 agentic verify — the real gap-closer; design around existing
   finding_verifier.py infrastructure
4. P3.17 learnings, P3.10 micro-agents, P3.18 UI-verify — later
