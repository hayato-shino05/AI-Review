"""Chunked/ensemble review prediction flow: diff chunk planning, progress
comment, per-chunk review calls and chunk merge."""

import copy
import re

from pr_agent.algo.chunk_context import (
    permute_diff_order,
    summarize_findings_for_prompt,
)
from pr_agent.algo.pr_processing import (
    OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD,
    OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
    FallbackEligibleError,
    PreparedPRDiff,
    append_filtered_file_names,
    get_pr_diff,
    get_pr_multi_diffs,
)
from pr_agent.algo.review_merge import (
    all_key_issues,
    chunk_hit_findings_limit,
    merge_review_chunks,
)
from pr_agent.algo.run_details import get_run_details
from pr_agent.algo.run_details import record_model_used, stage_scope
from pr_agent.algo.token_budget import AttemptTokenBudget
from pr_agent.tools.progress_comment import ChunkProgressReporter
from pr_agent.tools.review.prompt_context import _RK_SHED_ORDER
from pr_agent.tools.review.prompt_context import _shed_repo_context_section
from pr_agent.tools.review.status_helpers import (
    REVIEW_PROGRESS_COMMENT,
    _as_bool,
    _review_ensemble_passes,
)
from pr_agent.tools.ticket_pr_compliance_check import (
    fit_related_tickets_to_prompt_budget,
)


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


# Chunked reviews resend the same self.vars (including the multi-KB
# ``repo_context``) on every chunk call; send it only on the first chunk.
# Overridable per repo via ``pr_reviewer.chunk_repo_context_once``.
_CHUNK_REPO_CONTEXT_ONCE = True


