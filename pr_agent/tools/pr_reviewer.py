"""PR review tool: orchestrator assembled from review/ mixins.

Code motion split (R1.1): the class methods live in the mixin modules under
``pr_agent/tools/review/``; this module keeps ``__init__``, ``run()``,
``_deliver_sink_output`` and the re-export surface. Symbols patched by tests
on this namespace (get_settings, get_logger, verify_findings, ...) are read
back through this module object at call time.
"""
import asyncio
import copy
import datetime
from functools import partial

from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler
from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
from pr_agent.algo.artifacts import get_artifact_context
from pr_agent.algo.comment_identity import (
    PRReviewHeader,
    PRReviewIdentity,
    add_pr_review_identity,
)
from pr_agent.algo.finding_verifier import preexisting_tier_enabled
from pr_agent.algo.pr_processing import (
    add_ai_metadata_to_diff_files,
    retry_with_fallback_models,
)
from pr_agent.algo.prompt_fragments import render_diff_hunk_format
from pr_agent.algo.repo_context import build_repo_context
from pr_agent.algo.review_json_output import write_review_json_output
from pr_agent.algo.run_details import init_run_details, record_command_failure
from pr_agent.algo.run_output import push_outputs_async
from pr_agent.algo.skills_loader import get_skills_context
from pr_agent.algo.token_handler import TokenHandler
from pr_agent.algo.utils import ModelType
from pr_agent.config_loader import get_settings
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.git_providers.git_provider import (
    IncompleteProviderPullRequestFilesError,
    get_main_pr_language,
)
from pr_agent.log import get_logger
from pr_agent.tools.ticket_pr_compliance_check import extract_and_cache_pr_tickets

from pr_agent.tools.review.chunked_prediction_mixin import ChunkedPredictionMixin
from pr_agent.tools.review.context_attach_mixin import ContextAttachMixin
from pr_agent.tools.review.inline_comments_mixin import InlineCommentsMixin
from pr_agent.tools.review.inputs_mixin import InputsMixin
from pr_agent.tools.review.prepare_review_mixin import PrepareReviewMixin
from pr_agent.tools.review.publish_status_mixin import PublishStatusMixin
from pr_agent.tools.review.review_state_mixin import ReviewStateMixin
from pr_agent.tools.review.verification_mixin import VerificationMixin
from pr_agent.tools.review.yaml_schema_mixin import YamlSchemaMixin

__all__ = ["PRReviewer", "compute_outdated_rate"]


