# Cursor BugBot — Feature Inventory (research)

Sources: cursor.com docs/blog, engineering blogs, 20+ third-party sources.
See session transcript for the full agent report; key verified facts:

## Features
- Trigger: auto on PR open/update (`everyPush` default | `oncePerPr`), manual
  `cursor review`/`bugbot run` comment, IDE `/review-bugbot` pre-push.
- Config: `.cursor/BUGBOT.md` (rules, nested, 30k/100k char caps) +
  `.cursor/config/bugbot.yaml` (triggers.drafts, triggers.frequency,
  review.effort low|default|high|smart, review.incremental,
  prSummary.mode disabled|description|comment, prSummary.riskScore,
  autofix.mode disabled|newBranch|existingBranch). YAML read from BASE
  branch so a PR cannot change its own review config.
- Severity: high/medium/low. NO explicit confidence score.
- Comments: inline + fix suggestion + "Fix in Cursor/Web" links; hides own
  previous reviews on rerun; reads existing PR comments to avoid duplication.
- Autofix: cloud agents in isolated VMs, new/existing branch modes, ~35%
  merge rate, max 3 attempts/PR. Temporal-orchestrated.
- Analytics: resolution rate (bugs fixed before merge — headline metric,
  52%→80% over versions), severity counts, per-PR issue counts, Analytics
  API (enterprise), CSV exports.
- Learning: learned rules from team GitHub activity, `@cursor remember`,
  auto-resolution detection at merge via LLM judge.
- PR filters: size limit skip, linguist-generated exclusion, bot-PR caps,
  public-repo switch, reviewer allow/deny lists, per-user overrides.
- Merge gating: neutral default (non-blocking), fail-on-unresolved option,
  PR Routing & Approval product integration.
- Context: single repo only, diff-centric + repo material; Cursor indexing
  (embeddings + tree-sitter + merkle sync).
- Architecture: Composer 2.5 (Kimi K2.5 MoE), Temporal workflows, Rust git
  layer, cloud-agent VMs. v1: 8 parallel passes + majority voting; v11:
  agentic.
- Speed: 90% of runs < 3 min; 0.7 bugs/PR avg.

## Community complaints (ranked)
1. Pricing: usage-based $1-1.50/review; reported 5-17x cost increases.
2. Drip-fed comments (feedback arrives in batches over time).
3. False positives: library-behavior hallucinations, nullable over-caution,
   style nits; NO way to flag FP for learning (feature request).
4. Lower recall than competitors (Martian bench: BugBot #10/14, F1 57.1%,
   recall 47.1%; Greptile #2 F1 61.9%).
5. No cross-repo context; BUGBOT.md separate from .cursor/rules (confusion).
6. Slow on large repos/monorepos (15min+, $30/run reports).
7. LLM self-contradiction (flags bug → suggests fix → argues against fix).
8. Stale/invalid reports (code from old commits, re-raising fixed bugs).
9. No conversational replies to bot comments.
10. Collaborator PRs sometimes don't trigger; Git auth edge cases.

## Implications for AI-Review (free-tier self-host)
- Feasible now: resolution-rate metric, oncePerPr trigger, PR size cap,
  linguist-generated exclusion, @-command teaching, hide-own-reviews,
  FP-flag command (reply-based learning exists).
- Not feasible: Autofix cloud agents/VMs, Temporal, Composer-class models,
  cross-repo, IDE integration, team dashboard.
- Benchmark humility: our recall ~0.7-0.8 on hard corpus is comparable to
  BugBot's 47% recall on Martian — the whole category is recall-limited.
