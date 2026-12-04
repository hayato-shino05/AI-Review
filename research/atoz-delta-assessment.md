# P0-4 Delta/incremental review — assessment (deferred)

## Question

On a `synchronize` push, does the pipeline re-review the full PR diff, and can
"review only files changed since the last reviewed head SHA" be implemented
cleanly inside the owned surface (`git_providers/github_provider.py`,
`tools/pr_reviewer.py`, `settings/configuration.toml`,
`algo/review_finding_state.py`)?

## Findings

**Yes, every retrigger re-reviews the full diff.**

- `github_app.handle_push_trigger_for_new_commits` (servers/, not owned) calls
  `_perform_auto_commands_github("push_commands", ...)`, which runs `/review`
  with no `-i` flag. The only incremental path is the manual
  `PRReviewer.parse_incremental` (`-i`) flow driven by
  `git_provider.get_incremental_commits` / `unreviewed_files_map`.
- `_prepare_prediction` → `get_pr_diff` (`algo/pr_processing.py`, not owned)
  iterates `git_provider.get_diff_files()`, i.e. the whole PR diff, then packs
  it against the token budget. There is no "diff since SHA X" input anywhere
  in that path.
- The only existing gate is `_maybe_skip_unchanged_review`
  (`review_fingerprint.py`): it skips the LLM call entirely when the PR's own
  diff fingerprint matches the last complete review — i.e. merge-from-base
  pushes. Any real new commit changes the fingerprint → full re-review.

**What already exists that a delta implementation would reuse:**

- `review_finding_state` already stores `last_run.head_sha` in the persistent
  state marker, and `reconcile_review_findings` already computes
  `resolved_ids`/`reopened_ids` and refuses resolution (`allow_resolution`)
  unless the review was complete — the "re-verify only still-open findings"
  half of P0-4 is largely built.
- `GithubProvider.get_incremental_commits` / compare-commit machinery exists
  for the `-i` flow and could produce a file list for "changed since last
  reviewed sha".
- `remaining_files_list`/`partial_files_list` + the coverage footer already
  model "files not reviewed this run" honestly.

## Why deferred (not half-implemented)

A correct delta review needs changes in files this task does not own:

1. **Diff scoping** lives in `algo/pr_processing.py` (`get_pr_diff`,
   `get_pr_multi_diffs`, `PreparedPRDiff`) and in the provider's
   `get_diff_files`/`get_files` contract (`git_provider.py` +
   `github_provider.py`). Producing "diff of commits A..B" requires either a
   new provider capability (`get_diff_files(since_sha=...)`) or a compare-API
   path — `github_provider.py` is owned, but `pr_processing.py`,
   `git_provider.py`, and the `-i`/`IncrementalPR` plumbing in
   `pr_reviewer.parse_incremental`/`github_app` are not all in scope, and
   half-wiring one side produces a review that silently misses context.
2. **Prompt honesty**: a delta review must tell the model it saw only a slice
   (new `previous_findings`-style var or diff preamble), which lives in
   `pr_reviewer_prompts.toml` / `chunk_context.py` — outside owned files.
3. **State interplay**: `allow_resolution` currently requires a *complete*
   full review; a delta run must be classified `kind="partial"` (or a new
   kind) so resolved-finding detection doesn't fire on incomplete coverage —
   `review_finding_state.py` is owned, but the caller contract spans
   `pr_reviewer.py` + prompt + tests.
4. **Retrigger wiring**: deciding *when* to attempt delta (push vs manual,
   fallback to full when delta > threshold or state missing) belongs in
   `github_app.py`/`push_commands` config — not owned.

## Recommended implementation path (for the owning agent)

1. Add `get_diff_files_since(sha)` (or reuse `get_incremental_commits`) to
   `GitProvider`/`GithubProvider`; fall back to full diff when the sha is
   unknown, unreachable, or the delta exceeds a file/line threshold.
2. Thread a `delta_review_enabled` flag + `last_reviewed_sha` (already in the
   state marker — no new store needed; `repo_memory/delta_state.json`
   unnecessary) through `push_commands` → `PRReviewer`.
3. In `pr_reviewer._prepare_prediction`, when delta mode is active, scope
   `patches_diff`/`remaining_files_list` to the delta files and inject a
   "DELTA REVIEW — only commits since <sha> are shown; previous findings are
   listed in `previous_findings`" prompt section.
4. Keep `allow_resolution=False` for delta runs (kind stays "partial") unless
   the design explicitly re-verifies all open findings — the safer default.
5. Acceptance per backlog: push with 1 new hunk → review covers only that
   hunk + previous-findings section; resolved findings stop re-posting;
   corpus recall check on the delta.

## Config flag

Not added: `delta_review_enabled` was specified "default false until proven",
but with no clean injection point inside owned files a flag would be dead
config. Add it together with the implementation above.
