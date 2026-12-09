import copy
from functools import partial

from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler
from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
from pr_agent.algo.pr_processing import (
    OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD,
    FallbackEligibleError,
    get_pr_diff,
    retry_with_fallback_models,
)
from pr_agent.algo.run_details import init_run_details, record_command_failure
from pr_agent.algo.run_output import append_run_details
from pr_agent.algo.token_budget import AttemptTokenBudget
from pr_agent.algo.token_handler import TokenHandler
from pr_agent.config_loader import get_settings
from pr_agent.git_providers import get_git_provider
from pr_agent.git_providers.git_provider import IncompleteProviderPullRequestFilesError, get_main_pr_language
from pr_agent.log import get_logger
from pr_agent.tools.pr_questions import _sanitize_slash_commands

NO_TESTABLE_CHANGES = "NO_TESTABLE_CHANGES"


class PRGenerateTests:
    def __init__(self, pr_url: str, args: list = None,
                 ai_handler: partial[BaseAiHandler,] = LiteLLMAIHandler):
        """
        Initialize the PRGenerateTests object with the attributes needed to propose
        focused unit tests for the code changed in the PR.
        """
        self.git_provider = get_git_provider()(pr_url)
        self.pr_id = self.git_provider.get_pr_id()
        self.main_pr_language = get_main_pr_language(
            self.git_provider.get_languages(), self.git_provider.get_files()
        )

        self.ai_handler = ai_handler()
        self.ai_handler.main_pr_language = self.main_pr_language

        self.vars = {
            "title": self.git_provider.pr.title,
            "branch": self.git_provider.get_pr_branch(),
            "description": self.git_provider.get_pr_description(full=False),
            "language": self.main_pr_language,
            "diff": "",  # empty diff for initial calculation
            "num_tests_max": get_settings().pr_generate_tests.num_tests_max,
            "extra_instructions": get_settings().pr_generate_tests.extra_instructions,
            "commit_messages_str": self.git_provider.get_commit_messages(),
        }

        self.token_handler = TokenHandler(
            getattr(self.git_provider, "pr", None),
            self.vars,
            get_settings().pr_generate_tests_prompt.system,
            get_settings().pr_generate_tests_prompt.user,
        )

        self.patches_diff = None
        self.prediction = None

    async def run(self):
        """
        Generate unit-test suggestions for the PR's changed code and publish them as a comment.
        """
        init_run_details()
        progress_comment = None
        try:
            get_logger().info(f"Generating test suggestions {self.pr_id}")
            if get_settings().config.publish_output:
                progress_comment = self.git_provider.publish_comment(
                    "Preparing test suggestions...", is_temporary=True
                )

            await retry_with_fallback_models(self._prepare_prediction, git_provider=self.git_provider)

            if self.prediction is None:
                return None

            answer = self._prepare_answer()
            get_logger().debug("PR output", artifact=answer)

            if get_settings().config.publish_output:
                self.git_provider.publish_comment(append_run_details(answer, self.git_provider))
        except Exception as e:
            get_logger().error(f"Error generating test suggestions {self.pr_id}: {e}")
            record_command_failure()
            if (
                isinstance(e, IncompleteProviderPullRequestFilesError)
                or get_settings().config.get("propagate_tool_errors", False)
            ):
                raise
        finally:
            if progress_comment is not None:
                try:
                    self.git_provider.remove_initial_comment()
                except Exception as e:
                    get_logger().error(f"Failed to remove temporary test suggestions comment {self.pr_id}: {e}")

        return ""

    async def _prepare_prediction(self, model: str) -> None:
        self.prediction = None

        get_logger().info(f"Getting PR diff {self.pr_id}")
        variables = copy.deepcopy(self.vars)
        output_token_reserve = getattr(self.ai_handler, "get_output_token_reserve", None)
        budget = AttemptTokenBudget.for_prompt_attempt(
            model,
            getattr(self.git_provider, "pr", None),
            variables,
            get_settings().pr_generate_tests_prompt.system,
            get_settings().pr_generate_tests_prompt.user,
            ai_handler=self.ai_handler,
            output_token_reserve=output_token_reserve,
        )
        output = get_pr_diff(
            self.git_provider,
            budget.token_handler,
            model,
            return_remaining_files=True,
            output_token_reserve=output_token_reserve,
        )
        patches_diff, remaining_files_list = output if isinstance(output, tuple) else (output, [])
        if not patches_diff and not remaining_files_list:
            # Every changed file was filtered out (lockfile, asset, ignore rule), so there is
            # nothing to test. Skip the model chain instead of failing the command.
            get_logger().info(f"PR has no analyzable files: {self.pr_id}, skipping generate_tests")
            return
        if not patches_diff:
            raise FallbackEligibleError(f"No PR diff fits the /tests request for {model}")
        fitted = budget.fit_prompt_variable(
            variables,
            "diff",
            patches_diff,
            ai_handler=self.ai_handler,
            default_output_tokens=OUTPUT_BUFFER_TOKENS_HARD_THRESHOLD,
            preserve_minimum=True,
        )
        if fitted.optional_text != patches_diff:
            raise FallbackEligibleError(
                f"The complete packed test-suggestions diff does not fit the token limit for {model}"
            )
        variables["diff"] = fitted.optional_text
        self._attempt_system_prompt = fitted.system_prompt
        self._attempt_user_prompt = fitted.user_prompt
        get_logger().info(f"Getting AI prediction {self.pr_id}")
        self.prediction = await self._get_prediction(model)

    async def _get_prediction(self, model: str) -> str:
        response, finish_reason = await self.ai_handler.chat_completion(
            model=model,
            temperature=get_settings().config.temperature,
            system=self._attempt_system_prompt,
            user=self._attempt_user_prompt,
        )
        return response

    def _prepare_answer(self) -> str:
        prediction = (self.prediction or "").strip()
        if not prediction or prediction == NO_TESTABLE_CHANGES:
            return "**Unit Test Suggestions**\n\nNo focused unit tests to suggest for this PR's changes."
        answer = _sanitize_slash_commands(prediction)
        answer = self._cap_suggestions(answer)
        return f"**Unit Test Suggestions**\n\n{answer}\n"

    def _cap_suggestions(self, answer: str) -> str:
        """Keep at most ``num_tests_max`` suggestion sections.

        The prompt asks the model for one ``###`` section per suggestion; anything
        beyond the configured cap is dropped so a verbose reply cannot flood the PR.
        """
        try:
            max_tests = int(get_settings().pr_generate_tests.get("num_tests_max", 3))
        except (TypeError, ValueError):
            max_tests = 3
        if max_tests <= 0:
            return answer
        lines = answer.splitlines()
        heading_indexes = [i for i, line in enumerate(lines) if line.startswith("###")]
        if len(heading_indexes) <= max_tests:
            return answer
        return "\n".join(lines[: heading_indexes[max_tests]]).rstrip() + "\n"
