import asyncio
import copy
import json
import shlex
from functools import partial

import dynaconf
from opentelemetry.trace import StatusCode
from starlette_context import context, request_cycle_context

from pr_agent.agent.request_policy import RequestOutcome, enforce_request_policy
from pr_agent.algo.ai_handlers.base_ai_handler import BaseAiHandler
from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
from pr_agent.algo.cli_args import CliArgs
from pr_agent.algo.comment_identity import (
    add_comment_identity,
    comment_matches_identity,
)
from pr_agent.algo import review_run_store
from pr_agent.algo.run_details import command_failed, get_run_details, init_run_details
from pr_agent.algo.utils import _fix_key_value, update_settings_from_args
from pr_agent.config_loader import get_settings, global_settings
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.git_providers.git_provider import (
    IncompleteBitbucketPullRequestFilesError as _IncompleteBitbucketPullRequestFilesError,
)
from pr_agent.git_providers.git_provider import IncompleteProviderPullRequestFilesError
from pr_agent.git_providers.git_provider import IncompletePullRequestFilesError as _IncompletePullRequestFilesError
from pr_agent.git_providers.utils import apply_repo_settings
from pr_agent.log import get_logger
from pr_agent.telemetry.meter import get_ai_calls_counter, get_commands_counter, get_tokens_counter
from pr_agent.telemetry.shutdown import flush_telemetry
from pr_agent.telemetry.tracer import get_tracer
from pr_agent.tools.pr_add_docs import PRAddDocs
from pr_agent.tools.pr_code_suggestions import PRCodeSuggestions
from pr_agent.tools.pr_config import PRConfig
from pr_agent.tools.pr_description import PRDescription
from pr_agent.tools.pr_feedback import PRFeedback
from pr_agent.tools.pr_generate_labels import PRGenerateLabels
from pr_agent.tools.pr_generate_tests import PRGenerateTests
from pr_agent.tools.pr_help_message import PRHelpMessage
from pr_agent.tools.pr_line_questions import PR_LineQuestions
from pr_agent.tools.pr_questions import PRQuestions
from pr_agent.tools.pr_reviewer import PRReviewer, compute_outdated_rate
from pr_agent.tools.pr_similar_issue import PRSimilarIssue
from pr_agent.tools.pr_update_changelog import PRUpdateChangelog

# Keep the established import path available to integrations and tests while the
# shared handler works against the provider-neutral base exception.
IncompleteBitbucketPullRequestFilesError = _IncompleteBitbucketPullRequestFilesError
IncompletePullRequestFilesError = _IncompletePullRequestFilesError

command2class = {
    "auto_review": PRReviewer,
    "answer": PRReviewer,
    "review": PRReviewer,
    "review_pr": PRReviewer,
    "describe": PRDescription,
    "describe_pr": PRDescription,
    "improve": PRCodeSuggestions,
    "improve_code": PRCodeSuggestions,
    "ask": PRQuestions,
    "ask_question": PRQuestions,
    "ask_line": PR_LineQuestions,
    "update_changelog": PRUpdateChangelog,
    "config": PRConfig,
    "settings": PRConfig,
    "help": PRHelpMessage,
    "feedback": PRFeedback,
    "similar_issue": PRSimilarIssue,
    "add_docs": PRAddDocs,
    "generate_labels": PRGenerateLabels,
    "tests": PRGenerateTests,
    "test": PRGenerateTests,
    "unittest": PRGenerateTests,
    # SECURITY: "/help_docs" is temporarily disabled while the clone-target validation
    # fix is reviewed (see issue #2445). Re-enable by restoring `"help_docs": PRHelpDocs`
    # and its import once the hardening PR is merged.
}

commands = list(command2class.keys())

# Commands whose tools consume the extra_instructions injected by
# pr_agent.servers.review_upgrade.apply_review_upgrade.
_REVIEW_UPGRADE_ACTIONS = frozenset({
    "review", "review_pr", "auto_review", "answer",
    "describe", "describe_pr",
    "improve", "improve_code",
    "ask", "ask_question", "ask_line",
})

# The response-language directive is appended per command; without markers a
# Vietnamese PR followed by a Japanese PR would leave BOTH locale instructions
# in the shared global settings and produce mixed-language output.
_LANG_INSTR_BEGIN = "<!-- pr-agent-response-language:begin -->"
_LANG_INSTR_END = "<!-- pr-agent-response-language:end -->"


