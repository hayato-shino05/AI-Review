# People, posts & papers — AI code review (research agent 6f5041d6)

## Claude Code Review (Anthropic, GA)
- Pipeline: Find (parallel agents on diff + surrounding code) → Verify (checks candidates vs code, filters FP) → Rank (dedup+severity) → Post. Docs: code.claude.com/docs/en/code-review.
- Tiers Quick/Standard/Deep per repo; ~6-10min GA; avg $15-25/review, billed to ORG not author; org monthly caps.
- Severity colors: red=must fix, yellow=review, PURPLE=pre-existing/historical issues (separates diff-attributable signal).
- NEVER approves PRs; <1% findings marked incorrect; correctness/logic over style.
- Stats: >1000-line PRs → 84% get findings (avg 7.5); <50 lines → 31% (avg 0.5).
- Framing: "insurance product" — verification is the expensive stage.

## OpenAI Codex Review
- @codex review comment / auto per-repo; separate Security Review (preview); AGENTS.md custom rules; sandboxed cloud; conversationally extendable context.

## Greptile team (primary sources)
- Model inversion (blog/model-inversion, Rodrigo Caridad): 1000 PRs (500 Claude-authored, 500 Codex), commit-trail attribution, LLM-judge recall vs ~1500 human-verified bugs. Cross-family review → ~10% higher recall.
- "How to build a code review agent" (Daksh Gupta AIE talk): 5-step sequence — (1) eval harness with labeled bugs FIRST, (2) verification pass for FP, (3) codebase context via internal KB indexing flows/diagrams NOT grep, (4) MCP gateway for Jira/Linear intent, (5) right-sized model per subtask (~10x cheaper than pure frontier).
- TREX: sandboxed execution layer — installs deps, dev server, clicks through app, mocks API inputs.
- Benchmark methodology: 50 real bug-fix PRs from 5 repos traced to introducing commits, replicated clean forks, default settings, "caught" = line-level comment explaining impact.
- Podcasts: Peel, Get the Check ("1B lines/month"), Scaling DevTools.

## Cubic (Paul Sanglé-Ferrière)
- Explicit reasoning logs as JSON before finding: {"reasoning","finding","confidence":0.81} → tracing cut FP 51% across 3 arch revisions, no recall loss.
- Fewer smarter tools: simplified LSP + basic terminal after logs showed agent leaned on few core tools.
- "Pull don't push" context: agent requests what it needs vs pre-stuffing 150k tokens.
- Inngest interview: "five lessons for context engineering".

## CodeRabbit (Harjot Gill / Aravind Putrevu / Amitosh Swain)
- Dual-model: cheap model summarizes+classifies trivial vs complex (~50% cost cut); skip docs/renames.
- Recursive summarization: per-file summaries merged across commits into hidden summary comment — review memory across pushes, scales 100+ files.
- Learnings: NL review preferences org-wide, path-pattern scoped, from PR chats.
- Comment caching; multi-step verification; security harness = mapping+search w/ evidence tied to code revision.

## Qodo
- Multi-agent expert review: specialized agents per concern + JUDGE agent resolves conflicts/dedups/filters → only high-confidence posts. Explicit pass/fail merge signals.
- Ticket-aware validation: Jira acceptance criteria → each requirement checked against impl, gaps flagged inline.

## Academic — NEW beyond known
- CodeFuse-CR-Bench (arXiv 2509.14856): 601 instances/70 projects; no single LLM dominates; models differ in robustness to redundant context.
- ContextCRBench (arXiv 2511.07017, ByteDance): 67,910 entries; TEXTUAL context (issue/PR desc) helps MORE than code context.
- AACR-Bench (arXiv 2601.19494, Alibaba): 285% more defect coverage via expert-verified annotation; context granularity effects vary by model/lang/architecture.
- Survey arXiv 2603.23448 comparing SWE-CARE, AACR-Bench, ContextCRBench, ReviewBench.
- **GitHub ReviewBench** (github.blog + github.com/review-bench): 219 PRs/187 repos/19 langs, modeled on 103.9M real PRs; multi-source golden set; Claude Sonnet 5 judge; "grounded F1" counts only findings people reviewed. Critique: vendor runs stale-dated.
- **Meta RADAR** (FSE'26): risk-stratified funnel — authorship class → eligibility gates → static heuristics → ML Diff Risk Score percentile gate → ONE LLM reviewer → deterministic validation. 535K diffs, revert rate 1/3 of baseline, median wall-time -35%.
- Semi-formal reasoning (arXiv 2603.01896): explicit premises + execution-path traces + formal conclusions = certificate; patch-equivalence 78%→88%.
- MetaMateCR (arXiv 2507.13499): Llama fine-tuned on 64k comment/patch pairs; caught >5% review-time regression pre-rollout.
- **Google Sashiko** (open-sourced, Linux Foundation, Gemini): agentic kernel-patch review; focused passes + parallel checks + verification stage; follow-up-fix rate 0.9% vs 3.4% baseline.
- Google DIDACT comment-resolution ML (canonical).

## Practitioner
- Shopify Dispatch: multi-agent review+test-oracle; frontier models found MORE candidates but most downgraded post-validation — "harness outlasts model".
- Coval: 3 failed versions; final = constrained read-only agent, findings only on changed lines, MAX 3 findings, usually silent; cheap multi-model ensemble > single expensive; $0.30→$0.11/review; honest eval ~1/9 human-blocked defects.
- ByteDance BitsAI-CR: two-stage rule-checker+filter, 75% precision, "Outdated Rate" metric (flagged lines later changed by devs) — cheap noise proxy.
- Gemini Code Assist "memory" for team standards.

## Cross-cutting takeaways
1. Verification is the product (Anthropic, Qodo, Cubic, Shopify, Coval converge propose→verify→rank).
2. Per-finding confidence + severity tiers incl. "pre-existing" bucket.
3. Risk routing before deep review (Meta RADAR gates, CodeRabbit trivial triage, Anthropic tiers).
4. Model diversity = recall lever (Greptile +10% cross-family; Coval cheap ensemble).
5. Recursive/summary memory for large PRs.
6. Eval honesty: label own PRs (Greptile protocol, ReviewBench grounded-F1, Outdated Rate).