class PRReviewer(
    InputsMixin,
    PublishStatusMixin,
    ReviewStateMixin,
    VerificationMixin,
    ContextAttachMixin,
    ChunkedPredictionMixin,
    InlineCommentsMixin,
    PrepareReviewMixin,
    YamlSchemaMixin,
):

    """
    The PRReviewer class is responsible for reviewing a pull request and generating feedback using an AI model.
    """

    def __init__(self, pr_url: str, is_answer: bool = False, is_auto: bool = False, args: list = None,
                 ai_handler: partial[BaseAiHandler,] = LiteLLMAIHandler):
        """
        Initialize the PRReviewer object with the necessary attributes and objects to review a pull request.

        Args:
            pr_url (str): The URL of the pull request to be reviewed.
            is_answer (bool, optional): Indicates whether the review is being done in answer mode. Defaults to False.
            is_auto (bool, optional): Indicates whether the review is being done in automatic mode. Defaults to False.
            ai_handler (BaseAiHandler): The AI handler to be used for the review. Defaults to None.
            args (list, optional): List of arguments passed to the PRReviewer class. Defaults to None.
        """
        self.git_provider = get_git_provider_with_context(pr_url)
        self.args = args
        self.incremental = self.parse_incremental(args)  # -i command
        if self.incremental and self.incremental.is_incremental:
            self.git_provider.get_incremental_commits(self.incremental)

        self.main_language = get_main_pr_language(
            self.git_provider.get_languages(), self.git_provider.get_files()
        )
        self.pr_url = pr_url
        self.is_answer = is_answer
        self.is_auto = is_auto

        if self.is_answer and not self.git_provider.is_supported("get_issue_comments"):
            raise Exception(f"Answer mode is not supported for {get_settings().config.git_provider} for now")
        self.ai_handler = ai_handler()
        self.ai_handler.main_pr_language = self.main_language
        self.patches_diff = None
        self._static_triage_result = None
        # Deterministic 0-5 merge-readiness score over the verified findings;
        # set in _prepare_pr_review and reused by the run record so the
        # comment footer and repo_memory/review_runs.jsonl always agree.
        self._merge_readiness_score = None
        self._merge_readiness_factors = []
        # Context feeds that actually contributed to this run's prompt, for
        # the showContextSources footer; label -> optional count/detail.
        self._context_sources = {}
        # Chunked reviews send repo_context on the first chunk prompt only;
        # tracked on the instance (not in vars) so it survives the per-attempt
        # vars rebuild on model fallback.
        self._chunk_repo_context_sent = False
        # Lazy caches filled on first use; declared here so a reused instance
        # can never inherit a previous run's config or dismissed findings.
        self._repo_review_cfg_cache = None
        self._dismissed_key_issues_cache = None
        self._prior_runs_cache = None
        # Cached pr_reviewer settings section; request scope is fixed for the
        # lifetime of this instance, so lookups go through this instead of
        # re-resolving get_settings() at every call site.
        self._pr_cfg = get_settings().pr_reviewer
        self.remaining_files_list = []
        # State of the chunked flow, rebound by _prepare_chunked_prediction.
        self.prediction_data = None  # merged review dict; None means "parse self.prediction instead"
        self.review_chunk_count = 1
        self.review_failed_chunk_count = 0
        # chunked reviews only: every finding the chunks reported (before the merge cut it to
        # num_max_findings), and whether a chunk reached that limit on its own
        self.review_all_issues = None
        self.review_chunk_hit_limit = None
        self.partial_files_list = []
        self.prediction = None
        self._review_state_result = None
        self._review_state_blocked = False
        self._review_state_block_reason = None
        self._review_finding_previous_state = None
        self._review_state_preserved = False
        self._review_fingerprint = None
        self._review_status_findings = None
        self._pending_sink_output = None
        self._shino_review_profile = self._pr_cfg.get("review_profile", "balanced")
        self._shino_suppressions = None
        # Structured AC items for the P2-10 traceability footer; populated by
        # _attach_shino_context when pr_reviewer.ac_traceability_enabled is on.
        self._ac_traceability_items = None
        previous_findings = self._load_previous_findings_context()
        question_str, answer_str = self._get_user_answers()
        self.pr_description, self.pr_description_files = (
            self.git_provider.get_pr_description(split_changes_walkthrough=True))
        if (self.pr_description_files and get_settings().get("config.is_auto_command", False) and
                get_settings().get("config.enable_ai_metadata", False)):
            add_ai_metadata_to_diff_files(self.git_provider, self.pr_description_files)
            get_logger().debug("AI metadata added to the this command")
        else:
            get_settings().set("config.enable_ai_metadata", False)
            get_logger().debug("AI metadata is disabled for this command")

        is_ai_metadata = get_settings().get("config.enable_ai_metadata", False)
        self.vars = {
            "title": _redact_prompt_text(self.git_provider.pr.title),
            "branch": self.git_provider.get_pr_branch(),
            "description": _redact_prompt_text(self.pr_description),
            "language": self.main_language,
            "diff": "",  # empty diff for initial calculation
            "num_pr_files": self.git_provider.get_num_of_files(),
            "num_max_findings": get_settings().pr_reviewer.num_max_findings,
            "require_score": get_settings().pr_reviewer.require_score_review,
            "require_tests": get_settings().pr_reviewer.require_tests_review,
            "require_estimate_effort_to_review": get_settings().pr_reviewer.require_estimate_effort_to_review,
            "require_risk_assessment": self._pr_cfg.get("require_risk_assessment", False),
            "require_merge_recommendation": self._pr_cfg.get("require_merge_recommendation", False),
            "require_failure_modes": self._pr_cfg.get("require_failure_modes", False),
            "require_priority_files": self._pr_cfg.get("require_priority_files", False),
            "require_estimate_contribution_time_cost": (
                get_settings().pr_reviewer.require_estimate_contribution_time_cost
            ),
            'require_can_be_split_review': get_settings().pr_reviewer.require_can_be_split_review,
            'require_security_review': get_settings().pr_reviewer.require_security_review,
            'require_todo_scan': self._pr_cfg.get("require_todo_scan", False),
            'question_str': _redact_prompt_text(question_str),
            'answer_str': _redact_prompt_text(answer_str),
            "extra_instructions": get_settings().pr_reviewer.extra_instructions,
            "artifact_context": get_artifact_context("pr_reviewer"),
            "skills_context": get_skills_context(),
            "repo_context": build_repo_context(self.git_provider),
            "previous_findings": _redact_prompt_text(previous_findings),
            "commit_messages_str": _redact_prompt_text(self.git_provider.get_commit_messages()),
            "custom_labels": "",
            "enable_custom_labels": get_settings().config.enable_custom_labels,
            "is_ai_metadata": is_ai_metadata,
            "diff_hunk_format": render_diff_hunk_format(
                include_line_numbers=_review_include_line_numbers(),
                include_ai_metadata=is_ai_metadata,
            ),
            "related_tickets": get_settings().get('related_tickets', []),
            "related_tickets_omitted": 0,
            # Chunked reviews only: findings already reported by earlier chunks, rendered
            # into the user prompt so later chunks do not repeat them (chunk_context.py).
            "already_found_findings": "",
            'duplicate_prompt_examples': get_settings().config.get('duplicate_prompt_examples', False),
            # Opt-in pre-existing tier: adds the `origin` field to the findings
            # schema and rubric-anchored verifier prompts (`reasoning` and
            # `confidence` are unconditional since P3.12).
            "preexisting_tier": preexisting_tier_enabled(get_settings().pr_reviewer),
            "date": datetime.datetime.now().strftime('%Y-%m-%d'),
        }

        self.token_handler = TokenHandler(
            self.git_provider.pr,
            self.vars,
            get_settings().pr_review_prompt.system,
            get_settings().pr_review_prompt.user
        )

    def __getattr__(self, name):
        # Instances built via __new__ (tests) skip __init__ and its cached
        # _pr_cfg; resolve the section lazily so they keep working.
        if name == "_pr_cfg":
            return get_settings().pr_reviewer
        raise AttributeError(name)

    async def run(self) -> None:
        init_run_details()
        self.partial_files_list = []
        for name in ("_chunked_patches_diff_list", "_chunked_remaining_files_list", "_chunked_partial_files_list",
                     "_chunked_results", "_chunked_primary_model"):
            self.__dict__.pop(name, None)
        progress_response = None
        partial_review_error = None
        review_error = None
        review_failed = False
        persistent_write_failed = False
        self._progress_response = None
        self._progress_prefix = REVIEW_PROGRESS_COMMENT
        self._chunk_progress = None
        self._structured_review_data = None
        self._review_status_findings = None
        try:
            if not self.git_provider.get_files():
                get_logger().info(f"PR has no files: {self.pr_url}, skipping review")
                return None

            if self.incremental.is_incremental:
                can_run = self._can_run_incremental_review()
                # If the gate disabled incremental (e.g., commits_range is None), fall through to full review.
                if not can_run and self.incremental.is_incremental:
                    return None
                if not self.incremental.is_incremental:
                    # Reload the findings the incremental mode left out, for the fallback full review.
                    self.vars["previous_findings"] = self._load_previous_findings_context()

            get_logger().info(f'Reviewing PR: {self.pr_url} ...')
            relevant_configs = {'pr_reviewer': dict(get_settings().pr_reviewer),
                                'config': dict(get_settings().config)}
            get_logger().debug("Relevant configs", artifacts=relevant_configs)

            if (
                self.incremental.is_incremental
                and hasattr(self.git_provider, "unreviewed_files_map")
                and not self.git_provider.unreviewed_files_map
            ):
                get_logger().info(f"Incremental review is enabled for {self.pr_url} but there are no new files")
                previous_review_url = ""
                if hasattr(self.git_provider, "previous_review") and self.git_provider.previous_review is not None:
                    previous_review_url = getattr(self.git_provider.previous_review, "html_url", "") or ""
                if get_settings().config.publish_output:
                    self.git_provider.publish_comment(f"Incremental Review Skipped\n"
                                    f"No files were changed since the [previous PR Review]({previous_review_url})")
                return None

            if self._maybe_skip_unchanged_review():
                return None

            # ticket extraction if exists
            await extract_and_cache_pr_tickets(self.git_provider, self.vars)
            self._raw_prompt_vars = copy.deepcopy(self.vars)

            # publishInProgressComment (Qodo publish_in_progress_comment):
            # auto commands publish no progress comment by default; the repo
            # config opts them into the same temporary-comment mechanism
            # manual commands already use — one comment, removed in `finally`.
            in_progress_comment = (
                get_settings().config.publish_output
                and self._repo_review_config().get("publishInProgressComment") is True)
            if get_settings().config.publish_output and (
                    not get_settings().config.get('is_auto_command', False)
                    or in_progress_comment):
                self._progress_prefix = (IN_PROGRESS_REVIEW_COMMENT
                                         if in_progress_comment
                                         else REVIEW_PROGRESS_COMMENT)
                progress_response = self.git_provider.publish_comment(
                    self._progress_prefix, is_temporary=True)
                # A chunked run rewrites this temporary comment in place. The chunk count is
                # only known once the diff is split, so the reporter is built there; all this
                # run keeps is the handle.
                self._progress_response = progress_response

            try:
                await retry_with_fallback_models(self._prepare_prediction, model_type=ModelType.REGULAR,
                                                 git_provider=self.git_provider)
            except Exception as error:
                if not self._merge_cached_review_chunks():
                    raise
                partial_review_error = error
                get_logger().warning("Fallback models exhausted; publishing successful review chunks")
            if not self.prediction:
                return None

            # _prepare_pr_review runs the finding verifier, whose sync wrapper
            # blocks on a worker-loop .result(); run it off the event loop so a
            # long verification cannot freeze the webhook server's loop.
            pr_review = await asyncio.to_thread(self._prepare_pr_review)
            get_logger().debug("PR output", artifact=pr_review)

            # Deliver the review to the external sinks before anything else, so a sink
            # still receives it when the publishing below fails.
            await self._deliver_sink_output()

            if not pr_review:
                raise ValueError("Failed to prepare review output")

            # mergeRiskLabels (Qodo pr_risk publish_labels): sync the single
            # merge-risk:* label to the deterministic score now that the review
            # completed. Best-effort — a label failure never affects the run.
            self._maybe_apply_merge_risk_label()
            # reviewEffortLabels: same replace-one-label pattern for the
            # review-effort:* band derived from PR size.
            self._maybe_apply_review_effort_label()
            # preMergeChecks: append a bounded warning block to the summary
            # when a configured check is failing or unreported.
            pr_review = self._maybe_append_pre_merge_checks(pr_review)

            state_result = getattr(self, "_review_state_result", None)
            state_changed = bool(state_result and state_result.changed)
            state_blocked = getattr(self, "_review_state_blocked", False)
            should_publish = get_settings().config.publish_output and (
                self._should_publish_review_no_suggestions(pr_review)
                or state_changed
                or state_blocked
                or self.review_failed_chunk_count > 0
            )
            if not should_publish:
                reason = "Review output is not published"
                if get_settings().config.publish_output:
                    reason += ": no major issues detected."
                get_logger().info(reason)
                get_settings().data = {"artifact": pr_review}
                return

            # publish the review
            if getattr(self.git_provider, "_review_body_published", False):
                get_logger().info("Review summary already published as GitHub Pull Request Review object; skipping duplicate issue comment.")
                self._resolve_fixed_finding_threads(state_result)
                return
            # Providers that support it (GitLab) can post the review's final comment as a resolvable thread.
            # This intent applies to the review only - never to status comments or the output of other tools.
            review_thread_kwargs = {"as_thread": True} if self.git_provider.should_publish_review_as_thread() else {}
            state_block_reason = getattr(self, "_review_state_block_reason", None)
            if state_blocked and (
                state_block_reason == _STATE_BLOCK_INVALID_MARKER
                or (
                    state_block_reason == _STATE_BLOCK_SIZE
                    and getattr(self, "_review_state_preserved", False)
                )
            ):
                get_logger().warning(
                    "Review finding state cannot be written safely; replacing the persistent review "
                    "with a clean state marker"
                )
                persistent_args = dict(
                    initial_header=f"{PRReviewHeader.REGULAR.value} 🔍",
                    update_header=True,
                    final_update_message=False,
                    identity_marker=PRReviewIdentity.REGULAR.value,
                    legacy_initial_header=f"{PRReviewHeader.REGULAR.value} 🔍",
                    require_agent_authorship=True,
                    fallback_on_error=False,
                    **review_thread_kwargs,
                )
                persistent_write_failed = True
                result = self.git_provider.publish_persistent_comment_full(
                    pr_review, **persistent_args
                )
                persistent_write_failed = not self._persistent_publish_succeeded(result)
                if persistent_write_failed:
                    review_failed = True
            elif state_blocked:
                get_logger().warning(
                    "Review finding state is blocked by review data or provider read failure; "
                    "publishing without changing persistent state"
                )
                self.git_provider.publish_comment(
                    self._as_non_authoritative_review(pr_review),
                    **review_thread_kwargs,
                )
            elif get_settings().pr_reviewer.persistent_comment and not self.incremental.is_incremental:
                final_update_message = get_settings().pr_reviewer.final_update_message
                persistent_args = dict(
                    initial_header=pr_review.split("\n", 1)[0],
                    update_header=True,
                    final_update_message=final_update_message,
                    identity_marker=PRReviewIdentity.REGULAR.value,
                    legacy_initial_header=f"{PRReviewHeader.REGULAR.value} 🔍",
                    **review_thread_kwargs,
                )
                if not self._review_finding_state_in_play():
                    self.git_provider.publish_persistent_comment(pr_review, **persistent_args)
                elif state_result is not None:
                    persistent_args["require_agent_authorship"] = True
                    persistent_args["fallback_on_error"] = False
                    persistent_write_failed = True
                    result = self.git_provider.publish_persistent_comment_full(
                        pr_review, **persistent_args
                    )
                    persistent_write_failed = not self._persistent_publish_succeeded(result)
                    if persistent_write_failed:
                        review_failed = True
                elif self._publish_review_check_run(pr_review):
                    pass
                elif self._review_comment_authorship_available():
                    persistent_args["require_agent_authorship"] = True
                    persistent_args["fallback_on_error"] = False
                    persistent_write_failed = True
                    result = self.git_provider.publish_persistent_comment_full(
                        pr_review, **persistent_args
                    )
                    persistent_write_failed = not self._persistent_publish_succeeded(result)
                    if persistent_write_failed:
                        review_failed = True
                elif self._persistent_review_comment_exists() is False:
                    # There is no review comment to replace, so creating one cannot overwrite
                    # a comment PR-Agent did not author. An identity this deployment cannot
                    # resolve is not a reason to demote the canonical review.
                    self.git_provider.publish_persistent_comment(pr_review, **persistent_args)
                else:
                    # An unverified provider identity must never update a canonical review.
                    self.git_provider.publish_comment(
                        self._as_non_authoritative_review(pr_review),
                        **review_thread_kwargs,
                    )

            else:
                if self.git_provider.supports_review_comment_identity() is True:
                    identity_marker = (
                        PRReviewIdentity.INCREMENTAL.value
                        if self.incremental.is_incremental
                        else PRReviewIdentity.REGULAR.value
                    )
                    pr_review = add_pr_review_identity(pr_review, identity_marker, self.git_provider)
                self.git_provider.publish_comment(pr_review, **review_thread_kwargs)
            self._resolve_fixed_finding_threads(state_result)
        except Exception as e:
            review_error = e
            review_failed = True
            get_logger().error(f"Failed to review PR: {e}")
            if (
                isinstance(e, IncompleteProviderPullRequestFilesError)
                or get_settings().config.get("propagate_tool_errors", False)
            ):
                raise
        finally:
            self._chunk_progress = None
            if progress_response is not None:
                try:
                    self.git_provider.remove_comment(progress_response)
                except Exception as e:
                    get_logger().exception(f"Failed to remove review progress comment, error: {e}")
            if review_failed:
                # Record the failure here, where `review_failed` is consumed: the branches above
                # set it and go on to publish a failure comment instead of raising, so the run
                # would otherwise report success. `command_failed()` is what the GitHub Action
                # runner and the reaction outcomes read.
                record_command_failure()
            if (
                review_failed
                and not isinstance(review_error, IncompleteProviderPullRequestFilesError)
                and get_settings().config.publish_output
                and _as_bool(self._pr_cfg.get("publish_review_failure_comment", True))
                and (
                    persistent_write_failed
                    or not get_settings().config.get("is_auto_command", False)
                )
            ):
                try:
                    self.git_provider.publish_comment(_review_failure_comment(review_error))
                except Exception as e:
                    get_logger().exception(f"Failed to publish review failure result, error: {e}")
            # P1-4/P1-7 side effects: the commit status and the outdated-rate
            # log line. Both are best-effort and must never affect the review.
            self._publish_review_commit_status(review_failed=review_failed, review_error=review_error)
            self._log_outdated_rate()
            # P1-3: conservative auto-approve. Runs only after the review
            # outcome is known; internally gated on publish_output, findings,
            # draft status, allowlist and the per-repo rate limit, and never
            # approves a failed/skipped review.
            await asyncio.to_thread(self._maybe_auto_approve, review_failed=review_failed)
            if (partial_review_error is not None and not review_failed
                    and get_settings().config.get("propagate_tool_errors", False)):
                raise partial_review_error
            if not review_failed and self._structured_review_data is not None:
                write_review_json_output(self._structured_review_data)

    async def _deliver_sink_output(self) -> None:
        """Deliver the prepared review to the external sinks, if there is one.

        The sinks do blocking HTTP and file I/O, so the delivery runs in a worker
        thread. Awaiting it keeps the event loop responsive and still delivers the
        output before the command returns.
        """
        pending = getattr(self, "_pending_sink_output", None)
        if pending is None:
            return
        self._pending_sink_output = None
        message_type, payload, markdown = pending
        await push_outputs_async(message_type, payload=payload, markdown=markdown)


