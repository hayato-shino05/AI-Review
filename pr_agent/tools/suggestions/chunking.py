import asyncio
import copy

from pr_agent.algo.git_patch_processing import decouple_and_convert_to_hunks_with_lines_numbers
from pr_agent.algo.pr_processing import (
    DELETED_FILES_,
    OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD,
    OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
    FallbackEligibleError,
    _append_metadata_section,
    _get_all_models,
    append_filtered_file_names,
    get_effective_fallback_chain,
    get_pr_diff,
    get_pr_multi_diffs,
)
from pr_agent.algo.run_details import record_model_used
from pr_agent.algo.token_budget import AttemptTokenBudget, FittedPrompt
from pr_agent.algo.utils import ModelType, get_model, load_yaml
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger
from pr_agent.tools.progress_comment import ChunkProgressReporter

from pr_agent.tools.suggestions.thresholds import (
    apply_reflection_failure_score,
    filter_suggestions_by_score_threshold,
    get_committable_code_suggestions,
    get_reflection_failure_score,
)


class ChunkingMixin:
    async def _prepare_prediction(self, model: str) -> dict:
        output_token_reserve = getattr(self.ai_handler, "get_output_token_reserve", None)
        attempt_variables = copy.deepcopy(self.vars)
        attempt_variables["diff"] = ""
        attempt_variables["diff_no_line_numbers"] = ""
        self._suggestion_attempt_budget = AttemptTokenBudget.for_prompt_attempt(
            model,
            getattr(self.git_provider, "pr", None),
            attempt_variables,
            self.pr_code_suggestions_prompt_system,
            self.pr_code_suggestions_prompt_user,
            ai_handler=self.ai_handler,
            output_token_reserve=output_token_reserve,
        )
        self._suggestion_attempt_budget.require_input_capacity(
            OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
            preserve_minimum=True,
        )
        self.patches_diff = get_pr_diff(self.git_provider,
                                        self._suggestion_attempt_budget.token_handler,
                                        model,
                                        add_line_numbers_to_hunks=True,
                                        disable_extra_lines=False,
                                        output_token_reserve=output_token_reserve)
        self.patches_diff_list = [self.patches_diff]
        self.patches_diff_no_line_number = self.remove_line_numbers([self.patches_diff])[0]

        if self.patches_diff:
            get_logger().debug("PR diff", artifact=self.patches_diff)
            self.prediction = await self._get_prediction(model, self.patches_diff, self.patches_diff_no_line_number)
        else:
            get_logger().warning("Empty PR diff")
            self.prediction = None

        data = self.prediction
        return data

    def _prepare_complete_suggestion_chunk(
        self, budget: AttemptTokenBudget, numbered: str, unnumbered: str
    ) -> FittedPrompt:
        """Check a full chunk once; a truncated diff must never be treated as complete."""
        variables = copy.deepcopy(self.vars)
        variables["diff"] = numbered
        variables["diff_no_line_numbers"] = unnumbered
        system_prompt, user_prompt = budget.render_prompt_templates(variables)
        prepared = budget.prepare_request(self.ai_handler, system_prompt, user_prompt)
        if prepared.input_tokens > budget.input_token_limit(
            OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True
        ):
            raise FallbackEligibleError(
                f"The complete suggestion chunk does not fit the token limit for {budget.model}"
            )
        return prepared

    async def _get_prediction(self, model: str, patches_diff: str, patches_diff_no_line_number: str) -> dict:
        budget = getattr(self, "_suggestion_attempt_budget", None)
        if budget is None or budget.model != model:
            attempt_variables = copy.deepcopy(self.vars)
            attempt_variables["diff"] = ""
            attempt_variables["diff_no_line_numbers"] = ""
            budget = AttemptTokenBudget.for_prompt_attempt(
                model,
                getattr(self.git_provider, "pr", None),
                attempt_variables,
                self.pr_code_suggestions_prompt_system,
                self.pr_code_suggestions_prompt_user,
                ai_handler=self.ai_handler,
                output_token_reserve=getattr(self.ai_handler, "get_output_token_reserve", None),
            )
            self._suggestion_attempt_budget = budget

        fitted = self._prepare_complete_suggestion_chunk(
            budget, patches_diff, patches_diff_no_line_number
        )
        system_prompt, user_prompt = fitted.system_prompt, fitted.user_prompt
        response, finish_reason = await self.ai_handler.chat_completion(
            model=model, temperature=get_settings().config.temperature, system=system_prompt, user=user_prompt)
        if not get_settings().config.publish_output:
            get_settings().system_prompt = system_prompt
            get_settings().user_prompt = user_prompt

        # load suggestions from the AI response
        data = self._prepare_pr_code_suggestions(response)

        # self-reflect on suggestions (mandatory, since line numbers are generated now here)
        response_reflect = await self._self_reflect_with_fallback(data["code_suggestions"], patches_diff, model)
        if response_reflect:
            await self.analyze_self_reflection_response(data, response_reflect)
        else:
            score_on_failure = get_reflection_failure_score()
            get_logger().warning(
                f"Could not self-reflect on suggestions; using score {score_on_failure}")
            apply_reflection_failure_score(data["code_suggestions"])

        return data

    async def _self_reflect_with_fallback(self, suggestion_list: list, patches_diff: str, model: str) -> str:
        """Reflect over the reasoning models, returning the first non-empty response.

        self_reflect_on_suggestions swallows its errors and returns "", so an empty response is
        treated as a failure. This walks the chain itself rather than nesting
        retry_with_fallback_models, which sets the global openai.deployment_id without restoring
        it - nested, that would leak the reflection's deployment into the rest of the run and race
        the other chunk calls, since parallel_calls is on by default.
        """
        if not suggestion_list:
            return ""

        models = _get_all_models(ModelType.REASONING)
        if get_model('model_reasoning') == get_settings().config.model:
            # No dedicated reasoning model, so this is the regular chain.
            if model in models:
                # The outer fallback loop has already burned everything before the model it settled on.
                models = models[models.index(model):]
            else:
                # A routed primary ([model_routing]) stood in for config.model, ahead of the same fallbacks.
                models = [model] + models[1:]
        if get_settings().get("openai.fallback_deployments", []):
            # Each model is pinned to its own deployment, and openai.deployment_id is global to a
            # run whose chunk calls are already in flight concurrently. Retrying another model here
            # would route it to the deployment this one is pinned to, so stop at the first.
            models = models[:1]

        for reflection_model in models:
            response = await self.self_reflect_on_suggestions(suggestion_list, patches_diff,
                                                              model=reflection_model)
            if response:
                return response
            get_logger().warning(f"Empty self-reflection response from {reflection_model}")
        return ""

    async def analyze_self_reflection_response(self, data, response_reflect):
        response_reflect_yaml = load_yaml(response_reflect)
        if not isinstance(response_reflect_yaml, dict):
            get_logger().warning(
                "Self-reflection feedback was not a mapping; applying the reflection-failure score"
            )
            apply_reflection_failure_score(data["code_suggestions"])
            return
        code_suggestions_feedback = response_reflect_yaml.get("code_suggestions", [])
        if not isinstance(code_suggestions_feedback, list):
            get_logger().warning(
                "Self-reflection feedback 'code_suggestions' was not a list; "
                "applying the reflection-failure score"
            )
            apply_reflection_failure_score(data["code_suggestions"])
            return
        if code_suggestions_feedback and len(code_suggestions_feedback) == len(data["code_suggestions"]):
            for i, suggestion in enumerate(data["code_suggestions"]):
                try:
                    suggestion["score"] = code_suggestions_feedback[i]["suggestion_score"]
                    suggestion["score_why"] = code_suggestions_feedback[i]["why"]

                    if 'relevant_lines_start' not in suggestion:
                        relevant_lines_start = code_suggestions_feedback[i].get('relevant_lines_start', -1)
                        relevant_lines_end = code_suggestions_feedback[i].get('relevant_lines_end', -1)
                        suggestion['relevant_lines_start'] = relevant_lines_start
                        suggestion['relevant_lines_end'] = relevant_lines_end
                        if relevant_lines_start < 0 or relevant_lines_end < 0:
                            suggestion["score"] = 0

                    try:
                        if get_settings().config.publish_output:
                            if not suggestion["score"]:
                                score = -1
                            else:
                                score = int(suggestion["score"])
                            label = suggestion["label"].lower().strip()
                            label = label.replace('<br>', ' ')
                            suggestion_statistics_dict = {'score': score,
                                                          'label': label}
                            get_logger().info("PR-Agent suggestions statistics",
                                              statistics=suggestion_statistics_dict, analytics=True)
                    except Exception as e:
                        get_logger().error(f"Failed to log suggestion statistics, error: {e}")
                        pass

                except Exception:
                    get_logger().error(f"Error processing suggestion score {i}",
                                       artifact={"suggestion": suggestion,
                                                 "code_suggestions_feedback": code_suggestions_feedback[i]})
                    apply_reflection_failure_score([suggestion])

                suggestion = self.validate_one_liner_suggestion_not_repeating_code(suggestion)

                # if the before and after code is the same, clear one of them
                try:
                    if suggestion['existing_code'] == suggestion['improved_code']:
                        get_logger().debug(
                            f"edited improved suggestion {i + 1}, because equal to existing code: "
                            f"{suggestion['existing_code']}"
                        )
                        if get_committable_code_suggestions():
                            suggestion['improved_code'] = ""  # we need 'existing_code' to locate the code in the PR
                        else:
                            suggestion['existing_code'] = ""
                except Exception as e:
                    get_logger().error(f"Error processing suggestion {i + 1}, error: {e}")
        else:
            get_logger().warning(
                f"Self-reflection feedback covered {len(code_suggestions_feedback)} suggestion(s) instead of "
                f"{len(data['code_suggestions'])}; applying the reflection-failure score"
            )
            apply_reflection_failure_score(data["code_suggestions"])

    def remove_line_numbers(self, patches_diff_list: list[str]) -> list[str]:
        # create a copy of the patches_diff_list, without line numbers for '__new hunk__' sections
        try:
            self.patches_diff_list_no_line_numbers = []
            for patches_diff in self.patches_diff_list:
                patches_diff_lines = patches_diff.splitlines()
                for i, line in enumerate(patches_diff_lines):
                    if line.strip():
                        if line.isnumeric():
                            patches_diff_lines[i] = ''
                        elif line[0].isdigit():
                            # find the first letter in the line that starts with a valid letter
                            for j, char in enumerate(line):
                                if not char.isdigit():
                                    patches_diff_lines[i] = line[j + 1:]
                                    break
                self.patches_diff_list_no_line_numbers.append('\n'.join(patches_diff_lines))
            return self.patches_diff_list_no_line_numbers
        except Exception as e:
            get_logger().error(f"Error removing line numbers from patches_diff_list, error: {e}")
            return patches_diff_list

    async def _predict_chunks(self, model: str, chunk_pairs: list) -> list:
        if get_settings().pr_code_suggestions.parallel_calls:
            results = await asyncio.gather(
                *[self._predict_chunk(model, numbered, unnumbered) for numbered, unnumbered in chunk_pairs],
                return_exceptions=True,
            )
        else:
            results = []
            for numbered, unnumbered in chunk_pairs:
                try:
                    results.append(await self._predict_chunk(model, numbered, unnumbered))
                except Exception as error:
                    results.append(error)
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, Exception):
                raise result
        return results

    async def _predict_chunk(self, model: str, numbered: str, unnumbered: str):
        """Suggest one chunk, then advance the in-place progress comment it was published under."""
        try:
            return await self._get_prediction(model, numbered, unnumbered)
        finally:
            progress = getattr(self, "_chunk_progress", None)
            if progress is not None:
                await progress.record_settled()

    def _chunk_progress_reporter(self, total: int) -> ChunkProgressReporter | None:
        """Report chunk progress by appending a line to the published progress comment in place.

        A chunked run makes several model calls that can take minutes, so the placeholder stays
        current. Returns None when no editable progress comment was published, or when the diff
        yielded a single chunk, which has no progress worth an extra provider write. Both leave
        the run with today's frozen placeholder.
        """
        base_body = getattr(self, "_progress_base_body", None)
        if not base_body or total < 2:
            return None
        return ChunkProgressReporter.create(
            self.git_provider,
            self.progress_response,
            base_body,
            total=total,
            body_builder=lambda line: f"{base_body}\n\n{line}",
            label="code suggestions",
        )

    def _recovery_chain(self, model: str, settings) -> tuple | None:
        """Return the invocation-local fallback chain and current position after routing.

        The outer retry_with_fallback_models wrapper replaces the configured primary
        pair with the routed one and records it as primary, so recovery must reproduce
        that substitution; otherwise a routed run would search the configured chain
        for a pair that is not there. Returns None when the caller's pair cannot be
        found uniquely or a later pair repeats, in which case recovery gives up rather
        than guess the position or retry an identical fallback.
        """
        effective_chain = get_effective_fallback_chain()
        if effective_chain is None:
            get_logger().warning("Skipping chunk recovery: no active fallback invocation chain")
            return None
        original_deployment = settings.get("openai.deployment_id", None)
        positions = [
            index for index, pair in enumerate(effective_chain)
            if pair == (model, original_deployment)
        ]
        if len(positions) != 1:
            get_logger().warning(
                "Skipping chunk recovery: current model/deployment is not unique in the fallback chain"
            )
            return None
        if len(set(effective_chain)) != len(effective_chain):
            get_logger().warning("Skipping chunk recovery: the fallback chain repeats a model/deployment pair")
            return None
        return effective_chain, positions[0] + 1

    async def _recover_failed_chunks(self, model: str, chunk_pairs: list, results: list) -> None:
        """Try remaining models for failed slots, without replacing successful predictions."""
        # An entirely failed batch still belongs to the existing outer fallback loop.
        if not any(isinstance(result, Exception) for result in results) or all(
            isinstance(result, Exception) for result in results
        ):
            return

        settings = get_settings()
        chain = self._recovery_chain(model, settings)
        if chain is None:
            return
        fallback_chain, start = chain
        original_deployment = settings.get("openai.deployment_id", None)
        try:
            for fallback_model, deployment in fallback_chain[start:]:
                pending = [index for index, result in enumerate(results) if isinstance(result, Exception)]
                if not pending:
                    break
                # Keep the original diff intact; truncation must not imply complete coverage.
                eligible = []
                recovered_any = False
                # Resolve token controls under the same deployment that the fallback request will use.
                settings.set("openai.deployment_id", deployment)
                try:
                    attempt_variables = copy.deepcopy(self.vars)
                    attempt_variables["diff"] = ""
                    attempt_variables["diff_no_line_numbers"] = ""
                    attempt_budget = AttemptTokenBudget.for_prompt_attempt(
                        fallback_model,
                        getattr(self.git_provider, "pr", None),
                        attempt_variables,
                        self.pr_code_suggestions_prompt_system,
                        self.pr_code_suggestions_prompt_user,
                        ai_handler=self.ai_handler,
                        output_token_reserve=getattr(
                            self.ai_handler,
                            "get_output_token_reserve",
                            None,
                        ),
                    )
                    for index in pending:
                        numbered, unnumbered = chunk_pairs[index]
                        try:
                            self._prepare_complete_suggestion_chunk(attempt_budget, numbered, unnumbered)
                        except ValueError:
                            get_logger().warning(
                                f"Skipping recovery of chunk {index + 1} with {fallback_model}: "
                                "the complete diff exceeds its token budget"
                            )
                            continue
                        eligible.append(index)
                except Exception as error:
                    get_logger().warning(f"Cannot prepare chunk recovery with {fallback_model}: {error}")
                    continue
                if not eligible:
                    continue
                # Each round is extra work on top of the batch already reported as done, and a
                # chunk dropped for token budget never settles, so only extend for the chunks
                # actually about to be retried.
                progress = getattr(self, "_chunk_progress", None)
                if progress is not None:
                    await progress.extend_total(len(eligible))
                # Sibling calls have finished before the deployment switch above.
                recovered = await self._predict_chunks(fallback_model, [chunk_pairs[index] for index in eligible])
                for index, result in zip(eligible, recovered, strict=True):
                    if isinstance(result, Exception):
                        get_logger().warning(
                            f"Failed to recover suggestion chunk {index + 1} with {fallback_model}",
                            artifact={"error": result},
                        )
                        continue
                    recovered_any = True
                    get_logger().info(f"Recovered suggestion chunk {index + 1} with {fallback_model}",
                                      artifact={"error": results[index]})
                    results[index] = result
                if recovered_any:
                    # run_details' model line reports the outer primary unless a fallback
                    # ran, so mark this fallback usage stickily before it is overwritten.
                    record_model_used(fallback_model, is_fallback=True)
        finally:
            settings.set("openai.deployment_id", original_deployment)

    async def prepare_prediction_main(self, model: str) -> dict:
        self.failed_chunk_count = 0
        self.total_chunk_count = 0
        self.parse_failure_count = 0
        self.remaining_files_list = []
        self.partial_files_list = []
        # Each attempt owns a fresh reporter, so restore the placeholder before the next model
        # prepares its chunks; otherwise the previous attempt's "N of N" line stays on screen
        # until the new one settles its first chunk and rewinds it to 1.
        previous_progress = getattr(self, "_chunk_progress", None)
        self._chunk_progress = None
        if previous_progress is not None:
            await previous_progress.reset_to_base()
        output_token_reserve = getattr(self.ai_handler, "get_output_token_reserve", None)
        attempt_variables = copy.deepcopy(self.vars)
        attempt_variables["diff"] = ""
        attempt_variables["diff_no_line_numbers"] = ""
        self._suggestion_attempt_budget = AttemptTokenBudget.for_prompt_attempt(
            model,
            getattr(self.git_provider, "pr", None),
            attempt_variables,
            self.pr_code_suggestions_prompt_system,
            self.pr_code_suggestions_prompt_user,
            ai_handler=self.ai_handler,
            output_token_reserve=output_token_reserve,
        )
        self._suggestion_attempt_budget.require_input_capacity(
            OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
            preserve_minimum=True,
        )
        attempt_token_handler = self._suggestion_attempt_budget.token_handler
        # get PR diff
        deleted_files = []
        if get_settings().pr_code_suggestions.decouple_hunks:
            packed_diffs = get_pr_multi_diffs(
                self.git_provider, attempt_token_handler, model,
                max_calls=get_settings().pr_code_suggestions.max_number_of_calls,
                add_line_numbers=True, return_coverage=True,
                output_token_reserve=output_token_reserve,
                include_filtered_file_names=False, deleted_files=deleted_files)  # decouple hunk with line numbers
            self.patches_diff_list = packed_diffs.chunks
            self.patches_diff_list_no_line_numbers = self.remove_line_numbers(self.patches_diff_list)  # decouple hunk

        else:
            # non-decoupled hunks
            packed_diffs = get_pr_multi_diffs(
                self.git_provider, attempt_token_handler, model,
                max_calls=get_settings().pr_code_suggestions.max_number_of_calls,
                add_line_numbers=False, return_coverage=True,
                output_token_reserve=output_token_reserve,
                include_filtered_file_names=False, deleted_files=deleted_files)
            self.patches_diff_list_no_line_numbers = packed_diffs.chunks
            self.patches_diff_list = await self.convert_to_decoupled_with_line_numbers(
                self.patches_diff_list_no_line_numbers,
                model,
                attempt_budget=self._suggestion_attempt_budget,
            )
            if not self.patches_diff_list:
                # fallback to decoupled hunks
                deleted_files.clear()
                packed_diffs = get_pr_multi_diffs(
                    self.git_provider, attempt_token_handler, model,
                    max_calls=get_settings().pr_code_suggestions.max_number_of_calls,
                    add_line_numbers=True, return_coverage=True,
                    output_token_reserve=output_token_reserve,
                    include_filtered_file_names=False, deleted_files=deleted_files)  # decouple hunk with line numbers
                self.patches_diff_list = packed_diffs.chunks
                self.patches_diff_list_no_line_numbers = self.remove_line_numbers(self.patches_diff_list)

        self.remaining_files_list = packed_diffs.remaining_files_list
        self.partial_files_list = packed_diffs.partial_files_list

        filtered_files = getattr(self.git_provider, "get_filtered_diff_file_names", lambda: [])()
        if self.patches_diff_list and isinstance(filtered_files, (list, tuple)) and filtered_files:
            max_tokens = attempt_token_handler.prompt_tokens + self._suggestion_attempt_budget.available_tokens(
                OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True, clamp=False,
            )
            self.patches_diff_list = [
                append_filtered_file_names(chunk, self.git_provider, attempt_token_handler, max_tokens)
                for chunk in self.patches_diff_list
            ]
            self.patches_diff_list_no_line_numbers = [
                append_filtered_file_names(chunk, self.git_provider, attempt_token_handler, max_tokens)
                for chunk in self.patches_diff_list_no_line_numbers
            ]
        if self.patches_diff_list and deleted_files:
            max_tokens = attempt_token_handler.prompt_tokens + self._suggestion_attempt_budget.available_tokens(
                OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD, preserve_minimum=True, clamp=False,
            )
            section = DELETED_FILES_ + "\n" + "\n".join(deleted_files)
            for diffs in (self.patches_diff_list, self.patches_diff_list_no_line_numbers):
                diffs[0] = _append_metadata_section(
                    diffs[0], attempt_token_handler.prompt_tokens + attempt_token_handler.count_tokens(diffs[0]),
                    section, max_tokens, attempt_token_handler, whole_lines=True)[0]
        elif not self.patches_diff_list and not self.remaining_files_list and not self.partial_files_list:
            return {"code_suggestions": []}

        if self.patches_diff_list:
            get_logger().info(f"Number of PR chunk calls: {len(self.patches_diff_list)}")
            get_logger().debug("PR diff:", artifact=self.patches_diff_list)

            prediction_list = []
            chunk_errors = []
            chunk_pairs = list(
                zip(self.patches_diff_list, self.patches_diff_list_no_line_numbers, strict=True))
            self.total_chunk_count = len(chunk_pairs)
            self._chunk_progress = self._chunk_progress_reporter(self.total_chunk_count)

            prediction_results = await self._predict_chunks(model, chunk_pairs)
            await self._recover_failed_chunks(model, chunk_pairs, prediction_results)
            for chunk_index, prediction in enumerate(prediction_results):
                if isinstance(prediction, Exception):
                    chunk_errors.append(prediction)
                    get_logger().warning(
                        f"Failed to generate code suggestions for chunk {chunk_index + 1}; retaining successful chunks",
                        artifact={"error": prediction},
                    )
                else:
                    prediction_list.append(prediction)

            self.failed_chunk_count = len(chunk_errors) + self.parse_failure_count
            if self._chunk_progress is not None:
                await self._chunk_progress.set_failed(self.failed_chunk_count)
            if chunk_errors and not prediction_list:
                raise chunk_errors[0]
            self.prediction_list = prediction_list

            data = {"code_suggestions": []}
            for j, predictions in enumerate(prediction_list):  # each call adds an element to the list
                if "code_suggestions" in predictions:
                    data["code_suggestions"].extend(
                        filter_suggestions_by_score_threshold(predictions["code_suggestions"], j))
            data["code_suggestions"] = self._limit_suggestions_per_file(data["code_suggestions"])
            self.data = data
        else:
            get_logger().warning("Empty PR diff list")
            raise FallbackEligibleError(f"No PR diff fits the /improve request for {model}")
        return data

    async def convert_to_decoupled_with_line_numbers(
        self,
        patches_diff_list_no_line_numbers,
        model,
        *,
        attempt_budget: AttemptTokenBudget | None = None,
    ) -> list[str]:
        with get_logger().contextualize(sub_feature='convert_to_decoupled_with_line_numbers'):
            try:
                if attempt_budget is None:
                    attempt_budget = AttemptTokenBudget.for_attempt(
                        model,
                        self.token_handler,
                        output_token_reserve=getattr(
                            getattr(self, "ai_handler", None), "get_output_token_reserve", None
                        ),
                        ignore_max_model_tokens=True,
                    )
                max_input_tokens = attempt_budget.available_tokens(
                    2_000, preserve_minimum=True
                )
                patches_diff_list = []
                for patch_prompt in patches_diff_list_no_line_numbers:
                    file_prefix = "## File: "
                    patches = patch_prompt.strip("\r\n").split(f"\n{file_prefix}")
                    patches_new = copy.deepcopy(patches)
                    for i in range(len(patches_new)):
                        patch_body = patches_new[i].rstrip("\n")
                        if i == 0:
                            prefix = patch_body.split("\n@@")[0].strip()
                        else:
                            prefix = file_prefix + patch_body.split("\n@@")[0]
                            prefix = prefix.strip()
                        numbered_patch = decouple_and_convert_to_hunks_with_lines_numbers(
                            patch_body,
                            file=None,
                        ).strip("\r\n")
                        patches_new[i] = prefix + '\n\n' + numbered_patch
                        patches_new[i] = patches_new[i].strip("\r\n")
                    patch_final = "\n\n\n".join(patches_new)
                    token_count = attempt_budget.count_tokens(patch_final)
                    if token_count > max_input_tokens:
                        get_logger().warning(
                            f"Token count {token_count} exceeds the limit {max_input_tokens}. "
                            "Repacking numbered chunks to preserve matching generation and reflection inputs."
                        )
                        return []
                    patches_diff_list.append(patch_final)
                return patches_diff_list
            except Exception:
                get_logger().exception("Error converting to decoupled with line numbers",
                                       artifact={
                    'patches_diff_list_no_line_numbers': patches_diff_list_no_line_numbers
                })
                return []
