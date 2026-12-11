"""Post-prediction orchestration: verification chain dispatch, score,
quality gate, markdown assembly and footers."""

import copy

from pr_agent.algo.output_models import parse_failure_modes
from pr_agent.algo.quality_gate import (
    compute_ratings,
    describe_failure,
    finding_metrics,
    hotspot_findings,
)
from pr_agent.algo.review_finding_state import append_review_state
from pr_agent.algo.review_json_output import review_json_output_path
from pr_agent.algo.run_details import get_run_details
from pr_agent.algo.review_run_store import compute_review_score, score_verdict
from pr_agent.algo.run_output import (
    github_action_output,
    show_relevant_configurations,
    show_run_details,
)
from pr_agent.algo.utils import convert_to_markdown_v2
from pr_agent.servers.help import HelpMessage
from pr_agent.tools.pr_code_suggestions import _markdown_code_span
from pr_agent.tools.review.findings_ranking import (
    _SCORE_VERDICT_LABELS,
    _format_context_sources,
    _merge_risk_factor_hints,
    _p0_finding_count,
    _summary_findings_cap,
    _top_findings_by_severity,
)
from pr_agent.tools.review.review_state_mixin import (
    _STATE_BLOCK_REVIEW_DATA,
    _STATE_BLOCK_SIZE,
)
from pr_agent.tools.review.status_helpers import (
    _as_bool,
    compute_outdated_rate,
)


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


MAX_REVIEW_COVERAGE_FILES = 50


