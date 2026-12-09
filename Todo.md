# Todo — Token & Performance Optimization

Branch: `feat/token-perf-opt`

## P0
- [ ] P0.1 Dedup `repo_context` across chunked review calls (pr_reviewer.py)
- [ ] P0.2 Per-batch localized diff in finding_verifier.py
- [ ] P0.3 Parallelize 7 context attaches (pr_reviewer.py) — same agent as P0.1
- [ ] P0.4 Eval: skip judge for clean 0-finding cases (evals/runner.py)

## P1 — Caches
- [ ] P1.1 Repo knowledge static-part cache (repo_knowledge.py)
- [ ] P1.2 GitHub API fetch dedup: comments/settings/files (github_provider.py)
- [ ] P1.3 Dashboard analytics mtime-keyed cache (dashboard.py)
- [ ] P1.4 Repo context file fetch cache (repo_context.py/provider)

## P2 — Dashboard/web
- [ ] P2.1 Payload trims: `?findings=summary`, `?compact=true`, `?patches=`
- [ ] P2.2 Frontend: defer scripts, backoff polls, reduce innerHTML rebuilds
- [ ] P2.3 Static asset gzip/cache headers (nginx config doc + app middleware if applicable)

## P3 — Eval advanced
- [ ] P3.1 Judge verdict cache by content hash
- [ ] P3.2 Smart retry (transient-only) in judge
- [ ] P3.3 Existence index cache reuse in eval subprocesses

## P2b — Design audit findings
- [x] P2b.1 Replace overused fonts: Inter → Instrument Sans; Geist Mono → JetBrains Mono. Done in `web/index.html`, `web/app.css`, `web/login.html`. No Inter/Geist refs remain [measured via grep].

## Verification
- [ ] Targeted tests per item
- [ ] Full pytest suite green
- [ ] Eval smoke tier run to prove no quality regression
- [ ] Update REPORT.md / docs if behavior changes
