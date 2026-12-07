# Qodo Merge (v2) — AI review feature research

Date: 2026-12-06 · Sources: docs.qodo.ai (v2 config reference, PR command reference,
usage guide, v1→v2 migration FAQ), qodo.ai product pages, github.com/qodo-ai/pr-agent README.

Note: Qodo v1 ("Qodo Merge", the hosted PR-Agent) is being sunset; v2 is the
current agentic platform. PR-Agent itself was donated to the community
(pr-agent org) — this repo is a fork of that codebase.

## v2 command surface

| Command | Purpose |
|---|---|
| `/agentic_review` | Unified review (replaces v1 `/review` + `/improve` + `/compliance`) |
| `/agentic_describe` | PR summary (title/type/walkthrough/labels) |
| `/ask` | PR-scoped questions |
| `/generate_labels` | Label suggestions (GitHub/GitLab/Gerrit) |
| `/checks` | CI failure analysis + debugging context (GitHub) |
| `@qodo` mention / plain-language question | Chat about the PR; auto-detected questions (no command needed) |

## v2 review-agent config surface (`.pr_agent.toml` → `[review_agent]` etc.)

**Output routing**
- `comments_location_policy`: `summary` | `inline` | `both` (default both)
- `comments_routing_preset` + `[review_agent.comments_routing]`: per-severity-tier
  destination — `action_required` / `remediation_recommended` / `informational`
  each → `inline`/`summary`/`both`/`drop`
- `inline_comments_severity_threshold`: only severities ≥N get inline comments
- `finding_overflow_count`: findings collapsed behind "View all" after N (0/1/3/5/-1)
- `publish_in_progress_comment`: temp "review running" comment, removed after
- `persistent_comment_notification`: "updated to latest commit" message on re-review
- `enable_incremental_review` (default true): push re-review scopes to new commits
- `enable_fix_loop_optimization`: follow-up reviews focus on fix-loop changes

**Resolved findings**
- `show_resolved_findings` + `resolved_findings_placement` (`in_place` strikethrough
  default | `resolved_section`) + `resolved_overflow_count`

**Risk**
- `[pr_risk] enabled` (default on): merge-risk assessment per PR, `assess_every_push`
  (incremental on push), `publish_labels` (`Merge Risk: High`), `publish_factor_labels`
  (`blast_radius`, `potential_damage`, `behavioral_complexity`)
- `/risk` on-demand; `publish_blast_radius_labels` on review_agent

**Finding sections**
- `render_description` / `render_code` / `render_recommendation` toggles per section
- `severity_terminology`: `high_medium_low` | `critical_warning_informational` |
  `required_recommended_optional` | `p0_p1_p2`
- `show_context_used`: "Context sources" section in summary comment
- `show_persistent_review_section`: "Previous reviews" history in comment
- `show_daily_tips`, `show_dividers`, `show_comment_footer`, `use_images_and_animations`,
  `use_decorative_images`, `findings_label_coloring`

**Workflow extras**
- `demand_self_review`: author checkbox confirming they reviewed findings
- `approve_pr_on_self_review`: Qodo approves PR after self-review confirmed
- `enable_chat_in_code_suggestions`: auto-answer questions in PR comments
- `enable_commitable_suggestions`: attach committable suggestions to inline findings

**Specialized agents (all default-on in SaaS)**
- `enable_skills_agent`: org-wide skill/rule insights in review
- `enable_spec_agent`: requirement-gap findings vs Spec/PRD
- `enable_ui_agent`: Figma-vs-frontend deviation checks
- `enable_web_search_tool`: web docs lookup for third-party deps (SaaS default)
- `enable_cross_repo_agent`: cross-repo breaking-change detection
- `enable_smart_router` + `override_effort`: `lite|standard|extended` review depth,
  router picks per-PR when unset
- `enable_review_md`: repo `REVIEW.md` instructions (SaaS default on)

**Custom instructions split**
- `issues_user_guidelines` (bugs/security/perf agent)
- `compliance_user_guidelines` (rule-checking agent)
- `smart_router_extra_instructions` (effort router)

**Ignore rules** (`[config]`)
- `ignore_pr_title` (regex, default `^\[Auto\]`,`^Auto`), `ignore_pr_source_branches`,
  `ignore_pr_target_branches`, `ignore_pr_labels`, `ignore_pr_authors` (regex),
  `ignore_bot_pr` (default true), `ignore_repositories`, `allow_only_specific_folders`,
  `ignore_language_framework` (generated-file exclusion by framework),
  `ignore_ticket_labels`

**Remediation / fixer**
- `[fixer_agent] enable`, `enable_auto_fix`, `action_level_threshold` (min severity),
  `open_new_pr` (fixes in separate PR, default), `close_fix_pr`
- `[chat_agent] enable_fixer_agent`

**CI feedback** (`[checks]`, GitHub)
- `enable_auto_checks_feedback`: auto-analyze failed CI checks on PR
- `excluded_checks_list` (default `["lint"]`), `persistent_comment`,
  `enable_help_text`, `final_update_message`

**Triggers**
- `pr_commands` (auto on open/reopen/ready), `push_commands` (on new commits,
  requires `handle_push_trigger`), `feedback_on_draft_pr`

## v1 feature matrix (hosted-only 💎 items, for reference)

Describe, Review, Improve, Ask, Help Docs, Update CHANGELOG (OSS ✅);
Add Documentation, Analyze, Auto-Approve, CI Feedback, Compliance, Custom Prompt,
Generate Custom Labels, Generate Tests, Implement, PR Chat, PR→Ticket,
Scan Repo Discussions, Similar Code, Suggestion Tracking, Best Practices (💎 hosted).

## Community signals

- v2 positions as "agentic" unified review; v1 commands sunset Feb 2026+ for new accounts.
- Qodo markets: work-package grouping for agent-generated PRs, cross-repo impact,
  review effort routing, merge-risk labels — the differentiators vs plain PR-Agent.