class PrepareReviewMixin:
    def _structured_review_snapshot(self, data: dict) -> dict:
        """Deep-copied review payload plus usage/coverage metadata for sinks."""
        # Deep-copy the data: dict(data) is shallow, so structured_data["review"]
        # would alias data["review"], which is mutated right below (key reordering).
        # Hand implementers an isolated snapshot, since the hook is provider-neutral
        # and a provider that defers serialization would observe the mutation.
        structured_data = copy.deepcopy(data)
        details = get_run_details()
        usage = {}
        if details is not None and details.has_token_usage:
            usage = {
                "prompt_tokens": details.prompt_tokens,
                "completion_tokens": details.completion_tokens,
                "total_tokens": details.total_tokens,
            }
        structured_data["usage"] = usage
        # Per-stage token breakdown for evals/runner._extract_stage_tokens;
        # omitted entirely when no stage recorded a call.
        stage_tokens = details.stage_token_breakdown() if details is not None else {}
        if stage_tokens:
            structured_data["stage_tokens"] = stage_tokens
        # The lists the review coverage footer shows, for a consumer that never sees the comment.
        structured_data["coverage"] = {
            "files_not_reviewed": list(self.remaining_files_list or []),
            "files_partially_reviewed": list(self.partial_files_list or []),
        }
        gate = getattr(self, "_quality_gate", None)
        if gate:
            structured_data["quality_gate"] = gate
        ratings = getattr(self, "_quality_ratings", None)
        if ratings:
            structured_data["quality_ratings"] = ratings
        hotspots = int(getattr(self, "_hotspot_count", 0) or 0)
        if hotspots:
            structured_data["security_hotspots"] = hotspots
        return structured_data

    def _prepare_pr_review(self) -> str:
        """
        Prepare the PR review by processing the AI prediction and generating a markdown-formatted text that summarizes
        the feedback.
        """
        data = self.prediction_data if self.prediction_data is not None else self._load_review_yaml(self.prediction)
        if isinstance(data, dict) and isinstance(data.get("review"), dict):
            if not getattr(self, "vars", {}).get("require_failure_modes", False):
                data["review"].pop("failure_modes", None)
        if self.prediction_data is None:
            self._validate_review_schema(data)
        if isinstance(data, dict) and isinstance(data.get("review"), dict) and "failure_modes" in data["review"]:
            data["review"]["failure_modes"] = parse_failure_modes(data["review"]["failure_modes"])
        github_action_output(data, 'review')

        if not isinstance(data, dict) or not isinstance(data.get('review'), dict) or not data['review']:
            if self._review_finding_state_enabled():
                self._review_state_blocked = True
                self._review_state_block_reason = _STATE_BLOCK_REVIEW_DATA
                _pr().get_logger().warning("Review data is invalid; preserving persistent finding state")
            _pr().get_logger().exception("Failed to parse review data", artifact={"data": data})
            return ""

        # P4.1 business-flow pass (opt-in): one extra model call hunting
        # workflow-level defects, merged into key_issues_to_review BEFORE
        # verification so its findings face the same REFUTED/confidence gating.
        self._run_business_logic_pass(data)
        # Second-pass LLM verification of the findings must run BEFORE the
        # structured_data snapshot below, so the GitHub PR Review object,
        # --json-output, the finding state, inline comments and the markdown
        # all see the same verified (REFUTED-dropped, confidence-gated) list.
        self._verify_review_findings(data)
        self._apply_static_triage(data)
        self._apply_existence_check(data)

        # Merge-readiness score over the post-verification finding list —
        # the same issues the summary renders, so REFUTED/confidence-gated
        # findings never lower it. Best-effort; never blocks the review.
        try:
            score_issues = (data.get("review") or {}).get("key_issues_to_review")
            self._merge_readiness_score = compute_review_score(score_issues)
            self._merge_readiness_factors = _merge_risk_factor_hints(
                score_issues,
                num_files=self._pr_size_files(),
                num_hunks=self._pr_size_hunks(),
                chunked=self.review_chunk_count > 1,
            )
        except Exception:
            self._merge_readiness_score = None
            self._merge_readiness_factors = []

        # Quality gate (SonarQube-inspired): deterministic pass/fail over the
        # same verified finding list, plus A-E quality ratings. Best-effort;
        # a gate failure annotates the review but never blocks it here —
        # enforcement is opt-in via commit status / auto-approve gates.
        gate_issues = (data.get("review") or {}).get("key_issues_to_review")
        try:
            self._quality_gate = self._evaluate_quality_gate(gate_issues)
            self._quality_ratings = compute_ratings(gate_issues)
            self._finding_metrics = \
                finding_metrics(gate_issues)["metrics"]
            self._hotspot_count = int(
                self._finding_metrics.get("hotspot_count") or 0)
            self._hotspot_findings = hotspot_findings(gate_issues)
        except Exception:
            self._quality_gate = None
            self._quality_ratings = None
            self._finding_metrics = {}
            self._hotspot_count = 0
            self._hotspot_findings = []

        structured_publisher = getattr(self.git_provider, "publish_structured_review", None)
        if callable(structured_publisher) or review_json_output_path.get():
            structured_data = self._structured_review_snapshot(data)
            self._structured_review_data = structured_data
            if callable(structured_publisher):
                structured_publisher(structured_data)

        # move data['review'] 'key_issues_to_review' key to the end of the dictionary
        if 'key_issues_to_review' in data['review']:
            key_issues_to_review = data['review'].pop('key_issues_to_review')
            data['review']['key_issues_to_review'] = key_issues_to_review

        self._prepare_review_finding_state(data)
        # Snapshot the verified finding list for the commit-status description
        # (P1-4); later stages may shrink key_issues_to_review for inline posts.
        self._review_status_findings = data["review"].get("key_issues_to_review")

        # Apply benchmark formatting and prepare review body for GitHub PR Review object
        try:
            from pr_agent.servers.review_upgrade import format_and_publish_benchmark_review
            benchmark_markdown = format_and_publish_benchmark_review(data, self.git_provider, getattr(self, "main_pr_language", "en"))
            if benchmark_markdown:
                self.git_provider._pending_review_body = benchmark_markdown
        except Exception as e:
            _pr().get_logger().error(f"Failed to apply benchmark review formatting: {e}")

        repo_cfg = self._repo_review_config()
        comment_routing = repo_cfg.get("commentRouting")
        # A commentRouting block is the per-repo opt-in for inline comments
        # (Qodo comments_location_policy): it enables inline publishing even
        # when the global inline_key_issues setting is off.
        inline_routing = comment_routing if isinstance(comment_routing, dict) else None
        if (_pr().get_settings().config.publish_output
                and (self._pr_cfg.get('inline_key_issues', False)
                     or inline_routing is not None)):
            data = self._publish_key_issues_as_inline_comments(data, routing=inline_routing)

        # Summary findings cap (commentRouting.maxSummaryFindings): display-only
        # truncation — the full list still feeds state/sinks below via restore.
        summary_cap = _summary_findings_cap(repo_cfg)
        truncated_findings = 0
        full_summary_issues = None
        if summary_cap:
            review_issues = (data.get("review") or {}).get("key_issues_to_review")
            if isinstance(review_issues, list) and len(review_issues) > summary_cap:
                kept_issues, truncated_findings = _top_findings_by_severity(
                    review_issues, summary_cap)
                full_summary_issues = review_issues
                data["review"]["key_issues_to_review"] = kept_issues

        incremental_review_markdown_text = None
        # Add incremental review section
        if self.incremental.is_incremental:
            last_commit_url = f"{self.git_provider.get_pr_url()}/commits/" \
                              f"{self.git_provider.incremental.first_new_commit_sha}"
            incremental_review_markdown_text = f"Starting from commit {last_commit_url}"

        markdown_text = convert_to_markdown_v2(data, self.git_provider.is_supported("gfm_markdown"),
                                            incremental_review_markdown_text,
                                               git_provider=self.git_provider,
                                               files=self.git_provider.get_diff_files())
        try:
            from pr_agent.servers.review_upgrade import format_and_publish_benchmark_review
            benchmark_markdown = format_and_publish_benchmark_review(data, self.git_provider, getattr(self, "main_pr_language", "en"))
            if benchmark_markdown:
                markdown_text = benchmark_markdown
        except Exception as e:
            _pr().get_logger().error(f"Failed to apply benchmark review formatting: {e}")

        if full_summary_issues is not None:
            # Restore the complete finding list for sinks/labels/state; the cap
            # truncated only what the markdown above rendered.
            data["review"]["key_issues_to_review"] = full_summary_issues
        if truncated_findings:
            markdown_text = (markdown_text or "") + (
                f"\n\n<sub>…and {truncated_findings} more findings — "
                "see inline comments or the dashboard.</sub>")

        if self.review_chunk_count > 1:
            markdown_text += (
                "\n\n<hr>\n\n"
                "ℹ️ **Chunked review:** the diff exceeded the model token budget, so it was reviewed in "
                f"{self.review_chunk_count} chunks and the per-chunk results were merged."
            )
            if self.review_failed_chunk_count:
                markdown_text += (f" {self.review_failed_chunk_count} chunk(s) failed and are not covered "
                                  "by this review.")

        if _pr().get_settings().pr_reviewer.enable_review_coverage_footer:
            for files, explanation in (
                (self.remaining_files_list, "were not included in this review because of the token budget"),
                (self.partial_files_list,
                 "had patches clipped before analysis to fit the token budget (partial input coverage)"),
            ):
                if not files:
                    continue
                displayed_files = files[:MAX_REVIEW_COVERAGE_FILES]
                markdown_text += (
                    "\n\n<hr>\n\n"
                    f"⚠️ **Review coverage:** The following files {explanation}:\n"
                    + "\n".join(f"- {_markdown_code_span(file)}" for file in displayed_files)
                )
                remaining_count = len(files) - len(displayed_files)
                if remaining_count:
                    markdown_text += f"\n... and {remaining_count} more"

        # Add help text if gfm_markdown is supported
        if self.git_provider.is_supported("gfm_markdown") and _pr().get_settings().pr_reviewer.enable_help_text:
            markdown_text += "<hr>\n\n<details> <summary><strong>💡 Tool usage guide:</strong></summary><hr> \n\n"
            markdown_text += HelpMessage.get_review_usage_guide()
            markdown_text += "\n</details>\n"

        # Output the relevant configurations if enabled
        if _pr().get_settings().get('config', {}).get('output_relevant_configurations', False):
            markdown_text += show_relevant_configurations(relevant_section='pr_reviewer')

        # Output the agent run details (model, tokens, time cost) if enabled
        if _pr().get_settings().get('config', {}).get('output_run_details', False):
            markdown_text += show_run_details(self.git_provider.is_supported("gfm_markdown"))

        # P1-7: opt-in footer with the resolved-fraction metric; the same
        # number is always emitted as an OUTDATED_RATE log line by run(). Kept
        # ahead of the hidden state marker appended below.
        if _as_bool(self._pr_cfg.get("outdated_rate_footer_enabled", False)):
            metric = compute_outdated_rate(
                getattr(getattr(self, "_review_state_result", None), "state", None))
            if metric is not None:
                rate, resolved, total = metric
                markdown_text = (markdown_text or "") + (
                    f"\n\n<sub>Outdated findings rate: {resolved}/{total} resolved "
                    f"({rate * 100:.0f}%)</sub>")

        # P2-10: deterministic acceptance-criteria coverage table for linked
        # issues; "" (and therefore no section) when the flag is off or the
        # linked issue declares no AC items.
        ac_section = self._ac_traceability_section(data)
        if ac_section:
            markdown_text = (markdown_text or "") + ac_section

        # One-line merge-readiness footer; the same value is stored on the
        # run record (see pr_agent._record_review_run) for the dashboard.
        # Below 4.0 a short deterministic factor hint explains the score.
        if self._merge_readiness_score is not None:
            factor_hint = ""
            factors = getattr(self, "_merge_readiness_factors", None) or []
            if self._merge_readiness_score < 4.0 and factors:
                factor_hint = f" (factors: {', '.join(factors)})"
            verdict = score_verdict(
                self._merge_readiness_score,
                _p0_finding_count((data.get("review") or {}).get("key_issues_to_review")))
            verdict_label = _SCORE_VERDICT_LABELS.get(verdict, "")
            verdict_text = f" — {verdict_label}" if verdict_label else ""
            markdown_text = (markdown_text or "") + (
                f"\n\n<sub>Merge readiness score: "
                f"{self._merge_readiness_score:.1f}/5{verdict_text}{factor_hint}</sub>")

        # Security Hotspots section (Sonar parity): security findings the
        # verifier could not confirm, listed for human review. Collapsed by
        # default; the footer count still reports the true total.
        hotspot_count = int(getattr(self, "_hotspot_count", 0) or 0)
        hotspot_rows = getattr(self, "_hotspot_findings", None) or []
        if hotspot_rows:
            hotspot_lines = "\n".join(
                f"- `{h.get('file') or '?'}`"
                + (f":{h['line']}" if h.get("line") else "")
                + (f" — {h['header']}" if h.get("header") else "")
                for h in hotspot_rows)
            markdown_text = (markdown_text or "") + (
                f"\n\n<details><summary>⚠️ Security hotspots "
                f"({hotspot_count}) — need human review</summary>\n\n"
                f"{hotspot_lines}\n</details>")

        # Quality gate + ratings footer (SonarQube-inspired): rendered whenever
        # a gate result or ratings exist — gate is opt-in, ratings are free.
        gate = getattr(self, "_quality_gate", None)
        ratings = getattr(self, "_quality_ratings", None)
        rating_text = ""
        if isinstance(ratings, dict) and ratings:
            rating_text = (" · Quality: " + " / ".join(
                f"{q[:3].capitalize()} {ratings[q]}"
                for q in ("security", "reliability", "maintainability")
                if ratings.get(q)))
        # Sonar issue-type mix: bug / vulnerability / code smell counts.
        # Hotspots are counted inside vulnerability_count upstream, so they
        # are subtracted here to keep the two numbers disjoint.
        metrics = getattr(self, "_finding_metrics", None) or {}
        vuln_n = int(metrics.get("vulnerability_count") or 0) - hotspot_count
        issue_parts = []
        n = int(metrics.get("bug_count") or 0)
        if n:
            issue_parts.append(f"{n} bug")
        if vuln_n > 0:
            issue_parts.append(f"{vuln_n} vuln")
        n = int(metrics.get("code_smell_count") or 0)
        if n:
            issue_parts.append(f"{n} smell")
        if issue_parts:
            rating_text += " · Issues: " + "/".join(issue_parts)
        if hotspot_count:
            rating_text += f" · {hotspot_count} security hotspot{'s' if hotspot_count != 1 else ''} need review"
        if isinstance(gate, dict) and gate.get("status") in ("passed", "failed"):
            if gate["status"] == "passed":
                gate_text = "Quality gate: PASSED"
            else:
                gate_text = ("Quality gate: FAILED — "
                             + describe_failure(gate))
            markdown_text = (markdown_text or "") + (
                f"\n\n<sub>{gate_text}{rating_text}</sub>")
        elif rating_text:
            markdown_text = (markdown_text or "") + (
                f"\n\n<sub>{rating_text.strip(' ·')}</sub>")

        # Context-sources footer (showContextSources, default on): lists the
        # non-diff feeds that actually contributed to this run's prompt; ""
        # (no line) when only the diff was used.
        if repo_cfg.get("showContextSources") is not False:
            context_sources = dict(getattr(self, "_context_sources", None) or {})
            if getattr(getattr(self, "incremental", None), "is_incremental", False):
                context_sources["delta review"] = None
            context_line = _format_context_sources(context_sources)
            if context_line:
                markdown_text = (markdown_text or "") + f"\n\n{context_line}"

        # Re-review marker (notifyOnReReview, default on; Qodo
        # persistent_comment_notification): the run store proves a prior
        # successful review, so this comment updates an earlier verdict.
        if repo_cfg.get("notifyOnReReview") is not False:
            re_review_marker = self._re_review_marker()
            if re_review_marker:
                markdown_text = (markdown_text or "") + re_review_marker

        # Previous-reviews footer (showPreviousReviews, default off; Qodo
        # show_persistent_review_section): compact run-store history.
        if repo_cfg.get("showPreviousReviews") is True:
            previous_reviews = self._previous_reviews_line()
            if previous_reviews:
                markdown_text = (markdown_text or "") + previous_reviews

        # Resolved-findings section gate (showResolvedFindings, default on);
        # DISMISSED inline threads merge in as extras when the state store is
        # in play. Only computed when a state result exists to render against.
        show_resolved_findings = repo_cfg.get("showResolvedFindings") is not False
        resolved_extras = (
            self._resolved_section_extras(self._review_state_result.state)
            if show_resolved_findings and self._review_state_result is not None
            else []
        )

        if self._review_state_result is not None:
            state_result = self._review_state_result
            try:
                markdown_text = append_review_state(
                    markdown_text or "",
                    state_result.state,
                    max_chars=self._review_comment_max_chars(),
                    include_resolved=show_resolved_findings,
                    extra_resolved=resolved_extras,
                )
            except ValueError as error:
                previous_state = getattr(self, "_review_finding_previous_state", None)
                self._review_state_result = None
                self._review_state_blocked = True
                self._review_state_block_reason = _STATE_BLOCK_SIZE
                _pr().get_logger().warning(
                    f"Persistent review state did not fit the provider comment limit; "
                    f"publishing the review without advancing state: {error}"
                )
                if previous_state is not None:
                    try:
                        markdown_text = append_review_state(
                            markdown_text or "",
                            previous_state,
                            max_chars=self._review_comment_max_chars(),
                            include_resolved=show_resolved_findings,
                            extra_resolved=resolved_extras,
                        )
                    except ValueError as previous_error:
                        _pr().get_logger().warning(
                            f"Previous persistent review state also did not fit the provider "
                            f"comment limit; leaving the existing state untouched: {previous_error}"
                        )
                    else:
                        self._review_state_preserved = True

        # Emit the review to optional external sinks (stdout/file/webhook/slack/telegram); no-op unless enabled.
        # publish_output gates it so a dry run makes no external calls. The "no major issues"
        # suppression deliberately does not: that only silences the PR comment.
        # The delivery itself is left to run(), which awaits it off the event loop.
        if _pr().get_settings().config.publish_output:
            self._pending_sink_output = ("review", data.get('review', {}), markdown_text)

        # Add custom labels from the review prediction (effort, security)
        self.set_review_labels(data)

        if markdown_text is None or len(markdown_text) == 0:
            markdown_text = ""

        return markdown_text