def _strip_lang_instruction_block(text: str) -> str:
    begin = text.find(_LANG_INSTR_BEGIN)
    if begin == -1:
        return text
    end = text.find(_LANG_INSTR_END, begin)
    if end == -1:
        return text[:begin]
    return (text[:begin] + text[end + len(_LANG_INSTR_END):]).strip()


def _apply_review_upgrade_for_command(pr_url: str) -> None:
    """Apply elite review instructions + learned invariants on non-webhook paths.

    The webhook handlers call apply_review_upgrade before dispatch; this hook
    gives CLI/direct PRAgent invocations (e.g. `pr-agent --pr_url=... review`)
    the same coverage. PR title/body are fetched best-effort for language
    detection; provider failures fall back to the default language.
    """
    from pr_agent.servers.review_upgrade import apply_review_upgrade, repo_slug_from_url

    pr_title = pr_body = ""
    try:
        provider = get_git_provider_with_context(pr_url)
        get_title = getattr(provider, "get_title", None)
        get_body = getattr(provider, "get_pr_description_full", None)
        if callable(get_title):
            pr_title = get_title() or ""
        if callable(get_body):
            pr_body = get_body() or ""
    except Exception:
        get_logger().warning(
            "Review upgrade: could not fetch PR title/body for language detection"
        )
    apply_review_upgrade(pr_title=pr_title, pr_body=pr_body, repo=repo_slug_from_url(pr_url))


def publish_incomplete_files_comment(
    pr_url: str, error: IncompleteProviderPullRequestFilesError
) -> None:
    """Publish one trusted, sanitized provider notice without replacing the primary failure."""
    try:
        _publish_incomplete_files_comment(pr_url, error)
    except Exception:
        # Preserve the original completeness failure by containing every
        # ordinary provider or rendering failure from this secondary notice.
        get_logger().exception("Failed to prepare the incomplete-files notice")


def _publish_incomplete_files_comment(
    pr_url: str, error: IncompleteProviderPullRequestFilesError
) -> None:
    if not get_settings().get("CONFIG.PUBLISH_OUTPUT", True):
        return

    try:
        provider = get_git_provider_with_context(pr_url)
    except Exception:
        get_logger().exception("Failed to get a provider for the incomplete-files notice")
        return

    try:
        comments = provider.get_issue_comments_newest_first()
        for comment in comments:
            try:
                body = provider._get_comment_body(comment)
            except Exception:
                # Ignore comments whose bodies cannot be read. Continue looking
                # for a verifiable PR-Agent marker and publish if none can be
                # confirmed.
                get_logger().warning(
                    "Failed to read an existing incomplete-files notice; continuing"
                )
                continue
            if not comment_matches_identity(body, error.notice_marker):
                continue
            try:
                if provider.is_comment_authored_by_pr_agent(comment):
                    return
            except Exception:
                get_logger().exception("Failed to verify the author of an incomplete-files notice")
    except Exception:
        get_logger().exception("Failed to inspect existing incomplete-files notices")

    body = add_comment_identity(
        error.notice,
        error.notice_marker,
        provider,
    )
    try:
        provider.publish_comment(body)
    except Exception:
        get_logger().exception("Failed to publish the incomplete-files notice")

