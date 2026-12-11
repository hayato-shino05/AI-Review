import asyncio
import traceback
from datetime import datetime
from functools import partial

from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler
from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
from pr_agent.algo.artifacts import get_artifact_context
from pr_agent.algo.comment_identity import (
    PRCodeSuggestionsHeader,
    PRCodeSuggestionsIdentity,
    add_comment_identity,
    format_pr_code_suggestions_header,
)
from pr_agent.algo.diff_redaction import redact_secrets
from pr_agent.algo.pr_processing import (
    OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
    add_ai_metadata_to_diff_files,
    retry_with_fallback_models,
)
from pr_agent.algo.prompt_fragments import render_diff_hunk_format
from pr_agent.algo.repo_context import build_repo_context
from pr_agent.algo.review_json_output import review_json_output_path, write_review_json_output
from pr_agent.algo.run_details import (
    get_run_details,
    init_run_details,
    record_command_failure,
)
from pr_agent.algo.run_output import push_outputs_async, show_relevant_configurations, show_run_details
from pr_agent.algo.skills_loader import get_skills_context
from pr_agent.algo.token_budget import AttemptTokenBudget
from pr_agent.algo.token_handler import TokenHandler
from pr_agent.algo.utils import ModelType, load_yaml
from pr_agent.config_loader import get_settings
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.git_providers.git_provider import (
    IncompleteProviderPullRequestFilesError,
    IncrementalPR,
    get_main_pr_language,
)
from pr_agent.log import get_logger
from pr_agent.servers.help import HelpMessage
from pr_agent.tools.progress_comment import build_progress_comment
from pr_agent.tools.suggestions.chunking import ChunkingMixin
from pr_agent.tools.suggestions.publishing import (
    PublishingMixin,
    _edit_comment_safely,
    _supports_code_suggestion_state,
    _supports_persistent_progress_comment,
)
from pr_agent.tools.suggestions.rendering import (
    RenderingMixin,
    _markdown_code_span,
    render_suggestions_markdown,
)
from pr_agent.tools.suggestions.thresholds import (  # noqa: F401  (re-exported API; canonical state lives in thresholds)
    _REFLECTION_FAILURE_SCORE_WHY,
    _as_threshold,
    _deprecated_spellings_warned,
    apply_reflection_failure_score,
    filter_suggestions_by_score_threshold,
    get_committable_code_suggestions,
    get_dual_publishing_score_threshold,
    get_reflection_failure_score,
    get_suggestions_score_threshold,
)
from pr_agent.tools.suggestions.validation import ValidationMixin


