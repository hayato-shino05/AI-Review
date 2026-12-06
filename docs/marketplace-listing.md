# Marketplace Listing — Draft Assets

Companion to `docs/marketplace-readiness.md`. Fill in before submission;
bracketed items need operator input.

## Listing copy (≤ 1024 chars)

> Shino Review is an AI code-review GitHub App. On every pull request it
> reads the diff plus repository context, runs a multi-pass review (severity
> findings, confidence scoring, an independent verifier pass), and posts
> inline comments with explanations, suggested fixes, and a merge-readiness
> score. It learns from your team's feedback (`/remember`, `/fp`, comment
> replies), respects `.shino-review.json` repo rules, skips generated files,
> reviews incrementally on new pushes, and exposes analytics — resolution
> rate, per-author stats, findings export — in a self-hosted dashboard.
> Works with any OpenAI-compatible LLM endpoint, including self-hosted
> models, so your code never has to leave infrastructure you control.

(916 chars — trim "works with any..." sentence if the reviewer-count differs.)

## Category / metadata

- Category: **Developer tools** (secondary: Code review)
- Pricing: Free / BYO-endpoint (operator absorbs LLM cost)
- [Support email/URL]: <https://github.com/hayato-shino05/AI-Review/issues>
- [Docs URL]: `docs/upgrade-notes.md` + this repo's README (publish to a docs
  host or GitHub Pages before listing)
- Icon: 128×128 PNG — [TODO: generate from logo]
- Screenshots (3–5): dashboard Now tab, PR detail with findings + diff
  viewer, Stats findings table, review comment on a real PR, settings page.

## Permissions justification (paste into listing form)

- **Pull requests RW** — post review summaries, inline review comments,
  reactions, and resolve threads for fixed findings.
- **Issues RW** — reply to `/review`, `/ask`, `/remember`, `/fp` commands on
  the PR conversation.
- **Contents R** — clone the repo at the reviewed SHA to gather context
  (cross-file references, repo knowledge).
- **Checks RW** — optional commit-status/check-run reporting of review outcome
  (only when enabled).
- **Commit statuses R** — read review-state markers.
- **Metadata R** — installation/repo/actor identity for routing and audit.

## Install & configuration docs (point listing "Learn more" here)

1. Install the App on selected repos.
2. Commands: `/review` (optionally `deep`/`fast`), `/ask`, `/improve`,
   `/remember <rule>`, `/fp <ref>`.
3. Repo config: `.shino-review.json` — ignorePatterns, strictness 1–3,
   autoReview events, prFilters, oncePerPr, reviewDrafts, statusCheck,
   maxFiles/maxHunks. See `pr_agent/algo/repo_review_config.py` docstring.
4. Data handling: see `docs/privacy-policy.md`.
5. Self-host alternative: `deploy/` + `README.md`.

## Pre-submission checklist (from marketplace-readiness.md)

- [x] P0-1 ops endpoints authenticated + localhost bind
- [x] P0-2 retrigger installation resolution (fail-closed)
- [ ] P0-3 privacy policy published at a public URL (doc drafted — needs hosting)
- [ ] P0-4 tenant-isolation decision documented (audit in progress)
- [ ] P0-5 user_token fallback neutralized for marketplace builds
- [ ] P0-6 assets above completed