def _split_command(command: str, *, single_quotes: bool = True) -> list[tuple[str, bool]]:
    """Split an auto command and retain whether each token was quoted.

    ``shlex.split`` removes quote markers before setting overrides are handed to
    ``yaml.safe_load``. That makes a quoted ``#`` look like a YAML comment and
    changes quoted scalar values such as ``"true"`` into booleans. This small
    tokenizer keeps the normal shell-style token boundaries while recording the
    presence of quotes so setting values can be normalized as strings later.

    Apostrophes inside a word remain literal, matching the legacy request parser
    (for example, ``What's``). An apostrophe at a token boundary or immediately
    after ``=`` still starts a single-quoted value, as used by the documented
    webhook configuration examples. Raw request parsing disables single quotes
    to match its shlex lexer.
    """
    tokens = []
    token = []
    quote = None
    value_was_quoted = False
    equals_seen = False
    token_started = False

    def flush_token():
        nonlocal equals_seen, token_started, token, value_was_quoted
        if token_started:
            tokens.append(("".join(token), value_was_quoted))
        token = []
        equals_seen = False
        token_started = False
        value_was_quoted = False

    index = 0
    while index < len(command):
        character = command[index]
        if quote is None:
            if character.isspace():
                flush_token()
            elif character == "\\":
                if index + 1 >= len(command):
                    raise ValueError("No escaped character")
                token.append(command[index + 1])
                token_started = True
                index += 1
            elif character == "=":
                token.append(character)
                equals_seen = True
                token_started = True
            elif character == '"':
                quote = character
                value_was_quoted = equals_seen
                token_started = True
            elif single_quotes and character == "'" and (not token_started or command[index - 1] == "="):
                quote = character
                value_was_quoted = equals_seen
                token_started = True
            else:
                token.append(character)
                token_started = True
        elif quote == "'":
            if character == "'":
                quote = None
            else:
                token.append(character)
        else:
            if character == '"':
                quote = None
            elif character == "\\":
                if index + 1 >= len(command):
                    raise ValueError("No escaped character")
                escaped = command[index + 1]
                if escaped in {'"', "\\", "$", "`"}:
                    token.append(escaped)
                elif escaped != "\n":
                    token.extend(("\\", escaped))
                index += 1
            else:
                token.append(character)
        index += 1

    if quote is not None:
        raise ValueError("No closing quotation")
    flush_token()
    return tokens


def parse_command(command: str) -> list[str]:
    """Normalize configured command strings to argv without applying settings."""
    tokens = _split_command(command)
    if not tokens:
        return []

    (action, _), *token_args = tokens
    args = []
    for argument, value_was_quoted in token_args:
        if value_was_quoted and argument.startswith("--") and "=" in argument:
            key, value = argument.split("=", 1)
            _, parsed = _fix_key_value(key, value)
            # A quoted list such as --ignore.glob="['*.py']" is the user's explicit list value,
            # so JSON-encoding it would collapse it into a string and silently disable list
            # settings. Other quoted values keep being encoded so update_settings_from_args
            # cannot coerce "true" to a boolean or a colon-prefixed value to a mapping.
            if not isinstance(parsed, list):
                argument = f"{key}={json.dumps(value, ensure_ascii=False)}"
        args.append(argument)
    return [action] + args


def _reencode_quoted_setting_args(command: str, args: list[str]) -> list[str]:
    """Keep quoted setting values as strings in raw command strings.

    The raw request parser strips quotes before ``update_settings_from_args``
    hands values to ``yaml.safe_load``, which coerces ``"true"`` to a boolean or
    a colon-prefixed string to a mapping. When the original command quoted a
    value that YAML would coerce to a non-string, re-encode it as JSON so the
    applied setting keeps the string the user typed, matching ``parse_command``.
    Plain scalars such as ``--pr_reviewer.num_max_findings=3`` keep their normal
    type conversion. Quoted lists keep their list type.
    Match quote flags by argument position so repeated values retain their own types.
    """
    try:
        tokens = _split_command(command, single_quotes=False)[1:]
    except ValueError:
        tokens = []
    encoded = []
    for index, argument in enumerate(args):
        value_was_quoted = index < len(tokens) and tokens[index][0] == argument and tokens[index][1]
        if value_was_quoted and argument.startswith("--") and "=" in argument:
            key, value = argument.split("=", 1)
            _, parsed = _fix_key_value(key, value)
            if not isinstance(parsed, (str, list)):
                argument = f"{key}={json.dumps(value, ensure_ascii=False)}"
        encoded.append(argument)
    return encoded


def _validation_args(args: list[str]) -> list[str]:
    """Project setting arguments to their keys for command-line validation.

    A mapping value sets many keys at once, so it is kept whole and every nested
    ``section.key`` path is validated instead of only the section before ``=``.
    """
    return [
        argument if CliArgs.is_mapping_arg(argument) else argument.split("=", 1)[0]
        for argument in args
    ]


def prepare_command(command: str) -> list[str]:
    """Apply validated automatic overrides and retain them for dispatch.

    Apply settings now so they can control repository loading. Return the same
    argv so ``PRAgent`` reapplies overrides after repository settings are loaded.
    Quoted setting values retain their string type; quoted lists keep their list type.
    """
    command_args = parse_command(command)
    if not command_args:
        return []
    action, *args = command_args
    kept, rejected = [], []
    for argument in args:
        # Validate the key only. The value is free text - a review instruction may legitimately
        # mention openai.key or config.url - and only the key can actually set a setting.
        is_allowed, offending_param = CliArgs.validate_user_args(_validation_args([argument]))
        if is_allowed:
            kept.append(argument)
        else:
            rejected.append(offending_param)
    if rejected:
        get_logger().error(
            "Dropping auto-command argument(s) targeting forbidden param(s): "
            + ", ".join(f"'{param}'" for param in rejected))
    update_settings_from_args(kept)
    return [action] + kept