class ChunkedPredictionMixin:
    async def _prepare_prediction(self, model: str) -> None:
        # Each model attempt owns a fresh result. A malformed primary must not
        # leave state that can be mistaken for a successful fallback response.
        self.prediction = None
        self.prediction_data = None
        self.review_chunk_count = 1
        self.review_failed_chunk_count = 0
        self.review_all_issues = None
        self.review_chunk_hit_limit = None
        self.partial_files_list = []
        raw_prompt_vars = getattr(self, "_raw_prompt_vars", getattr(self, "vars", None))
        ai_handler = getattr(self, "ai_handler", None)
        output_token_reserve = getattr(
            ai_handler, "get_output_token_reserve", None
        )
        if raw_prompt_vars is not None:
            try:
                self.vars, self.token_handler = fit_related_tickets_to_prompt_budget(
                    self.git_provider.pr,
                    raw_prompt_vars,
                    _pr().get_settings().pr_review_prompt.system,
                    _pr().get_settings().pr_review_prompt.user,
                    model,
                    ai_handler=ai_handler,
                    output_token_reserve=output_token_reserve,
                )
            except FallbackEligibleError:
                if not raw_prompt_vars.get("previous_findings"):
                    raise
                _pr().get_logger().warning(f"Earlier findings do not fit the prompt budget for {model}, omitting them")
                self.vars, self.token_handler = fit_related_tickets_to_prompt_budget(
                    self.git_provider.pr,
                    dict(raw_prompt_vars, previous_findings=""),
                    _pr().get_settings().pr_review_prompt.system,
                    _pr().get_settings().pr_review_prompt.user,
                    model,
                    ai_handler=ai_handler,
                    output_token_reserve=output_token_reserve,
                )
        chunking_enabled = self._pr_cfg.get("enable_large_pr_chunking", False)
        diff_kwargs = {
            "add_line_numbers_to_hunks": True,
            "disable_extra_lines": False,
            "return_remaining_files": True,
        }
        if callable(output_token_reserve):
            diff_kwargs["output_token_reserve"] = output_token_reserve
        if chunking_enabled:
            diff_kwargs["return_prepared"] = True
        output = get_pr_diff(self.git_provider, self.token_handler, model, **diff_kwargs)
        if isinstance(output, PreparedPRDiff):
            self.patches_diff = output.diff
            self.remaining_files_list = output.remaining_files_list
        elif isinstance(output, tuple):
            self.patches_diff, self.remaining_files_list = output
        else:
            self.patches_diff = output
            self.remaining_files_list = []

        # Resume an incomplete chunk plan even when a fallback model can fit the full diff.
        # Otherwise, the single-call path would bypass cached successful chunks.
        has_incomplete_chunk_plan = hasattr(self, "_chunked_patches_diff_list")
        # Attach Shino context (path rules, linked issues, developer
        # suppressions) BEFORE either review path consumes self.vars. It used to
        # run only on the single-call path, so chunked reviews of large PRs
        # never saw it. vars is rebuilt from _raw_prompt_vars on each model
        # attempt, so this stays idempotent across fallbacks.
        if self.patches_diff or self.remaining_files_list or has_incomplete_chunk_plan:
            await self._attach_review_contexts()
        if chunking_enabled and (self.remaining_files_list or has_incomplete_chunk_plan):
            prepared_diff = output if isinstance(output, PreparedPRDiff) else None
            if await self._prepare_chunked_prediction(model, prepared_diff):
                return

        if self.patches_diff:
            _pr().get_logger().debug("PR diff", diff=self.patches_diff)
            ensemble_passes = _review_ensemble_passes()
            if ensemble_passes > 1:
                await self._ensemble_predictions(model, ensemble_passes)
            else:
                prediction = await self._get_prediction(model)
                self._load_valid_review_yaml(prediction)
                self.prediction = prediction
        elif not self.remaining_files_list and not self.partial_files_list:
            # Every changed file was filtered out (lockfile, asset, ignore rule), so there is
            # nothing left to review. Skip the model chain instead of failing the command.
            _pr().get_logger().info(f"PR has no analyzable files: {self.pr_url}, skipping review")
        else:
            _pr().get_logger().warning(f"Empty diff for PR: {self.pr_url}")
            raise FallbackEligibleError(f"No PR diff fits the /review request for {model}")

    def _review_progress_body(self, line: str) -> str:
        """Render the temporary review placeholder plus the current chunk progress line."""
        prefix = getattr(self, "_progress_prefix", REVIEW_PROGRESS_COMMENT)
        return f"{prefix} {line}" if line else prefix

    def _chunk_progress_reporter(self, total: int, completed: int = 0) -> ChunkProgressReporter | None:
        """Report chunk progress by rewriting the temporary review comment in place.

        A chunked run makes several parallel model calls plus retries that can take minutes,
        so the placeholder is kept current. Returns None when the comment cannot be edited
        back (output-only providers) or when progress reporting is turned off, which leaves
        the run with today's frozen placeholder.
        """
        comment = getattr(self, "_progress_response", None)
        settings = _pr().get_settings()
        if not settings.config.get("publish_output_progress", True):
            return None
        # A missing comment falls through: create() then serves the check-run sink alone,
        # which is the only progress channel automatic commands have.
        return ChunkProgressReporter.create(
            self.git_provider,
            comment,
            getattr(self, "_progress_prefix", REVIEW_PROGRESS_COMMENT),
            total=total,
            body_builder=self._review_progress_body,
            label="review",
            completed=completed,
        )

    async def _prepare_chunked_prediction(self, model: str,
                                          prepared_diff: PreparedPRDiff | None = None) -> bool:
        """Review a too-large diff in chunks and merge the per-chunk verdicts.

        Returns False when chunking does not apply, leaving the single-call flow in place.
        """
        patches_diff_list = getattr(self, "_chunked_patches_diff_list", None)
        if patches_diff_list is not None:
            self._resize_pending_review_chunks(model)
            patches_diff_list = self._chunked_patches_diff_list
        if patches_diff_list is not None and self._chunked_remaining_files_list:
            self._include_newly_reviewable_files(model)
        if patches_diff_list is None:
            multi_diff_kwargs = {
                "max_calls": self._pr_cfg.get("max_number_of_calls", 3),
                "add_line_numbers": True,
                "return_coverage": True,
                "include_filtered_file_names": False,
            }
            output_token_reserve = getattr(
                getattr(self, "ai_handler", None), "get_output_token_reserve", None
            )
            if callable(output_token_reserve):
                multi_diff_kwargs["output_token_reserve"] = output_token_reserve
            if prepared_diff is not None:
                multi_diff_kwargs["prepared_diff"] = prepared_diff
            coverage = get_pr_multi_diffs(
                self.git_provider,
                self.token_handler,
                model,
                **multi_diff_kwargs)
            patches_diff_list = coverage.chunks
            self._chunked_patches_diff_list = patches_diff_list
            self._chunked_remaining_files_list = coverage.remaining_files_list
            self._chunked_partial_files_list = coverage.partial_files_list
            self._chunked_primary_model = model
        if len(patches_diff_list) < 2:
            _pr().get_logger().info("Large-diff chunking produced a single chunk, reviewing the PR in one call")
            return False

        _pr().get_logger().info(f"Number of PR chunk calls: {len(patches_diff_list)}")
        _pr().get_logger().debug("PR diff chunks", artifact=patches_diff_list)
        chunk_results = getattr(self, "_chunked_results", {})
        pending_indices = [index for index in range(len(patches_diff_list)) if index not in chunk_results]
        filtered_files = getattr(self.git_provider, "get_filtered_diff_file_names", lambda: [])()
        if isinstance(filtered_files, (list, tuple)) and filtered_files:
            attempt_budget = self._review_attempt_budget(model)
            max_tokens = attempt_budget.token_handler.prompt_tokens + attempt_budget.available_tokens(
                OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True, clamp=False,
            )
            prompts = [append_filtered_file_names(
                patches_diff_list[index], self.git_provider, attempt_budget.token_handler, max_tokens,
            ) for index in pending_indices]
        else:
            prompts = [patches_diff_list[index] for index in pending_indices]
        # A fallback model starts a new batch, so clear the previous attempt's line first.
        # Otherwise it stays on screen at "N of N" and the new attempt's first chunk rewinds
        # it; the chunks an earlier attempt finished are counted through `completed` below.
        previous_progress = getattr(self, "_chunk_progress", None)
        if previous_progress is not None:
            await previous_progress.reset_to_base()
        self._chunk_progress = self._chunk_progress_reporter(
            len(patches_diff_list),
            completed=len(patches_diff_list) - len(pending_indices),
        )
        # Chunks run sequentially (not asyncio.gather) so each chunk's prompt can
        # carry a summary of the findings earlier chunks already reported; later
        # chunks are told not to repeat them (chunk_context.summarize_findings_for_prompt).
        # Cached chunks from a previous attempt seed the summary, and every
        # validated chunk extends it, so a fallback-model retry keeps the context.
        prior_findings_enabled = _as_bool(
            self._pr_cfg.get("chunk_prior_findings_summary", True))
        accumulated_findings = []
        if prior_findings_enabled:
            for cached_index in sorted(chunk_results):
                cached_issues = ((chunk_results[cached_index][1].get("review") or {})
                                 .get("key_issues_to_review"))
                if isinstance(cached_issues, list):
                    accumulated_findings.extend(cached_issues)
        # repo_context is identical for every chunk (it comes from self.vars,
        # rebuilt per model attempt), so only the first chunk prompt carries
        # it; later chunks get an empty value the template already skips.
        # _chunk_repo_context_sent lives on the instance, so the dedup survives
        # the vars rebuild on fallback and cached chunks are never resent.
        repo_context_once = _CHUNK_REPO_CONTEXT_ONCE and _as_bool(
            self._pr_cfg.get("chunk_repo_context_once", True))
        chunk_errors = []
        try:
            for chunk_index, prompt in zip(pending_indices, prompts, strict=True):
                if prior_findings_enabled:
                    self.vars["already_found_findings"] = summarize_findings_for_prompt(
                        accumulated_findings, token_budget=500)
                include_repo_context = not (
                    repo_context_once
                    and getattr(self, "_chunk_repo_context_sent", False))
                try:
                    prediction = await self._review_chunk(
                        model, prompt, include_repo_context=include_repo_context)
                    if include_repo_context:
                        self._chunk_repo_context_sent = True
                except Exception as error:
                    chunk_errors.append(error)
                    _pr().get_logger().warning(f"Failed to review chunk {chunk_index + 1}; retaining successful chunks",
                                         artifact={"error": error})
                    continue
                try:
                    data = self._load_valid_review_yaml(prediction, source=f"review chunk {chunk_index + 1}")
                except Exception as error:
                    chunk_errors.append(error)
                    _pr().get_logger().warning(f"Failed to parse review chunk {chunk_index + 1}; retrying it with fallback",
                                         artifact={"error": error})
                    continue
                self._validate_review_schema(data)
                chunk_results[chunk_index] = (prediction, data, model)
                if prior_findings_enabled:
                    chunk_issues = ((data.get("review") or {}).get("key_issues_to_review"))
                    if isinstance(chunk_issues, list):
                        accumulated_findings.extend(chunk_issues)
        finally:
            # The "already reported findings" block must never leak into an
            # unrelated prompt when the loop exits early (schema validation or
            # any other exception escaping a chunk).
            if prior_findings_enabled:
                self.vars["already_found_findings"] = ""
        self._chunked_results = chunk_results
        if self._chunk_progress is not None:
            await self._chunk_progress.set_failed(len(patches_diff_list) - len(chunk_results))

        if len(chunk_results) < len(patches_diff_list):
            if chunk_errors:
                raise chunk_errors[0]
            raise FallbackEligibleError("No valid review output was produced for one or more chunks")

        return self._merge_cached_review_chunks()

    def _resize_pending_review_chunks(self, model: str) -> None:
        """Split oversized pending chunks at file boundaries while preserving result order."""
        chunks = self._chunked_patches_diff_list
        results = getattr(self, "_chunked_results", {})
        attempt_budget = self._review_attempt_budget(model)
        chunk_limit = attempt_budget.available_tokens(
            OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
            preserve_minimum=True,
        )
        max_calls = self._pr_cfg.get("max_number_of_calls", 3)
        resized, retained = [], {}
        for index, chunk in enumerate(chunks):
            if index in results:
                retained[len(resized)] = results[index]
                resized.append(chunk)
                continue
            if attempt_budget.count_tokens(chunk) <= chunk_limit:
                resized.append(chunk)
                continue
            sections = re.split(r"(?=^## File: ')", chunk, flags=re.MULTILINE)
            parts, current = [], ""
            for section in sections:
                if current and attempt_budget.count_tokens(current + section) > chunk_limit:
                    parts.append(current)
                    current = ""
                current += section
            if current:
                parts.append(current)
            reserved = len(chunks) - index - 1
            if (parts and len(resized) + len(parts) + reserved <= max_calls
                    and all(attempt_budget.count_tokens(part) <= chunk_limit for part in parts)):
                resized.extend(parts)
            else:
                # Retain unsplittable work for a later model and report it as failed if none can fit it.
                resized.append(chunk)
        self._chunked_patches_diff_list = resized
        self._chunked_results = retained

    def _include_newly_reviewable_files(self, model: str) -> None:
        """Add newly fitting files to pending work without resending successful chunks."""
        chunks = self._chunked_patches_diff_list
        results = getattr(self, "_chunked_results", {})
        remaining = self._chunked_remaining_files_list
        pending = [index for index in range(len(chunks)) if index not in results]
        attempt_budget = self._review_attempt_budget(model)
        chunk_limit = attempt_budget.available_tokens(
            OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
            preserve_minimum=True,
        )
        max_calls = self._pr_cfg.get("max_number_of_calls", 3)
        included = set()
        for section in re.split(r"(?=^## File: ')", self.patches_diff or "", flags=re.MULTILINE):
            match = re.match(r"## File: '(.*)'\n", section)
            if not match or match[1] not in remaining or match[1] in included:
                continue
            for index in pending:
                combined = chunks[index] + "\n\n" + section
                if attempt_budget.count_tokens(combined) <= chunk_limit:
                    chunks[index] = combined
                    included.add(match[1])
                    break
            else:
                if len(chunks) < max_calls and attempt_budget.count_tokens(section) <= chunk_limit:
                    pending.append(len(chunks))
                    chunks.append(section)
                    included.add(match[1])
        self._chunked_remaining_files_list = [name for name in remaining if name not in included]

    def _review_attempt_budget(self, model: str) -> AttemptTokenBudget:
        """Return the model-bound budget used for review chunk planning and dispatch."""
        return AttemptTokenBudget.for_attempt(
            model,
            self.token_handler,
            output_token_reserve=getattr(self.ai_handler, "get_output_token_reserve", None),
        )

    def _merge_cached_review_chunks(self) -> bool:
        """Merge successful chunks in order, retaining incomplete coverage after exhausted retries."""
        chunk_results = getattr(self, "_chunked_results", {})
        if not chunk_results:
            return False

        # Keep raw text for logging only; use the merged verdict from self.prediction_data.
        indices = sorted(chunk_results)
        raw_predictions = [chunk_results[index][0] for index in indices]
        chunk_outputs = [chunk_results[index][1] for index in indices]
        self.prediction = "\n".join(raw_predictions)
        try:
            max_findings = int(_pr().get_settings().pr_reviewer.num_max_findings)
        except (TypeError, ValueError):
            max_findings = None
        raw_vars = getattr(self, "_raw_prompt_vars", None) or getattr(self, "vars", None) or {}
        self.prediction_data = merge_review_chunks(
            chunk_outputs, related_tickets=raw_vars.get("related_tickets"), max_findings=max_findings)
        self.review_all_issues = all_key_issues(chunk_outputs)
        self.review_chunk_hit_limit = (
            None if max_findings is None else chunk_hit_findings_limit(chunk_outputs, max_findings))
        self.review_chunk_count = len(self._chunked_patches_diff_list)
        self.review_failed_chunk_count = self.review_chunk_count - len(chunk_results)
        self.remaining_files_list = self._chunked_remaining_files_list
        self.partial_files_list = self._chunked_partial_files_list
        models = list(dict.fromkeys(chunk_results[index][2] for index in indices))
        details = get_run_details()
        if details is not None:
            details.models_used = models
            for model in models:
                record_model_used(model, is_fallback=model != self._chunked_primary_model)
        return True

    async def _review_chunk(self, model: str, prompt: str,
                            include_repo_context: bool = True) -> str:
        """Review one chunk, then advance the in-place progress comment it runs under."""
        try:
            return await self._get_prediction(
                model, prompt, include_repo_context=include_repo_context)
        finally:
            progress = getattr(self, "_chunk_progress", None)
            if progress is not None:
                await progress.record_settled()

    async def _get_prediction(self, model: str, patches_diff: str | None = None,
                              include_repo_context: bool = True) -> str:
        """
        Generate an AI prediction for the pull request review.

        Args:
            model: A string representing the AI model to be used for the prediction.
            patches_diff: The diff to review. Defaults to the whole prepared diff; the chunked
                flow passes one chunk per call.
            include_repo_context: When False, blank ``repo_context`` for this call only
                (chunked reviews send it on the first chunk, not every chunk).

        Returns:
            A string representing the AI prediction for the pull request review.
        """
        variables = copy.deepcopy(self.vars)
        if not include_repo_context:
            variables["repo_context"] = ""
        patches_diff = self.patches_diff if patches_diff is None else patches_diff
        budget = self._review_attempt_budget(model)
        fitted = None
        for _ in range(len(_RK_SHED_ORDER) + 1):
            fitted = budget.fit_prompt_variable(
                variables,
                "diff",
                patches_diff,
                ai_handler=self.ai_handler,
                default_output_tokens=OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD,
                preserve_minimum=True,
            )
            if fitted.optional_text == patches_diff:
                break
            shed = _shed_repo_context_section(variables.get("repo_context", "") or "")
            if not shed or shed == variables.get("repo_context"):
                break
            _pr().get_logger().info(
                f"Prompt over budget for {model}; shed a repo-context section and refit")
            variables = dict(variables)
            variables["repo_context"] = shed
        if fitted is None or fitted.optional_text != patches_diff:
            raise FallbackEligibleError(
                f"The complete packed review diff does not fit the token limit for {model}"
            )

        with stage_scope("review"):
            response, finish_reason = await self.ai_handler.chat_completion(
                model=model,
                temperature=_pr().get_settings().config.temperature,
                system=fitted.system_prompt,
                user=fitted.user_prompt,
            )

        return response

    async def _ensemble_predictions(self, model: str, passes: int) -> None:
        """Run the single-call review ``passes`` times over permuted diff orderings.

        Opt-in via ``SHINO_REVIEW_PASSES``: each pass reviews the same diff with
        ``## File:`` sections and ``@@`` hunks deterministically reordered
        (``chunk_context.permute_diff_order``), so ordering luck averages out.
        The per-pass reviews are merged with the same ``merge_review_chunks``
        used for chunked reviews, and the existing verifier + confidence gating
        in ``_prepare_pr_review`` still runs exactly once on the merged result.
        A failed pass is skipped; the ensemble fails only when every pass fails.
        """
        outputs, predictions, errors = [], [], []
        for index in range(passes):
            permuted_diff = permute_diff_order(self.patches_diff, index)
            try:
                prediction = await self._get_prediction(model, permuted_diff)
                data = self._load_valid_review_yaml(prediction)
            except Exception as error:  # noqa: BLE001 - one bad pass must not sink the ensemble
                errors.append(error)
                _pr().get_logger().warning(
                    f"Ensemble review pass {index + 1}/{passes} failed; continuing with the rest",
                    artifact={"error": error},
                )
                continue
            outputs.append(data)
            predictions.append(prediction)
        if not outputs:
            if errors:
                raise errors[0]
            raise FallbackEligibleError("Ensemble review produced no valid output")

        raw_vars = getattr(self, "_raw_prompt_vars", None) or getattr(self, "vars", None) or {}
        try:
            max_findings = int(_pr().get_settings().pr_reviewer.num_max_findings)
        except (TypeError, ValueError):
            max_findings = None
        self.prediction_data = merge_review_chunks(
            outputs, related_tickets=raw_vars.get("related_tickets"), max_findings=max_findings,
            # Ensemble passes review the same diff, so the same defect can come back
            # reworded; exact-identity dedup would publish it once per pass.
            fuzzy_key_issues=True)
        self.prediction = "\n\n".join(predictions)
        _pr().get_logger().info(
            f"Ensemble review merged {len(outputs)}/{passes} passes into one review",
            artifact={"failed_passes": passes - len(outputs)},
        )
