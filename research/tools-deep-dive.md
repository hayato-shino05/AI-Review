# Deep-dive: AI review tools — mechanisms (research agent 60bc377c)

## Graphite → Graphite Agent (acquired by Cursor Dec 19 2025; Cursor→SpaceX Aug 2026 rumor — longevity risk)
- Pipeline (via Anthropic case study): discrete steps, multi-layer self-verification = voting + chain-of-reasoning + self-critique before comments post.
- Retrieval context: PR metadata + diff + RELATED/SIMILAR PULL REQUESTS + related codebase sections (NOT full index, NOT executed).
- Stack-awareness: reviews PR with knowledge of parent/child diffs — unique context.
- Eval flywheel (Braintrust case study): every internal PR → accept/reject labels; line-range validation scoring; accept-rate primary metric (90%+ target); 10k real comments sampled at re:Invent talk.
- Martian bench: highest precision but LOWEST recall (12/137 bugs = 8.8% in Augment rerun; ~18% Macroscope 118-bug).
- Correction: NOT diff-only — retrieval-based context.

## Augment Code Review — most transparent architecture
- Runs GPT-5.2 (tool-calling/reasoning depth over latency; async tolerates slow passes).
- Context Engine: semantic index over whole repo + commit history + code patterns + external artifacts (docs, tickets); exposed via MCP server.
- Two review styles: Thorough (default, ~50% more bugs) vs Precise — tunable P/R dial.
- Learning loop: adapts on which comments devs address vs ignore.
- Metrics: 1.03 bugs fixed/PR vs 0.54 human; 45% TP rate. Martian bench F1 53.8% (#1), Recall 62.8% (#1).
- Explicit diff-only failure cases: permission-check removal, cross-service auth, backward-compat, sync-network-call invariants.

## SonarQube "AI" layer — correction
- Core is rule/graph-based NOT LLM. AI adds: AI CodeFix, Remediation Agent (opens fix PRs, verified before surfacing), AI Code Assurance (governance gating for AI-gen code).
- Taint analysis = whole-codebase execution-path graph source→passthrough→sanitizer→sink. Deterministic.
- Position: complements AI review; does NOT do business-logic/UI/UX.
- Steal: verified remediation; AI-code-as-separate-gated-class.

## Semgrep Multimodal vs AI-powered detection — two different things
- Multimodal = LLM ON TOP of rule findings (triage/TP-FP/remediation). Narrow context: rule + matched code + surroundings + KB + Memories. Explicitly NOT whole-repo.
- AI detection = LLM finds NEW classes rules can't: IDORs, broken authz, order/sequence errors, workflow abuse. Design: static analysis (pattern+CFG/DFA) generates candidates, LLM reasons intent — "static analysis narrows where model looks".
- Memories: persistent org/user-scoped FP corrections. Uploadable context docs (threat models).
- Honest about non-determinism; no public P/R for AI detection.

## Windsurf → Cognition Devin Review (Windsurf PR Reviews DEPRECATED)
- Devin Review differentiator: DIFF ORGANIZATION — regroups scattered edits around logic of change, detects copy/move (kills diff noise), reviews "in context".
- SWE-check: purpose-trained fast bug detector, two-tier (local pre-PR check → deep review). Claims 10x faster.
- Steal: diff restructuring as first-class primitive; pre-PR review tier.

## Sourcegraph — pivoted, NO first-party PR review bot
- Cody = IDE-assist only. Context layer: deterministic code search + MCP (keyword_search, diff_search, find_references, go_to_definition) as retrieval service for reviewers.
- Sherlock (internal): streams diffs + SAST alerts → enrich w/ references → Cody API analysis + scanner correlation. Security-scoped.
- Steal: retrieval-as-service; correlate LLM review with deterministic scanner findings.

## Baz (baz.ai) — most interesting architecture
- Verification Protocol: each finding/requirement passes survey→proof→verdict.
- Verification Agent LAUNCHES APP in sandboxed runtime (installs deps, health-checks, drives real browser for UI validation) — actual runtime proof.
- Multiple focused agents (Logical Bugs, Breaking Changes, Type Inconsistencies, Advanced Security via Context Broker), inspectable Session Logs, Merger agent binds verdicts to commits.
- $8M seed June 2025, independent.

## Others
- Korbit: proprietary detection chain + trusted LLMs, no accuracy figures.
- Tabnine: CLI deprecated Dec 31 2026; no benchmarks.
- Ellipsis: config-as-code review (.ellipsis/code-review.yaml named agent sessions, per-push unseen-commits review, blocking/non-blocking).

## Cross-cutting
1. Context-engine race real: Augment/Baz/Graphite all reject diff-only; retrieval layer IS the product.
2. Verification beats generation: Graphite vote/CoT/self-critique, Baz sandbox proof, Sonar verified fixes, Semgrep Memories.
3. Benchmarks mostly self-published; only Martian semi-independent → high precision correlates with low recall.
4. Status churn: Graphite→Cursor→SpaceX, Windsurf→Devin, Tabnine sunset, Semgrep Assistant→Multimodal.

## Long-tail sweep (agent 2422bcd1)

Novel mechanisms:
- LiveReview (livereview.hexmos.com): risk-scored PR triage — LLM+incident-ML+code-graph scores PR, auto-approves lowest-risk 30-50%, blast-radius ordering. Modeled on Meta RADAR. Self-hostable, free.
- Codacy AI Reviewer: logic-gap detection — PR description promises vs actual code; missing unit test detection for critical functions; complexity-surge advice.
- CodeAnt AI: every finding has steps-of-reproduction + "Prompt for AI Agent" export; AI Learnings feedback loop.
- Snyk Agent Fix: hybrid symbolic+LLM — proposed fixes re-verified by rule engine before posting (hallucination filter on remediation).
- GitLab Duo Code Review Flow (beta): agentic cross-file review + FOLLOW-UP reviews re-checking earlier findings; Copilot: cross-repo context + pass fixes to cloud agent.
- Kodus (AGPL, BYO-LLM): learns from accept/reject history; MCP connectors Jira/Notion.
- Bito: indexes codebase (AST+embeddings) + commits/issues/docs/Slack; incremental reviews; merges third-party findings.
- Gito (OSS, BYO-LLM): stateless, high-confidence focus.
- CC Auto Review: findings must cite file:line + failure mechanism or downgrade; risk score 0-100.
- Review (review-code.dev): fixed checklist of rule categories — auditable coverage.
- Dead: Bloop (Apr 2026), Sweep pivoted, Swimm pivoted, CodeGuru→Q Developer, Cosine not reviewer, Replit author-side only.
- Commodity: Sourcery, Gemini Code Assist, JetBrains Air, PR-Agent forks.

## Chinese ecosystem (agent 0e8efeb6)

Peer-reviewed / production-grade:
- BitsAI-CR (ByteDance, FSE'25, arXiv 2501.15134): two-stage cascade RuleChecker (fine-tuned LLM + internal standards + rule taxonomy + dynamic rule blocker) → ReviewFilter (precision verification). Metric: OUTDATED RATE (suggestion adopted in later commits) = 26.7% Go; 75% precision; 12k WAU; 74.5% satisfaction.
- Kuaishou ICML'25 (arXiv 2505.17928): AST code slicing "Left Flow"; multi-role LLM (Reviewer/Meta-Reviewer/Validator/Translator); Q1-Q3 scoring comment filter vs nitpicks; defect-oriented metrics KBI/FAR/CPI/LSR; ~10x baselines. InfoQ 2026: 3-gen evolution CR1.0 LLM → CR2.0 1,100+ deterministic rules + BadCase library → CR3.0 agentic; adoption 7.9%→54%.
- iCodeReviewer (Huawei+CUHK, ASE'25, arXiv 2510.12186): Mixture-of-Prompts — prompt experts per security issue type + routing activates only relevant experts → F1 63.98%, 84% production acceptance.
- AACR-Bench (Ant Group, arXiv 2601.19494): 200 PRs/1505 comments/50 repos/10 langs; AI-assisted expert-verified annotation → 285% more latent-defect coverage; context granularity effects vary by model/lang/architecture. github.com/alibaba/aacr-bench.
- ContextCRBench (HIT+ByteDance): textual context (issue desc) > code context; used as REWARD SIGNAL for self-evolving tool → +61.98%.
- Tencent AICR (cloud.tencent.com 2-part series): 3-layer data/model/application; tree-sitter+GumTree+ClDiff parsing; RAG+prompt tuning+SFT; multi-role CR agent; 4 product forms.
- JD dual-RAG postmortem: naive-RAG failure modes documented (truncation kills global context, prompt bloat, knowledge doesn't accumulate).
- Meituan: AI CR + Pre-PR mechanism; candid failure taxonomy (marks races "unverified" not confirmed).

Marketing-depth only: Trae 智能体审查 (agent review + business-flow diagrams + fix-inject), CodeBuddy /cr, Comate code-review agent (private KB RAG), Lingma/Qoder /code-review (GitLab MR API integration — Hisense/Geely), Huawei CodeArts /review.

Steal-worthy NEW: Outdated Rate metric; deterministic-rules+LLM hybrid (convergent: Kuaishou 1100 rules, BitsAI RuleChecker); Mixture-of-Prompts+routing; multi-role review (ablation: validator helps CPI hurts KBI); AST Left-Flow slicing; benchmark-as-reward-signal; AACR-Bench annotation recipe; review inside proprietary Git hosts (Tencent 工蜂, JD Coding).

Trend: "review as slash-command/agent inside coding agent" converging globally (Trae, Comate, Lingma, Huawei, Claude Code /code-review, Cursor /code-review).