def _tool_review_issues(tool) -> list:
    """Best-effort extraction of the run's structured findings from a tool instance.

    Prefers the verified/snapshotted review data; falls back to the persisted
    finding-state records (whose ``body`` embeds the issue header, so severity
    classification still sees the markers).
    """
    if tool is None:
        return []
    for attr in ("_structured_review_data", "prediction_data"):
        data = getattr(tool, attr, None)
        if isinstance(data, dict):
            issues = (data.get("review") or {}).get("key_issues_to_review")
            if isinstance(issues, list):
                return issues
    state_result = getattr(tool, "_review_state_result", None)
    state = getattr(state_result, "state", None)
    findings = state.get("findings") if isinstance(state, dict) else None
    return findings if isinstance(findings, list) else []


def _tool_pr_author(tool) -> str:
    """Best-effort PR author login from the tool's git provider.

    PyGithub exposes ``pr.user.login``; other providers may carry ``author``
    (a string or an object with ``login``) or a plain ``user`` string. Any
    shape mismatch yields "" — author is enrichment, never required.
    """
    if tool is None:
        return ""
    provider = getattr(tool, "git_provider", None)
    pr = getattr(provider, "pr", None)
    if pr is None:
        return ""
    candidates = []
    if isinstance(pr, dict):
        candidates.extend([pr.get("author"), pr.get("user_login")])
        user = pr.get("user")
        candidates.append(user.get("login") if isinstance(user, dict) else user)
    else:
        for obj in (getattr(pr, "user", None), pr):
            login = getattr(obj, "login", None)
            if isinstance(login, str):
                candidates.append(login)
            raw = getattr(obj, "author", None)
            if isinstance(raw, str):
                candidates.append(raw)
            elif raw is not None:
                inner = getattr(raw, "login", None)
                if isinstance(inner, str):
                    candidates.append(inner)
    for candidate in candidates:
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()[:100]
    return ""


async def _record_review_run(action: str, pr_url: str, tool, outcome: str,
                             error: str | None, details) -> None:
    """Append the finished run to the structured store; never raises."""
    try:
        repo, pr = review_run_store.parse_repo_pr(pr_url)
        issues = _tool_review_issues(tool)
        findings = review_run_store.summarize_findings(issues)
        finding_details = review_run_store.summarize_finding_details(issues)
        # Merge-readiness score: deterministic, computed only for successful
        # review-family runs from the same post-verification issue list the
        # published summary renders. The reviewer caches its score on
        # ``_merge_readiness_score`` so the comment footer and this record
        # always agree; other tools fall back to computing it here.
        score = None
        if outcome == "success":
            score = getattr(tool, "_merge_readiness_score", None)
            if score is None and action in review_run_store.REVIEW_ACTIONS:
                try:
                    score = review_run_store.compute_review_score(issues)
                except Exception:
                    score = None
        triage = None
        try:
            triage = review_run_store.summarize_static_triage(
                getattr(tool, "_static_triage_result", None))
        except Exception:
            triage = None
        # P1-7: resolved-fraction over the tracked review-state findings, the
        # same metric _log_outdated_rate emits as OUTDATED_RATE. Persisted on
        # the run record so the dashboard can aggregate suggestion adoption.
        outdated = None
        if outcome == "success":
            try:
                metric = compute_outdated_rate(
                    getattr(getattr(tool, "_review_state_result", None),
                            "state", None))
                if metric is not None:
                    rate, resolved, total = metric
                    outdated = {"rate": round(rate, 4),
                                "resolved": resolved, "total": total}
            except Exception:
                outdated = None
        trigger = "auto" if get_settings().get("config.is_auto_command", False) else "command"
        try:
            level = str(get_settings().pr_reviewer.get("review_profile", "balanced") or "balanced")
        except Exception:
            level = ""
        model = ""
        if details is not None:
            model = details.model_used or (
                details.models_used[-1] if details.models_used else ""
            ) or ""
        if not model:
            try:
                model = str(get_settings().config.get("model") or "")
            except Exception:
                model = ""
        # Persist the run's token/cache usage for the dashboard analytics.
        # Omitted entirely when the provider reported nothing, so runs keep
        # their old shape. cost_usd is only present when LiteLLM could price
        # at least one call (config.output_run_cost gates collection).
        token_usage = None
        if details is not None:
            try:
                token_usage = {
                    "prompt_tokens": details.prompt_tokens,
                    "completion_tokens": details.completion_tokens,
                    "cache_read_tokens": details.cache_read_tokens,
                    "cache_creation_tokens": details.cache_creation_tokens,
                    "total_tokens": details.total_tokens,
                }
                if details.known_cost_call_count and details.total_cost_usd > 0:
                    token_usage["cost_usd"] = float(details.total_cost_usd)
                # Per-stage breakdown rides inside token_usage; the store lifts
                # it onto the run record as a dict (not an int field).
                stage_tokens = details.stage_token_breakdown()
                if stage_tokens:
                    token_usage["stage_tokens"] = stage_tokens
                if not any(token_usage.values()):
                    token_usage = None
            except Exception:
                token_usage = None
        await review_run_store.record_review_run_async(
            repo,
            pr,
            command=action,
            level=level,
            trigger=trigger,
            outcome=outcome,
            findings=findings,
            finding_details=finding_details,
            duration_s=details.duration_seconds if details is not None else 0.0,
            model=model,
            error=error,
            score=score,
            author=_tool_pr_author(tool),
            triage=triage,
            outdated=outdated,
            token_usage=token_usage,
            gate=getattr(tool, "_quality_gate", None),
            ratings=getattr(tool, "_quality_ratings", None),
        )
    except Exception as e:
        get_logger().warning(f"Review-run store recording failed: {type(e).__name__}: {e}")