class PRCodeSuggestions(RenderingMixin, ValidationMixin, PublishingMixin, ChunkingMixin):
    def __init__(self, pr_url: str, cli_mode=False, args: list = None,
                 ai_handler: partial[BaseAiHandler,] = LiteLLMAIHandler):

        self.git_provider = get_git_provider_with_context(pr_url)
        self.pr_url = pr_url  # set early so the no-op log line in `run()` can reference it
        self.args = args
        self.incremental = self._parse_incremental(args)
        self._incremental_empty_scope = False
        # When invoked as `/improve -i`, narrow `git_provider.get_diff_files()` to the files
        # changed since the previous suggestions pass. Falls back to full when the provider
        # doesn't support incremental scope or no prior suggestion comment exists.
        self._setup_incremental_scope()
        # If incremental is active but the scope came back empty (no files changed since the
        # previous suggestions pass), short-circuit init now. `run()` checks the same flag and
        # exits without touching the model. This avoids a wasted full MR-diff retrieval via
        # `get_files()` — when `unreviewed_files_map` is `{}` it's falsy and `get_files()` falls
        # back to the full MR file list, which is pure waste on the "nothing new" path.
        if (self.incremental.is_incremental
                and hasattr(self.git_provider, "unreviewed_files_map")
                and not self.git_provider.unreviewed_files_map):
            self._incremental_empty_scope = True
            return
        self.main_language = get_main_pr_language(
            self.git_provider.get_languages(), self.git_provider.get_files()
        )

        raw_num_code_suggestions = get_settings().pr_code_suggestions.num_code_suggestions_per_chunk
        try:
            num_code_suggestions = int(raw_num_code_suggestions)
        except (TypeError, ValueError):
            num_code_suggestions = 3
            get_logger().warning(
                f"num_code_suggestions_per_chunk is not a number ({raw_num_code_suggestions!r}), "
                f"using {num_code_suggestions}")

        self.ai_handler = ai_handler()
        self.ai_handler.main_pr_language = self.main_language
        self.patches_diff = None
        self.prediction = None
        self.cli_mode = cli_mode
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
            "title": redact_secrets(self.git_provider.pr.title),
            "branch": self.git_provider.get_pr_branch(),
            "description": redact_secrets(self.pr_description),
            "language": self.main_language,
            "diff": "",  # empty diff for initial calculation
            "diff_no_line_numbers": "",  # empty diff for initial calculation
            "num_code_suggestions": num_code_suggestions,
            "extra_instructions": get_settings().pr_code_suggestions.extra_instructions,
            "artifact_context": get_artifact_context("pr_code_suggestions"),
            "skills_context": get_skills_context(),
            "repo_context": build_repo_context(self.git_provider),
            "suggestion_discussion_context": self._load_suggestion_discussion_context(),
            "commit_messages_str": redact_secrets(self.git_provider.get_commit_messages()),
            "relevant_best_practices": "",
            "is_ai_metadata": is_ai_metadata,
            "diff_hunk_format": render_diff_hunk_format(
                include_line_numbers=False,
                include_ai_metadata=is_ai_metadata,
            ),
            "focus_only_on_problems": get_settings().get("pr_code_suggestions.focus_only_on_problems", False),
            "date": datetime.now().strftime('%Y-%m-%d'),
            'duplicate_prompt_examples': get_settings().config.get('duplicate_prompt_examples', False),
        }

        if get_settings().pr_code_suggestions.get("decouple_hunks", True):
            self.pr_code_suggestions_prompt_system = get_settings().pr_code_suggestions_prompt.system
            self.pr_code_suggestions_prompt_user = get_settings().pr_code_suggestions_prompt.user
        else:
            self.pr_code_suggestions_prompt_system = get_settings().pr_code_suggestions_prompt_not_decoupled.system
            self.pr_code_suggestions_prompt_user = get_settings().pr_code_suggestions_prompt_not_decoupled.user

        self.token_handler = TokenHandler(self.git_provider.pr,
                                          self.vars,
                                          self.pr_code_suggestions_prompt_system,
                                          self.pr_code_suggestions_prompt_user)

        self.progress = build_progress_comment()
        self.progress_response = None
        # The body actually published above; chunk progress is appended to it in place.
        self._progress_base_body = None
        self._chunk_progress = None

    def _load_suggestion_discussion_context(self) -> str:
        if not _supports_code_suggestion_state(self.git_provider):
            return ""
        try:
            # Thread discussion bodies are user-controlled; redact secrets
            # before they are bound into the model prompt.
            return redact_secrets(self.git_provider.get_code_suggestion_thread_context())
        except Exception as e:
            get_logger().warning(f"Failed to load prior code suggestion discussions: {e}")
            return ""

    @staticmethod
    def _parse_incremental(args):
        """Parse the `-i` flag for `/improve` exactly like `PRReviewer.parse_incremental`."""
        is_incremental = bool(args and len(args) >= 1 and args[0] == "-i")
        return IncrementalPR(is_incremental)

    def _setup_incremental_scope(self):
        """Configure the provider's suggestions-scoped incremental state for `/improve -i`.

        Falls back to a full run (incremental disabled) when the provider doesn't
        support kind-scoped incremental anchoring.
        """
        if not self.incremental.is_incremental:
            return
        if self.git_provider.supports_incremental_kind("suggestions"):
            self.git_provider.get_incremental_commits(self.incremental, kind="suggestions")
        else:
            get_logger().info(
                "Provider does not support incremental suggestions scope; "
                "running /improve on the full diff"
            )
            self.incremental = IncrementalPR(False)

    async def run(self):
        init_run_details()
        self._output_published = False
        self._progress_base_body = None
        self._chunk_progress = None
        try:
            if _supports_code_suggestion_state(self.git_provider):
                try:
                    fixed = self.git_provider.reconcile_code_suggestion_threads()
                    if fixed:
                        get_logger().info(f"Marked {fixed} applied code suggestion(s) as fixed")
                        if hasattr(self, "vars"):
                            self.vars["suggestion_discussion_context"] = self._load_suggestion_discussion_context()
                except Exception as e:
                    get_logger().warning(f"Failed to reconcile code suggestion threads: {e}")

            if getattr(self, "_incremental_empty_scope", False):
                # Set by `__init__` when incremental anchored cleanly but no files changed
                # since the previous suggestions pass. Skip silently — re-running on the
                # full MR diff here would just re-post the same inline suggestions.
                get_logger().info(
                    f"Incremental /improve for {self.pr_url}: no files changed since the previous "
                    f"suggestions pass; skipping"
                )
                return None

            if not self.git_provider.get_files():
                get_logger().info(f"PR has no files: {self.pr_url}, skipping code suggestions")
                return None

            get_logger().info('Generating code suggestions for PR...')
            relevant_configs = {'pr_code_suggestions': dict(get_settings().pr_code_suggestions),
                                'config': dict(get_settings().config)}
            get_logger().debug("Relevant configs", artifacts=relevant_configs)

            # publish "Preparing suggestions..." comments
            if (get_settings().config.publish_output and get_settings().config.publish_output_progress and
                    not get_settings().config.get('is_auto_command', False)):
                if self.git_provider.is_supported("gfm_markdown"):
                    # The progress comment later becomes the final suggestions comment (edited in place),
                    # so it must already be a thread when threaded output is requested. Output-only
                    # providers (plain-diff) cannot edit or remove it afterwards, so for those the
                    # progress is a temporary placeholder that is never persisted.
                    self._progress_base_body = self.progress
                    if _supports_persistent_progress_comment(self.git_provider):
                        self.progress_response = self.git_provider.publish_comment(self.progress,
                                                                                   **self._improve_thread_kwargs())
                    else:
                        self.progress_response = self.git_provider.publish_comment(
                            self.progress, is_temporary=True, **self._improve_thread_kwargs())
                else:
                    self._progress_base_body = "Preparing suggestions..."
                    self.progress_response = self.git_provider.publish_comment(
                        self._progress_base_body, is_temporary=True)
            elif get_settings().config.publish_output_progress:
                # No comment was published (an automatic command publishes none); the base
                # body still anchors the reporter's dedup, so the check-run sink alone can serve.
                self._progress_base_body = "Preparing suggestions..."

            # # call the model to get the suggestions, and self-reflect on them
            # if not self.is_extended:
            #     data = await retry_with_fallback_models(self._prepare_prediction, model_type=ModelType.REGULAR)
            # else:
            data = await retry_with_fallback_models(self.prepare_prediction_main, model_type=ModelType.REGULAR,
                                                    git_provider=self.git_provider)
            if not data:
                data = {"code_suggestions": []}
            self.data = data

            # Handle the case where the PR has no suggestions
            if (data is None or 'code_suggestions' not in data or not data['code_suggestions']):
                await self.publish_no_suggestions()
                self._write_json_output({"code_suggestions": []})
                return

            # publish the suggestions
            if get_settings().config.publish_output:
                publish_summary = self._uses_summarized_output()
                if publish_summary:
                    # Drop suggestions that can't be anchored in the diff (unresolved
                    # sentinels, zero/negative or reversed line ranges, or positive
                    # ranges that fall outside the changed lines of the relevant file)
                    # before external output so every sink reports the same result.
                    data['code_suggestions'] = [
                        suggestion for suggestion in data['code_suggestions']
                        if self._is_suggestion_line_range_valid(suggestion)
                    ]
                    if not data['code_suggestions']:
                        await self.publish_no_suggestions()
                        self._write_json_output(data)
                        return

                # Emit to the optional external sinks before touching the provider, so a sink
                # still receives the suggestions if publishing them to the PR fails.
                markdown = render_suggestions_markdown(data) + self._get_suggestions_coverage_footer()
                await push_outputs_async("improve", payload=data, markdown=markdown)
                # If a temporary comment was published, remove it
                self.git_provider.remove_initial_comment()

                # Publish table summarized suggestions
                if publish_summary:
                    # generate summarized suggestions
                    pr_body = self.generate_summarized_suggestions(data)
                    pr_body += self._get_suggestions_coverage_footer()
                    get_logger().debug("PR output", artifact=pr_body)

                    # require self-review
                    if get_settings().pr_code_suggestions.demand_code_suggestions_self_review:
                        pr_body = await self.add_self_review_text(pr_body)

                    # add usage guide
                    if (get_settings().pr_code_suggestions.enable_chat_text and get_settings().config.is_auto_command
                            and self.git_provider.supports_pr_chat()):
                        pr_body += (
                            "\n\n>💡 Need additional feedback ? start a "
                            "[PR chat](https://chromewebstore.google.com/detail/ephlnjeghhogofkifjloamocljapahnl) \n\n"
                        )
                    if get_settings().pr_code_suggestions.enable_help_text:
                        pr_body += "<hr>\n\n<details> <summary><strong>💡 Tool usage guide:</strong></summary><hr> \n\n"
                        pr_body += HelpMessage.get_improve_usage_guide()
                        pr_body += "\n</details>\n"

                    # Output the relevant configurations if enabled
                    if get_settings().get('config', {}).get('output_relevant_configurations', False):
                        pr_body += show_relevant_configurations(relevant_section='pr_code_suggestions')

                    # Output the agent run details (model, tokens, time cost) if enabled
                    if get_settings().get('config', {}).get('output_run_details', False):
                        # This summary-comment branch already requires GFM support, so the argument is always True;
                        # keep the call shaped like the reviewer/describe paths for consistency.
                        pr_body += show_run_details(self.git_provider.is_supported("gfm_markdown"))

                    # publish the PR comment
                    if get_settings().pr_code_suggestions.persistent_comment: # true by default
                        published_comment = self.publish_persistent_comment_with_history(
                            self.git_provider,
                            pr_body,
                            initial_header=format_pr_code_suggestions_header(),
                            update_header=True,
                            name="suggestions",
                            final_update_message=False,
                            max_previous_comments=get_settings().pr_code_suggestions.max_history_len,
                            progress_response=self.progress_response,
                            identity_marker=PRCodeSuggestionsIdentity.SUMMARY.value,
                            legacy_initial_header=PRCodeSuggestionsHeader.SUMMARY.value,
                            as_thread=self.git_provider.should_publish_improve_as_thread(),
                        )
                        if published_comment is not None:
                            self.progress_response = None
                        self._output_published = True
                    else:
                        pr_body = add_comment_identity(
                            pr_body,
                            PRCodeSuggestionsIdentity.SUMMARY.value,
                            self.git_provider,
                        )
                        if self.progress_response:
                            if not _edit_comment_safely(self.git_provider, self.progress_response, pr_body):
                                self.git_provider.publish_comment(
                                    pr_body, **self._improve_thread_kwargs()
                                )
                                try:
                                    self.git_provider.remove_comment(self.progress_response)
                                except Exception as cleanup_error:
                                    get_logger().warning(
                                        f"Failed to remove the failed progress comment: {cleanup_error}"
                                    )
                            self.progress_response = None
                        else:
                            self.git_provider.publish_comment(pr_body, **self._improve_thread_kwargs())
                        self._output_published = True

                    # dual publishing mode
                    if get_dual_publishing_score_threshold() > 0:
                        await self.dual_publishing(data)
                else:
                    await self.push_inline_code_suggestions(data)
                    if self.progress_response:
                        self.git_provider.remove_comment(self.progress_response)
                self._write_json_output(data)
            else:
                get_logger().info('Code suggestions generated for PR, but not published since publish_output is False.')
                pr_body = self.generate_summarized_suggestions(data)
                pr_body += self._get_suggestions_coverage_footer()
                get_settings().data = {"artifact": pr_body}
                self._write_json_output(data)
                return
        except asyncio.CancelledError:
            if self.progress_response is not None:
                _edit_comment_safely(
                    self.git_provider,
                    self.progress_response,
                    "Code suggestions generation cancelled.",
                )
                try:
                    self.git_provider.remove_comment(self.progress_response)
                except Exception as cleanup_error:
                    get_logger().exception(
                        f"Failed to remove code suggestions progress comment after cancellation, "
                        f"error: {cleanup_error}"
                    )
            raise
        except Exception as e:
            get_logger().error(f"Failed to generate code suggestions for PR, error: {e}",
                               artifact={"traceback": traceback.format_exc()})
            if get_settings().config.publish_output:
                if self.progress_response:
                    try:
                        self.git_provider.remove_comment(self.progress_response)
                    except Exception as cleanup_error:
                        get_logger().exception(
                            "Failed to remove code suggestions progress comment after an error, "
                            f"error: {cleanup_error}"
                        )
                if (
                    not isinstance(e, IncompleteProviderPullRequestFilesError)
                    and not self._output_published
                ):
                    try:
                        if not self.progress_response:
                            self.git_provider.remove_initial_comment()
                        self.git_provider.publish_comment("Failed to generate code suggestions for PR")
                    except Exception as publish_error:
                        get_logger().exception(f"Failed to update persistent review, error: {publish_error}")
            # The status of the whole run must not read as success just because the error stopped here.
            record_command_failure()
            if (
                isinstance(e, IncompleteProviderPullRequestFilesError)
                or get_settings().config.get("propagate_tool_errors", False)
            ):
                raise

    async def add_self_review_text(self, pr_body):
        text = get_settings().pr_code_suggestions.code_suggestions_self_review_text
        pr_body += f"\n\n- [ ]  {text}"
        approve_pr_on_self_review = get_settings().pr_code_suggestions.approve_pr_on_self_review
        fold_suggestions_on_self_review = get_settings().pr_code_suggestions.fold_suggestions_on_self_review
        if approve_pr_on_self_review and not fold_suggestions_on_self_review:
            pr_body += ' <!-- approve pr self-review -->'
        elif fold_suggestions_on_self_review and not approve_pr_on_self_review:
            pr_body += ' <!-- fold suggestions self-review -->'
        else:
            pr_body += ' <!-- approve and fold suggestions self-review -->'
        return pr_body

    def _get_suggestions_coverage_footer(self, suggestions_present: bool = True) -> str:
        failed_chunk_count = getattr(self, "failed_chunk_count", 0)
        remaining_files = getattr(self, "remaining_files_list", [])
        partial_files = getattr(self, "partial_files_list", [])
        if ((not failed_chunk_count and not remaining_files and not partial_files) or
                not get_settings().pr_code_suggestions.get("enable_suggestions_coverage_footer", True)):
            return ""
        details = []
        if failed_chunk_count:
            total_chunk_count = getattr(self, "total_chunk_count", failed_chunk_count)
            coverage_detail = ("the suggestions above are based on the successful chunks only."
                               if suggestions_present else
                               "no suggestions were found in the successful chunks; "
                               "failed chunks could not be analyzed.")
            details.append(f"{failed_chunk_count} of {total_chunk_count} analysis chunks failed; {coverage_detail}")
        if remaining_files:
            displayed_files = remaining_files[:50]
            file_list = ", ".join(_markdown_code_span(name) for name in displayed_files)
            extra_count = len(remaining_files) - len(displayed_files)
            if extra_count:
                file_list += f", and {extra_count} more"
            details.append(f"{len(remaining_files)} file(s) were not analyzed because of the token budget or "
                           f"maximum chunk calls: {file_list}.")
        if partial_files:
            displayed_files = partial_files[:50]
            file_list = ", ".join(_markdown_code_span(name) for name in displayed_files)
            extra_count = len(partial_files) - len(displayed_files)
            if extra_count:
                file_list += f", and {extra_count} more"
            details.append(f"Partial input coverage: {len(partial_files)} file(s) had patches clipped before "
                           f"analysis to fit the token budget: {file_list}.")
        return "\n\n⚠️ **Suggestion coverage:** " + " ".join(details)

    @staticmethod
    def _write_json_output(data: dict) -> None:
        """Write the suggestions and the run's token usage to the CLI's --json-output path, if one was given."""
        if not review_json_output_path.get():
            return
        details = get_run_details()
        usage = {}
        if details is not None and details.has_token_usage:
            usage = {
                "prompt_tokens": details.prompt_tokens,
                "completion_tokens": details.completion_tokens,
                "total_tokens": details.total_tokens,
            }
        write_review_json_output({"code_suggestions": list(data.get("code_suggestions") or []), "usage": usage})

    async def publish_no_suggestions(self):
        coverage_footer = self._get_suggestions_coverage_footer(suggestions_present=False)
        no_suggestions_message = ("No code suggestions found in the successfully analyzed chunks."
                                  if coverage_footer else "No code suggestions found for the PR.")
        pr_body = f"{format_pr_code_suggestions_header()}\n\n{no_suggestions_message}{coverage_footer}"
        if get_settings().config.publish_output:
            markdown = f"## PR Code Suggestions\n\n{no_suggestions_message}{coverage_footer}"
            await push_outputs_async("improve", payload=getattr(self, "data", None) or {"code_suggestions": []},
                                     markdown=markdown)
        if (get_settings().config.publish_output and
                get_settings().pr_code_suggestions.get('publish_output_no_suggestions', True)):
            get_logger().warning("No code suggestions found for the PR.")
            if self.git_provider.supports_code_suggestions_artifact() is True:
                self.git_provider.publish_code_suggestions_artifact(
                    [], artifact_footer=coverage_footer, no_suggestions_message=no_suggestions_message)
                return
            pr_body = add_comment_identity(
                pr_body,
                PRCodeSuggestionsIdentity.NO_SUGGESTIONS.value,
                self.git_provider,
            )
            # Output the agent run details (model, tokens, time cost) if enabled, so the
            # "no suggestions" result still shows which model produced it.
            if get_settings().get('config', {}).get('output_run_details', False):
                pr_body += show_run_details(self.git_provider.is_supported("gfm_markdown"))
            get_logger().debug("PR output", artifact=pr_body)
            if self.progress_response:
                progress_response = self.progress_response
                if _edit_comment_safely(self.git_provider, progress_response, pr_body):
                    if self._improve_thread_kwargs():
                        # A mere status message isn't actionable; resolve the thread instead of
                        # leaving it open for the user to close manually.
                        self.git_provider.resolve_comment_thread(progress_response.id)
                else:
                    try:
                        comment = self.git_provider.publish_comment(
                            pr_body, **self._improve_thread_kwargs()
                        )
                        if comment and self._improve_thread_kwargs():
                            self.git_provider.resolve_comment_thread(comment.id)
                    finally:
                        try:
                            self.git_provider.remove_comment(progress_response)
                        except Exception as cleanup_error:
                            get_logger().warning(
                                f"Failed to remove the failed progress comment: {cleanup_error}"
                            )
                        self.progress_response = None
            else:
                comment = self.git_provider.publish_comment(pr_body, **self._improve_thread_kwargs())
                if comment and self._improve_thread_kwargs():
                    self.git_provider.resolve_comment_thread(comment.id)
        else:
            get_settings().data = {"artifact": pr_body if coverage_footer else ""}
            if self.progress_response:
                self.git_provider.remove_comment(self.progress_response)

    async def dual_publishing(self, data):
        data_above_threshold = {'code_suggestions': []}
        try:
            for suggestion in data['code_suggestions']:
                if int(suggestion.get('score', 0)) >= int(
                        get_settings().pr_code_suggestions.dual_publishing_score_threshold):
                    data_above_threshold["code_suggestions"].append(suggestion)
                    if suggestion.get("improved_code") and not data_above_threshold["code_suggestions"][-1][
                            "existing_code"]:
                        get_logger().info('Identical existing and improved code for dual publishing found')
                        data_above_threshold['code_suggestions'][-1]['existing_code'] = suggestion[
                            'improved_code']
            if data_above_threshold['code_suggestions']:
                get_logger().info(
                    f"Publishing {len(data_above_threshold['code_suggestions'])} suggestions in dual publishing mode")
                await self.push_inline_code_suggestions(data_above_threshold, include_coverage_footer=False)
        except Exception as e:
            get_logger().error(f"Failed to publish dual publishing suggestions, error: {e}")

    def _improve_thread_kwargs(self) -> dict:
        # Providers that support it (GitLab) can post the suggestions comment as a resolvable thread.
        return {"as_thread": True} if self.git_provider.should_publish_improve_as_thread() else {}

    def _prepare_pr_code_suggestions(self, predictions: str) -> dict:
        data = load_yaml(predictions.strip(),
                         keys_fix_yaml=["relevant_file", "suggestion_content", "existing_code", "improved_code"],
                         first_key="code_suggestions", last_key="label")
        if isinstance(data, list):
            data = {'code_suggestions': data}
        if not isinstance(data, dict) or not isinstance(data.get("code_suggestions"), list):
            get_logger().error("Failed to parse code suggestions from the AI prediction",
                               artifact={"predictions": predictions})
            self.parse_failure_count = getattr(self, "parse_failure_count", 0) + 1
            return {"code_suggestions": []}

        # remove or edit invalid suggestions
        suggestion_list = []
        accepted_suggestion_keys = []
        for i, suggestion in enumerate(data['code_suggestions']):
            try:
                needed_keys = ['one_sentence_summary', 'label', 'relevant_file']
                is_valid_keys = True
                for key in needed_keys:
                    if key not in suggestion:
                        is_valid_keys = False
                        get_logger().debug(
                            f"Skipping suggestion {i + 1}, because it does not contain '{key}':\n'{suggestion}")
                        break
                if not is_valid_keys:
                    continue

                if get_settings().get("pr_code_suggestions.focus_only_on_problems", False):
                    CRITICAL_LABEL = 'critical'
                    # We want the published labels to be less declarative
                    if CRITICAL_LABEL in suggestion['label'].lower():
                        suggestion['label'] = 'possible issue'

                file_key = self._suggestion_file_key(suggestion)
                summary = suggestion['one_sentence_summary']
                if any(
                    (seen_summary is summary or seen_summary == summary)
                    and (seen_file == file_key or not seen_file or not file_key)
                    for seen_file, seen_summary in accepted_suggestion_keys
                ):
                    get_logger().debug(f"Skipping suggestion {i + 1}, because it is a duplicate: {suggestion}")
                    continue

                if 'const' in suggestion['suggestion_content'] and 'instead' in suggestion[
                    'suggestion_content'] and 'let' in suggestion['suggestion_content']:
                    get_logger().debug(
                        f"Skipping suggestion {i + 1}, because it uses 'const instead let': {suggestion}")
                    continue

                if ('existing_code' in suggestion) and ('improved_code' in suggestion):
                    suggestion = self._truncate_if_needed(suggestion)
                    accepted_suggestion_keys.append(
                        (self._suggestion_file_key(suggestion), suggestion['one_sentence_summary'])
                    )
                    suggestion_list.append(suggestion)
                else:
                    get_logger().info(
                        f"Skipping suggestion {i + 1}, because it does not contain "
                        f"'existing_code' or 'improved_code': {suggestion}"
                    )
            except Exception as e:
                get_logger().error(f"Error processing suggestion {i + 1}: {suggestion}, error: {e}")
        data['code_suggestions'] = suggestion_list

        return data

    @staticmethod
    def _suggestion_file_key(suggestion: dict) -> str:
        relevant_file = suggestion.get("relevant_file", "") if isinstance(suggestion, dict) else ""
        return relevant_file.strip() if isinstance(relevant_file, str) else ""

    @staticmethod
    def _suggestion_score(suggestion: dict) -> int:
        try:
            return int(suggestion.get("score", 0))
        except (AttributeError, TypeError, ValueError):
            return 0

    def _uses_summarized_output(self) -> bool:
        return not get_settings().config.publish_output or (
            not get_committable_code_suggestions()
            and self.git_provider.is_supported("gfm_markdown")
        )

    def _limit_suggestions_per_file(self, suggestions: list[dict]) -> list[dict]:
        raw_limit = get_settings().get("pr_code_suggestions.max_suggestions_per_file", 0)
        try:
            max_suggestions_per_file = int(raw_limit)
        except (TypeError, ValueError):
            get_logger().warning(
                f"max_suggestions_per_file is not a number ({raw_limit!r}); disabling the per-file cap")
            return suggestions

        if max_suggestions_per_file <= 0 or not suggestions:
            return suggestions

        original_count = len(suggestions)
        if self._uses_summarized_output():
            suggestions = [s for s in suggestions if self._is_suggestion_line_range_valid(s)]

        indexed_suggestions = list(enumerate(suggestions))
        ranked_suggestions = sorted(
            indexed_suggestions,
            key=lambda item: (-self._suggestion_score(item[1]), item[0]),
        )
        kept_indices = set()
        suggestions_per_file = {}
        for index, suggestion in ranked_suggestions:
            file_key = self._suggestion_file_key(suggestion)
            if not file_key:
                kept_indices.add(index)
                continue
            if suggestions_per_file.get(file_key, 0) >= max_suggestions_per_file:
                continue
            suggestions_per_file[file_key] = suggestions_per_file.get(file_key, 0) + 1
            kept_indices.add(index)

        limited_suggestions = [
            suggestion for index, suggestion in indexed_suggestions if index in kept_indices
        ]
        dropped_count = original_count - len(limited_suggestions)
        if dropped_count:
            get_logger().info(
                f"Limited PR code suggestions to {max_suggestions_per_file} per file; "
                f"removed {dropped_count} ineligible or lower-scored suggestion(s)")
        return limited_suggestions

    async def self_reflect_on_suggestions(self,
                                          suggestion_list: list,
                                          patches_diff: str,
                                          model: str,
                                          prev_suggestions_str: str = "",
                                          dedicated_prompt: str = "") -> str:
        if not suggestion_list:
            return ""

        try:
            suggestion_str = ""
            for i, suggestion in enumerate(suggestion_list):
                suggestion_str += f"suggestion {i + 1}: " + str(suggestion) + '\n\n'

            is_ai_metadata = get_settings().get("config.enable_ai_metadata", False)
            variables = {'suggestion_list': suggestion_list,
                         'suggestion_str': suggestion_str,
                         "diff": patches_diff,
                         'num_code_suggestions': len(suggestion_list),
                         'prev_suggestions_str': prev_suggestions_str,
                         'extra_instructions': getattr(self, 'vars', {}).get('extra_instructions') or '',
                         'artifact_context': (getattr(self, 'vars', {}) or {}).get('artifact_context') or None,
                         "is_ai_metadata": is_ai_metadata,
                         "diff_hunk_format": render_diff_hunk_format(
                             include_line_numbers=True,
                             include_ai_metadata=is_ai_metadata,
                         ),
                         'duplicate_prompt_examples': get_settings().config.get('duplicate_prompt_examples', False)}
            if dedicated_prompt:
                system_template = get_settings().get(dedicated_prompt).system
                user_template = get_settings().get(dedicated_prompt).user
            else:
                system_template = get_settings().pr_code_suggestions_reflect_prompt.system
                user_template = get_settings().pr_code_suggestions_reflect_prompt.user

            raw_diff = variables["diff"]
            variables["diff"] = ""
            output_token_reserve = getattr(self.ai_handler, "get_output_token_reserve", None)
            git_provider = getattr(self, "git_provider", None)
            budget = AttemptTokenBudget.for_prompt_attempt(
                model,
                getattr(git_provider, "pr", None),
                variables,
                system_template,
                user_template,
                ai_handler=self.ai_handler,
                output_token_reserve=output_token_reserve,
            )
            fitted = budget.fit_prompt_variable(
                variables,
                "diff",
                raw_diff,
                ai_handler=self.ai_handler,
                default_output_tokens=OUTPUT_BUFFER_TOKENS_SOFT_THRESHOLD,
                keep="prefix",
            )
            if fitted.optional_text != raw_diff:
                raise ValueError(
                    f"The complete reflection diff does not fit the token limit for {model}"
                )
            system_prompt_reflect = fitted.system_prompt
            user_prompt_reflect = fitted.user_prompt

            with get_logger().contextualize(command="self_reflect_on_suggestions"):
                response_reflect, finish_reason_reflect = await self.ai_handler.chat_completion(model=model,
                                                                                                system=system_prompt_reflect,
                                                                                                temperature=get_settings().config.temperature,
                                                                                                user=user_prompt_reflect)
        except Exception as e:
            get_logger().info(f"Could not reflect on suggestions, error: {e}")
            return ""
        return response_reflect


# Re-exports for callers of the former single-module layout
# (pr_reviewer.py imports _markdown_code_span; pr_agent.py and
# github_action_runner.py import PRCodeSuggestions; the rest preserve the
# module's former public/private API surface).
from pr_agent.tools.suggestions.publishing import _edit_comment_safely as _edit_comment_safely_reexport  # noqa: F401,E501