# ---------------------------------------------------------------------------
# Re-exports (R1.1 code motion): keep the historical module surface importable
# from pr_agent.tools.pr_reviewer. noqa: F401 - re-export is the point.
# ---------------------------------------------------------------------------
from pr_agent.algo import repo_review_config  # noqa: F401,E402
from pr_agent.algo import review_run_store  # noqa: F401,E402
from pr_agent.algo.finding_verifier import verify_findings  # noqa: F401,E402
from pr_agent.algo.finding_verifier import is_enabled as _finding_verification_enabled  # noqa: F401,E402
from pr_agent.algo.repo_knowledge import collect_repo_knowledge  # noqa: F401,E402
from pr_agent.tools.review.ac_traceability import (  # noqa: F401,E402
    _AC_TRACE_MAX_ITEMS,
    _AC_TRACE_THRESHOLD,
    _AC_TRACE_TOKEN_RE,
    _AC_TRACE_STOPWORDS,
    _ac_trace_score,
    _ac_trace_table_cell,
    _ac_trace_tokens,
    _ac_traceability_markdown,
)
from pr_agent.tools.review.auto_approve_state import (  # noqa: F401,E402
    _AUTO_APPROVE_MIN_INTERVAL_SECONDS,
    _AUTO_APPROVE_SEVERITY_RANK,
    _AUTO_APPROVE_STATE_FILE,
    _AUTO_APPROVE_VERDICT_CONFIRMED,
    _auto_approve_last_approved_at,
    _auto_approve_rate_limited,
    _auto_approve_state_path,
    _read_auto_approve_state,
    _record_auto_approve,
)
from pr_agent.tools.review.chunked_prediction_mixin import (  # noqa: F401,E402
    _CHUNK_REPO_CONTEXT_ONCE,
)
from pr_agent.tools.review.commit_suggestions import (  # noqa: F401,E402
    _SUGGESTION_FENCE_RE,
    _SUGGESTION_OPENER_LINE_RE,
    _fix_commit_suggestions_enabled,
    _is_fence_only_line,
    _preserve_commit_suggestion_fences,
)
from pr_agent.tools.review.findings_ranking import (  # noqa: F401,E402
    _CONTEXT_SOURCE_ORDER,
    _DEFAULT_SUMMARY_FINDINGS_CAP,
    _EFFORT_BAND_BY_PRESET,
    _LARGE_DIFF_MIN_FILES,
    _LARGE_DIFF_MIN_HUNKS,
    _MERGE_RISK_FACTOR_LIMIT,
    _REVIEW_HISTORY_COMMANDS,
    _SCORE_VERDICT_LABELS,
    _SEVERITY_RANK,
    _finding_section_enabled,
    _format_context_sources,
    _issue_meets_inline_floor,
    _issue_severity_rank,
    _merge_risk_factor_hints,
    _p0_finding_count,
    _strip_fenced_code_blocks,
    _summary_findings_cap,
    _top_findings_by_severity,
    MERGE_RISK_LABEL_PREFIX,
    REVIEW_EFFORT_LABEL_PREFIX,
    merge_risk_label_for_score,
    review_effort_label_for_preset,
)
from pr_agent.tools.review.prepare_review_mixin import (  # noqa: F401,E402
    MAX_REVIEW_COVERAGE_FILES,
)
from pr_agent.tools.review.prompt_context import (  # noqa: F401,E402
    _DIR_INSTRUCTION_CANDIDATES,
    _DIR_INSTRUCTIONS_MAX_CHARS,
    _DIR_INSTRUCTIONS_MAX_DIRS,
    _DIR_INSTRUCTIONS_PER_FILE_CHARS,
    _DIR_INSTRUCTIONS_SECTION_RE,
    _REPO_INSTRUCTION_CANDIDATES,
    _REPO_INSTRUCTIONS_MAX_CHARS,
    _REPO_INSTRUCTIONS_SECTION_RE,
    _RK_SECTION_HEADERS,
    _RK_SHED_ORDER,
    _dir_instructions_block,
    _repo_instructions_block,
    _shed_repo_context_section,
)
from pr_agent.tools.review.review_state_mixin import (  # noqa: F401,E402
    _STATE_BLOCK_INVALID_MARKER,
    _STATE_BLOCK_READ_ERROR,
    _STATE_BLOCK_REVIEW_DATA,
    _STATE_BLOCK_SIZE,
)
from pr_agent.tools.review.status_helpers import (  # noqa: F401,E402
    IN_PROGRESS_REVIEW_COMMENT,
    REVIEW_PROGRESS_COMMENT,
    _REVIEW_FAILURE_REASONS,
    _REVIEW_STATUS_CONTEXT,
    _UNKNOWN_REVIEW_FAILURE_REASON,
    _as_bool,
    _exception_chain_text,
    _redact_prompt_text,
    _review_ensemble_passes,
    _review_failure_comment,
    _review_include_line_numbers,
    _review_status_description,
    _review_status_findings_summary,
    compute_outdated_rate,
)
from pr_agent.tools.review.thread_matching import (  # noqa: F401,E402
    _FINDING_THREAD_MARKER_RE,
    _finding_header_text,
    _thread_matches_finding,
)
from pr_agent.tools.review.verification_mixin import (  # noqa: F401,E402
    _business_logic,
    _existence_check,
    _static_triage,
)
from pr_agent.tools.review.context_attach_mixin import (  # noqa: F401,E402
    collect_path_based_rules,
    extract_developer_suppressions,
    fetch_linked_issue_ac_items,
    fetch_linked_issues_context,
)