def _record_token_metrics(action: str, git_provider: str) -> None:
    """Export the run's token usage through the OTel counters, if any was collected.

    Repo and PR stay out of the labels on purpose: they are high-cardinality, the same
    reason the command counter omits them. Zero values are skipped, so a provider that
    reports no usage adds nothing.
    """
    details = get_run_details()
    if details is None:
        return
    labels = {
        "pr_agent.command": action,
        "vcs.provider.name": git_provider,
        "pr_agent.fallback_used": details.fallback_used,
    }
    tokens_counter = get_tokens_counter()
    for token_type, count in (
        ("input", details.prompt_tokens),
        ("output", details.completion_tokens),
        ("cache_read", details.cache_read_tokens),
        ("cache_creation", details.cache_creation_tokens),
    ):
        if count:
            tokens_counter.add(count, {**labels, "gen_ai.token.type": token_type})
    if details.num_ai_calls:
        get_ai_calls_counter().add(details.num_ai_calls, labels)


class PRAgent:
    def __init__(self, ai_handler: partial[BaseAiHandler,] = LiteLLMAIHandler):
        self.ai_handler = ai_handler  # handler factory passed to each tool when it is instantiated

    async def _handle_request(
        self, pr_url, request, notify=None, propagate_tool_errors: bool | None = None
    ) -> bool | RequestOutcome:
        # Exceptions raised inside are caught below, but a BaseException (e.g. the
        # CancelledError a webhook timeout raises) still escapes the span, and the SDK
        # would auto-record its message and stacktrace — request content, so opt-in.
        record_details = bool(get_settings().get("OTEL.INCLUDE_ERROR_DETAILS", False))
        with get_tracer().start_as_current_span(
            "pr_agent.command",
            record_exception=record_details,
            set_status_on_exception=record_details,
        ) as span:
            if get_settings().get("OTEL.INCLUDE_PR_URL", False):
                span.set_attribute("pr_agent.pr_url", pr_url)
            try:
                if propagate_tool_errors is None:
                    return await self._run_command(pr_url, request, notify, span)
                try:
                    context["settings"]
                except Exception:
                    # Create request-local settings before awaiting commands outside middleware.
                    with request_cycle_context({"settings": copy.deepcopy(global_settings)}):
                        return await self._run_command(
                            pr_url, request, notify, span, propagate_tool_errors=propagate_tool_errors
                        )
                return await self._run_command(
                    pr_url, request, notify, span, propagate_tool_errors=propagate_tool_errors
                )
            except Exception as e:
                get_logger().exception("Failed to process the command.")
                if isinstance(e, IncompleteProviderPullRequestFilesError):
                    await asyncio.to_thread(publish_incomplete_files_comment, pr_url, e)
                # Status carries no description: it is free text, and the exception
                # message can embed PR URLs, repo names, or other request content.
                span.set_status(StatusCode.ERROR)
                span.set_attribute("error.type", type(e).__name__)
                if record_details:
                    span.set_attribute("error.message", str(e))
                    span.record_exception(e)
                return False

    async def _run_command(
        self, pr_url, request, notify, span, propagate_tool_errors: bool | None = None
    ) -> bool | RequestOutcome:
        # Evaluate repository policy before command overrides, notifications or tools.
        apply_repo_settings(pr_url)
        if enforce_request_policy(pr_url) is False:
            span.set_attribute("pr_agent.request.ignored", True)
            return RequestOutcome.SKIPPED

        if isinstance(request, str):
            lexer = shlex.shlex(request, posix=True)
            lexer.whitespace_split = True
            # Keep apostrophes literal without adding backslashes inside double quotes.
            lexer.quotes = '"'
            # Treat "#" as ordinary text. shlex drops it and everything after it as a shell
            # comment, which silently truncated questions such as "/ask what does #123 do?".
            # This input is a single already-parsed command, never a shell script.
            lexer.commenters = ''
            action, *raw_args = list(lexer)
            args = _reencode_quoted_setting_args(request, raw_args)
        else:
            action, *raw_args = request
            args = raw_args

        # validate args
        is_valid, arg = CliArgs.validate_user_args(_validation_args(raw_args))
        if not is_valid:
            get_logger().error(
                f"CLI argument for param '{arg}' is forbidden. Use instead a configuration file."
            )
            span.set_status(StatusCode.ERROR)
            span.set_attribute("error.type", "invalid_argument")
            span.set_attribute("error.argument", arg)
            return False

        # Update settings from args
        args = update_settings_from_args(args)

        # Mirror the webhook path: github_app.py calls apply_review_upgrade
        # before dispatch, so CLI/direct invocations get the same elite
        # instructions and learned invariants. The upgrade block is
        # marker-delimited and merged, so re-application is idempotent.
        if isinstance(action, str) and action.lstrip("/").lower() in _REVIEW_UPGRADE_ACTIONS:
            try:
                _apply_review_upgrade_for_command(pr_url)
            except Exception:
                get_logger().exception(
                    "Failed to apply review upgrade; continuing with base instructions"
                )

        # Append the response language in the extra instructions. The marked
        # block is stripped unconditionally first: an English PR following a
        # Vietnamese/Japanese one must not inherit the stale locale directive.
        response_language = get_settings().config.get('response_language', 'en-us')
        settings = get_settings()
        for key in settings:
            setting = settings.get(key)
            if isinstance(setting, dynaconf.DataDict):
                if hasattr(setting, 'extra_instructions'):
                    current_extra_instructions = _strip_lang_instruction_block(
                        str(setting.extra_instructions or "")
                    )

                    if response_language.lower() == 'en-us':
                        setting.extra_instructions = current_extra_instructions
                        continue

                    get_logger().info(f'User has set the response language to: {response_language}')

                    # Define the language-specific instruction and the separator
                    lang_instruction_text = (f"Your response MUST be written in the language corresponding "
                                             f"to locale code: '{response_language}'. This is crucial. "
                                             f"Keep schema control values (such as 'No', 'Yes', 'None', "
                                             f"'false') in their original English form and do not translate them.")
                    lang_block = (f"{_LANG_INSTR_BEGIN}\n{lang_instruction_text}\n{_LANG_INSTR_END}")
                    separator_text = "\n======\n\nIn addition, "

                    if current_extra_instructions:
                        setting.extra_instructions = (current_extra_instructions
                                                      + separator_text + lang_block)
                    else:
                        setting.extra_instructions = lang_block

        action = action.lstrip("/").lower()

        span.set_attribute("pr_agent.args_count", len(args))
        _git_provider = get_settings().config.git_provider
        span.set_attribute("vcs.provider.name", _git_provider)

        if action not in command2class:
            get_logger().warning(f"Unknown command: {action}")
            span.set_status(StatusCode.ERROR)
            span.set_attribute("error.type", "unknown_command")
            if get_settings().get("OTEL.INCLUDE_ERROR_DETAILS", False):
                span.set_attribute("error.message", f"Unknown command: {action}")
            # Record the rejected command as a failure so analytics see it;
            # without this it would be invisible or, worse, miscounted.
            if review_run_store.parse_repo_pr(pr_url)[0]:
                init_run_details()
                await _record_review_run(action, pr_url, None, "failure",
                                         "unknown_command", get_run_details())
            return False

        # Only after validation: an unknown action is arbitrary user input and
        # must not become a span name, span attribute, or metric label.
        span.update_name(f"pr_agent {action}")
        span.set_attribute("pr_agent.command", action)
        get_commands_counter().add(1, {"pr_agent.command": action, "vcs.provider.name": _git_provider})

        settings = get_settings()
        if propagate_tool_errors is not None:
            # Apply this after repository and command settings so callers that require an honest
            # result cannot be overridden by either source. Restore it below for request isolation.
            previous_propagation = settings.get("CONFIG.PROPAGATE_TOOL_ERRORS", False)
            settings.set("CONFIG.PROPAGATE_TOOL_ERRORS", propagate_tool_errors)
        # Install a fresh collector at the per-command boundary so the finally block
        # exports this command's usage and never repeats or inherits a prior command's
        # counts. Tools that run their own collector (e.g. /review) replace it on entry.
        init_run_details()
        run_tool = None
        run_outcome = "success"
        run_error = None
        try:
            with get_logger().contextualize(command=action, pr_url=pr_url):
                get_logger().info("PR-Agent request handler started", analytics=True)
                if action == "answer":
                    if notify:
                        notify()
                    run_tool = PRReviewer(pr_url, is_answer=True, args=args, ai_handler=self.ai_handler)
                    await run_tool.run()
                elif action == "auto_review":
                    run_tool = PRReviewer(pr_url, is_auto=True, args=args, ai_handler=self.ai_handler)
                    await run_tool.run()
                else:
                    if notify:
                        notify()

                    run_tool = command2class[action](pr_url, ai_handler=self.ai_handler, args=args)
                    result = await run_tool.run()
                    if result is False:
                        # A tool that reports failure by return value (rather than
                        # raising or flagging command_failed) must not be recorded
                        # as a success. Only the recorded outcome changes here —
                        # the command's return contract stays as before.
                        run_outcome = "failure"
                        run_error = run_error or f"{action}_tool_returned_false"
                    if action == "add_docs" and result is False:
                        span.set_status(StatusCode.ERROR)
                        span.set_attribute("error.type", "documentation_publication_failed")
                        run_outcome = "failure"
                        run_error = "documentation_publication_failed"
                        return False

                span.set_status(StatusCode.OK)
                return True
        except Exception as exc:
            run_outcome = "failure"
            run_error = f"{type(exc).__name__}: {exc}"[:200]
            raise
        finally:
            details = get_run_details()
            # A tool that swallowed its own error returns normally; the auto-command
            # loop already treats that as a failure, so the run record must agree.
            if run_outcome == "success" and command_failed():
                run_outcome = "failure"
                run_error = run_error or "command_failed"
            _record_token_metrics(action, _git_provider)
            if propagate_tool_errors is not None:
                settings.set("CONFIG.PROPAGATE_TOOL_ERRORS", previous_propagation)
            await _record_review_run(action, pr_url, run_tool, run_outcome, run_error, details)

    async def handle_request(
        self, pr_url, request, notify=None, propagate_tool_errors: bool | None = None
    ) -> bool | RequestOutcome:
        """Return True, False, or RequestOutcome.SKIPPED without raising command errors.

        Callers must check for SKIPPED before reactions or other command follow-up.
        """
        try:
            if propagate_tool_errors is None:
                return await self._handle_request(pr_url, request, notify)
            return await self._handle_request(
                pr_url, request, notify, propagate_tool_errors=propagate_tool_errors
            )
        except Exception:
            # _handle_request already catches command failures and annotates the span;
            # this is the outer contract every caller relies on — webhook handlers and
            # the router get False for failures. Policy skips are a distinct return value.
            get_logger().exception("Failed to process the command.")
            return False
        finally:
            # Serverless environments freeze after the response and are reaped
            # without running atexit, so export at the request boundary; the
            # worker thread keeps a slow collector from stalling the event loop.
            await asyncio.to_thread(flush_telemetry)
