import argparse
import asyncio
import copy
import json
import os
import re
import sys
import time
from contextlib import contextmanager

from starlette_context import context, request_cycle_context

from pr_agent.agent.pr_agent import PRAgent, commands, parse_command
from pr_agent.agent.request_policy import RequestOutcome
from pr_agent.algo.ai_handlers.litellm_helpers import (
    DEFAULT_CALLBACK_TIMEOUT_SECONDS,
    drain_litellm_callbacks,
    litellm_callbacks_registered,
)
from pr_agent.algo.artifacts import inject_artifact_context
from pr_agent.algo.review_json_output import review_json_output_path
from pr_agent.algo.run_details import command_failed, init_run_details
from pr_agent.algo.run_output import get_version
from pr_agent.command_descriptions import COMMAND_DESCRIPTIONS
from pr_agent.config_loader import get_settings
from pr_agent.doctor import DOCTOR_COMMANDS, run_doctor_checks
from pr_agent.log import get_logger, setup_logger

log_level = os.environ.get("LOG_LEVEL", "INFO")
setup_logger(log_level)

_PLAIN_DIFF_MARKDOWN_COMMANDS = frozenset({
    "review", "review_pr", "auto_review",
    "describe", "describe_pr",
    "improve", "improve_code",
    "ask", "ask_question",
    "config", "settings", "help",
})
_JSON_REVIEW_COMMANDS = frozenset({"review", "review_pr"})
_JSON_IMPROVE_COMMANDS = frozenset({"improve", "improve_code"})
_JSON_DESCRIBE_COMMANDS = frozenset({"describe", "describe_pr"})
_OUTPUT_OPTIONS = ("--output", "--json-output")
_CLI_CONTEXT_CACHES = (
    "git_provider", "repo_settings", "git_files", "diff_files", "authenticated_provider_settings",
    "extra_config_payloads",
)


@contextmanager
def _cli_settings_scope():
    """Give one CLI invocation its own settings and target-derived caches."""
    try:
        scope_data = context.copy()
    except Exception:
        scope_data = {}
    scope_data["settings"] = copy.deepcopy(get_settings())
    for cache_key in _CLI_CONTEXT_CACHES:
        scope_data.pop(cache_key, None)

    scope_data["installation_id"] = get_settings().github.installation_id if get_settings().github.deployment_type == "app" else None
    cm = request_cycle_context(scope_data)
    cm.__enter__()
    try:
        yield
    finally:
        # Reset the context even when BaseException would skip the bare generator's cleanup.
        cm.__exit__(None, None, None)


def _resolve_output_option(parser, arg):
    option_text = arg.partition("=")[0]
    if option_text in _OUTPUT_OPTIONS:
        return option_text
    if not option_text.startswith("--") or not parser.allow_abbrev:
        return None

    # argparse has no public API for resolving one option spelling. Reuse its
    # own option table so misplaced options follow the parser's abbreviation
    # rules and future ambiguous prefixes are left untouched.
    matches = parser._get_option_tuples(option_text)
    if len(matches) == 1 and matches[0][1] in _OUTPUT_OPTIONS:
        return matches[0][1]
    return None


def _validate_output_options(parser, args, diff_mode):
    for arg in getattr(args, "rest", []):
        option = _resolve_output_option(parser, arg)
        if option:
            parser.error(
                f"{option} must appear before the command "
                f"(for example: --stdin {option} result review)"
            )

    output = getattr(args, "output", None)
    json_output = getattr(args, "json_output", None)
    for option, value in (("--output", output), ("--json-output", json_output)):
        if value is not None and not value:
            parser.error(f"{option} requires a non-empty path")

    command = args.command.lstrip("/").lower()
    if output is not None:
        if not diff_mode:
            parser.error("--output is only supported in plain-diff mode (--stdin or --diff-file)")
        if command not in _PLAIN_DIFF_MARKDOWN_COMMANDS:
            parser.error(f"--output is not supported for plain-diff command '{command}'")

    if json_output is not None:
        pr_tool_commands = _JSON_IMPROVE_COMMANDS | _JSON_DESCRIBE_COMMANDS
        if command not in _JSON_REVIEW_COMMANDS | pr_tool_commands:
            parser.error("--json-output is only supported for review commands (review or review_pr), "
                         "and for improve or describe commands with --pr_url")
        if diff_mode and command in pr_tool_commands:
            parser.error("--json-output is only supported for review commands in plain-diff mode; "
                         "use --pr_url to write improve suggestions or the description as JSON")
        if not diff_mode and (not args.pr_url or args.issue_url):
            parser.error("--json-output requires --pr_url, --stdin, or --diff-file")


def set_parser():
    parser = argparse.ArgumentParser(description='AI based pull request analyzer', usage=
    f"""\
    Usage: cli.py --pr_url=<URL on supported git hosting service> <command> [<args>].
    For example:
    - cli.py --pr_url=... review
    - cli.py --pr_url=... describe
    - cli.py --pr_url=... improve
    - cli.py --pr_url=... ask "write me a poem about this PR"
    - cli.py --issue_url=... similar_issue

    Supported commands:
    - review / review_pr - {COMMAND_DESCRIPTIONS["review"]}

    - doctor - Check the deployment (model configured, provider key, model endpoint) without a PR.

    - ask / ask_question [question] - Ask a question about the PR.

    - describe / describe_pr - {COMMAND_DESCRIPTIONS["describe"]}

    - improve / improve_code - {COMMAND_DESCRIPTIONS["improve"]}
    Extended mode ('improve --extended') employs several calls, and provides a more thorough feedback

    - update_changelog - Update the changelog based on the PR's contents.

    - add_docs

    - generate_labels

    - tests / test / unittest - Generate focused unit-test suggestions for the PR's changed code.

    Configuration:
    To edit any configuration parameter from 'configuration.toml', just add -config_path=<value>.
    For example: 'python cli.py --pr_url=... review --pr_reviewer.extra_instructions="focus on the file: ..."'
    """)
    parser.add_argument('--version', action='version', version=f'pr-agent {get_version()}')
    parser.add_argument('--pr_url', type=str, help='The URL of the PR to review', default=None)
    parser.add_argument('--issue_url', type=str, help='The URL of the Issue to review', default=None)
    parser.add_argument('--config-branch', type=str, help='Git branch to load .pr_agent.toml from', default=None)
    parser.add_argument(
        "--extra_config_url",
        type=str,
        default=os.environ.get("PR_AGENT_EXTRA_CONFIG_URL"),
        help=(
            "URL or local path of an additional .pr_agent.toml to merge before the "
            "repo-local config (e.g. shared/org defaults). Accepts http(s):// URLs or "
            "a filesystem path. For private endpoints, set PR_AGENT_EXTRA_CONFIG_AUTH_HEADER "
            "(e.g. 'PRIVATE-TOKEN: <token>' or 'JOB-TOKEN: $CI_JOB_TOKEN'). "
            "Repo-local .pr_agent.toml overrides values set here."
        ),
    )
    parser.add_argument("--diff-file", dest="diff_file", type=str, default=None,
                        help="Path to a unified diff file to review (plain-diff local mode)")
    parser.add_argument("--stdin", action="store_true", default=False,
                        help="Read a unified diff from stdin (plain-diff local mode)")
    parser.add_argument("--output", dest="output", type=str, default=None,
                        help=("Write Plain Diff Markdown output to this file "
                              "(place before the command)"))
    parser.add_argument("--json-output", dest="json_output", type=str, default=None,
                        help=("Write a parsed review and token usage to this JSON file "
                              "(place before the review command)"))
    parser.add_argument('command', type=str, help='The', choices=[*commands, *DOCTOR_COMMANDS], default='review')
    parser.add_argument('rest', nargs=argparse.REMAINDER, default=[])
    return parser


_CI_GATE_MODES = ("off", "findings", "strict")
_CI_GATE_REVIEW_COMMANDS = frozenset({"review", "review_pr"})
# Severity markers that mark a finding as non-actionable noise. Anything else
# (including unmarked findings) counts as actionable. The bracketed triage
# labels ([Informational], [Already-Addressed], [False-Positive]) are emitted
# by confidence-gated demotion and triage passes, so they are noise too.
_CI_GATE_LOW_SEVERITY_RE = re.compile(
    r"\[(nit|question|p3|informational|already[- ]addressed|false[- ]positive|pre[- ]existing)\]"
    r"|\bseverity\s*[:=]\s*(nit|question|p3|informational|already[- ]addressed|false[- ]positive|pre[- ]existing)\b",
    re.IGNORECASE)
_CI_GATE_LOW_SEVERITY_VALUES = frozenset({
    "nit", "question", "p3", "informational",
    "already-addressed", "already addressed", "false-positive", "false positive",
    "pre-existing", "pre existing",
})
# Triage labels emitted only by the confidence-demotion/triage passes; unlike
# [nit]/[p3] they essentially never appear in reviewed code, so they are safe
# markers for the markdown (best-effort) gate path.
_CI_GATE_TRIAGE_LABEL_RE = re.compile(
    r"\[(informational|already[- ]addressed|false[- ]positive|pre[- ]existing)\]", re.IGNORECASE)
_CI_GATE_BLOCKING_RE = re.compile(
    r"\[(p0|blocking)\]|\bseverity\s*[:=]\s*(p0|blocking)\b", re.IGNORECASE)


def _ci_gate_mode() -> str:
    """Resolve the CI gate mode: SHINO_REVIEW_CI_GATE env, then config.ci_gate."""
    raw = os.environ.get("SHINO_REVIEW_CI_GATE")
    if raw is None or not raw.strip():
        try:
            raw = get_settings().config.get("ci_gate", None)
        except Exception:
            raw = None
    mode = str(raw or "off").strip().lower()
    if mode not in _CI_GATE_MODES:
        if mode != "off":
            get_logger().warning(f"Ignoring invalid CI gate mode {raw!r}; expected one of {_CI_GATE_MODES}")
        return "off"
    return mode


def _ci_gate_score_floor() -> int:
    """Score floor for hard-fail: SHINO_REVIEW_SCORE_FLOOR env, then config.ci_score_floor."""
    raw = os.environ.get("SHINO_REVIEW_SCORE_FLOOR")
    if raw is None or not raw.strip():
        try:
            raw = get_settings().config.get("ci_score_floor", None)
        except Exception:
            raw = None
    try:
        return max(0, min(100, int(str(raw if raw is not None else 50).strip())))
    except (TypeError, ValueError):
        get_logger().warning(f"Ignoring invalid CI score floor {raw!r}; using 50")
        return 50


def _ci_gate_issue_text(issue: dict) -> str:
    return " ".join(
        str(issue.get(field) or "")
        for field in ("severity", "issue_header", "issue_content")
    )


def _ci_gate_review_signals(review: dict, strict: bool) -> tuple[bool, bool]:
    """Return (has_actionable_findings, hard_fail) for a structured review dict."""
    review = review.get("review") if isinstance(review.get("review"), dict) else review
    if not isinstance(review, dict):
        return False, False

    merge_recommendation = str(review.get("merge_recommendation") or "").strip().lower()
    risk_level = str(review.get("risk_level") or "").strip().lower()
    score = review.get("score")
    try:
        score = int(score) if score is not None else None
    except (TypeError, ValueError):
        score = None

    issues = review.get("key_issues_to_review")
    issues = [i for i in issues if isinstance(i, dict)] if isinstance(issues, list) else []

    has_blocking = False
    has_actionable = False
    for issue in issues:
        text = _ci_gate_issue_text(issue)
        severity = str(issue.get("severity") or "").strip().lower()
        low_noise = (
            severity in _CI_GATE_LOW_SEVERITY_VALUES
            or (not severity and bool(_CI_GATE_LOW_SEVERITY_RE.search(text)))
        )
        if _CI_GATE_BLOCKING_RE.search(text) or severity in ("p0", "blocking"):
            has_blocking = True
        if not low_noise or strict:
            has_actionable = True

    hard_fail = (
        merge_recommendation == "changes_required"
        or has_blocking
        or (score is not None and score < _ci_gate_score_floor())
        or (strict and (merge_recommendation == "needs_review" or risk_level == "high"))
    )
    return has_actionable or hard_fail, hard_fail


def _ci_gate_markdown_signals(markdown: str, strict: bool) -> tuple[bool, bool]:
    """Best-effort severity scan of rendered review markdown; fails safe to clean."""
    if not markdown:
        return False, False
    if "no major issues detected" in markdown.lower():
        return False, False

    hard_fail = bool(
        re.search(r"merge recommendation\D{0,40}changes required", markdown, re.IGNORECASE)
        # Benchmark badges are camo URLs, so severity is only visible via the
        # <img alt="..."> attribute: BLOCKING/P0/P1 are hard fails.
        or re.search(r'alt="(?:BLOCKING|P0|P1)"|badges/p0\.svg', markdown, re.IGNORECASE)
        or _CI_GATE_BLOCKING_RE.search(markdown)
    )
    if strict and re.search(r"merge recommendation\D{0,40}needs review", markdown, re.IGNORECASE):
        hard_fail = True

    # Score scale normalization: benchmark markdown emits "Confidence Score: N/5"
    # on a 1-5 scale while the floor is 0-100, so an explicit "N/M" (or "N out of
    # M") fraction is normalized to 0-100. A bare number is already 0-100.
    score_match = re.search(
        r"score\D{0,20}(\d{1,3})(?:\s*(?:/|out of)\s*(\d{1,3}))?", markdown, re.IGNORECASE)
    if score_match:
        score_value = int(score_match.group(1))
        denominator = int(score_match.group(2)) if score_match.group(2) else 0
        if denominator > 0:
            score_value = round(score_value * 100 / denominator)
        if score_value < _ci_gate_score_floor():
            hard_fail = True

    has_important = bool(re.search(r'alt="IMPORTANT"', markdown, re.IGNORECASE))
    has_low_noise_only = bool(
        re.search(r'alt="(NIT|QUESTION|INFORMATIONAL)"', markdown, re.IGNORECASE)
        # Triage labels such as [Informational]/[Already-Addressed]/[False-Positive]
        # mark demoted findings; count them as low-noise unless an IMPORTANT badge
        # or a blocking/P0/P1 marker shows real findings are present.
        or (_CI_GATE_TRIAGE_LABEL_RE.search(markdown)
            and not re.search(r'alt="(?:P0|P1|BLOCKING)"|\[(?:p0|p1|blocking|important)\]',
                              markdown, re.IGNORECASE))
    ) and not has_important
    has_findings = bool(
        has_important
        or ("recommended focus areas for review" in markdown.lower() and not has_low_noise_only)
        or (strict and has_low_noise_only)
        or (strict and _CI_GATE_LOW_SEVERITY_RE.search(markdown))
    )
    return has_findings or hard_fail, hard_fail


def compute_review_exit_code(review: dict | None, markdown: str | None, mode: str | None = None) -> int:
    """Map a review result to a CI exit code.

    0 = pass/clean/uncertain, 2 = actionable findings, 8 = hard fail.
    Uncertainty (no structured data and no markdown) always returns 0.
    """
    mode = mode or _ci_gate_mode()
    if mode == "off":
        return 0
    strict = mode == "strict"

    actionable = hard_fail = False
    if isinstance(review, dict) and review:
        actionable, hard_fail = _ci_gate_review_signals(review, strict)
    elif markdown:
        actionable, hard_fail = _ci_gate_markdown_signals(markdown, strict)
    # Neither source available -> uncertain -> fail safe to 0.

    if hard_fail:
        return 8
    if actionable:
        return 2
    return 0


# Tolerance for filesystem mtime granularity when deciding whether a gate
# artifact was written by the current run.
_CI_GATE_ARTIFACT_TOLERANCE_SECONDS = 1.0


def _load_review_gate_inputs(args, run_started_at: float | None = None) -> tuple[dict | None, str | None]:
    """Best-effort load of the structured review (--json-output) and markdown (--output).

    When ``run_started_at`` (``time.time()`` captured before the review ran) is
    given, artifacts whose mtime predates the run are treated as missing: a
    crashed earlier run can leave files at the same paths, and the gate must
    not judge this run by a previous review's output.
    """
    def _is_fresh(path: str) -> bool:
        if run_started_at is None:
            return True
        try:
            return os.path.getmtime(path) >= run_started_at - _CI_GATE_ARTIFACT_TOLERANCE_SECONDS
        except OSError:
            return False

    review = None
    json_path = getattr(args, "json_output", None)
    if json_path:
        if not _is_fresh(json_path):
            get_logger().info(
                f"CI gate: ignoring stale review JSON at {json_path} (mtime predates this run)")
        else:
            try:
                with open(json_path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict):
                    review = data
            except (OSError, ValueError) as e:
                get_logger().warning(f"CI gate: could not read review JSON at {json_path}: {e}")

    markdown = None
    output_path = getattr(args, "output", None)
    if output_path:
        if not _is_fresh(output_path):
            get_logger().info(
                f"CI gate: ignoring stale review markdown at {output_path} (mtime predates this run)")
        else:
            try:
                with open(output_path, encoding="utf-8") as fh:
                    markdown = fh.read()
            except OSError as e:
                get_logger().warning(f"CI gate: could not read review markdown at {output_path}: {e}")
    return review, markdown


def run_command(pr_url, command):
    # Preparing the command
    command_args = parse_command(command.lstrip('/'))
    args = set_parser().parse_args([f"--pr_url={pr_url}", *command_args])

    # Run the command. Feedback will appear in GitHub PR comments
    return run(args=args)


def run(inargs=None, args=None):
    parser = set_parser()
    if not args:
        args = parser.parse_args(inargs)
    diff_mode = getattr(args, "stdin", False) or getattr(args, "diff_file", None)
    if diff_mode and args.stdin and args.diff_file:
        parser.error("--stdin and --diff-file are mutually exclusive")
    _validate_output_options(parser, args, diff_mode)
    if args.command.lower() in DOCTOR_COMMANDS:
        # Preflight checks need neither a PR nor a diff; run them in the CLI settings
        # scope so environment overrides and config files apply as in a real run.
        with _cli_settings_scope():
            get_settings().set("CONFIG.CLI_MODE", True)
            return asyncio.run(run_doctor_checks())
    diff_content = None
    # Wall-clock start of this invocation; gate artifacts must be written after
    # this point or they are stale leftovers from a previous (possibly crashed)
    # run reusing the same --output/--json-output paths.
    run_started_at = time.time()
    if diff_mode:
        if args.diff_file:
            try:
                with open(args.diff_file, encoding="utf-8") as fh:
                    diff_content = fh.read()
            except OSError as e:
                parser.error(f"Could not read --diff-file '{args.diff_file}': {e}")
            except UnicodeDecodeError as e:
                parser.error(f"--diff-file '{args.diff_file}' is not valid UTF-8 text: {e}")
        else:
            diff_content = sys.stdin.read()
        if not diff_content.strip():
            parser.error("No diff content received (empty stdin/file)")
    elif not args.pr_url and not args.issue_url:
        parser.print_help()
        return

    with _cli_settings_scope():
        if diff_mode:
            get_settings().set("config.git_provider", "plain-diff")
            get_settings().set("plain_diff.content", diff_content)
            get_settings().set("plain_diff.output_path", getattr(args, "output", None))
            get_settings().set("plain_diff.json_output_path", getattr(args, "json_output", None))
            # Plain-diff mode's whole purpose is to emit the result to stdout/--output, so
            # force publishing on even if a config/env set publish_output=false.
            get_settings().set("config.publish_output", True)

        command = args.command.lower()
        settings = get_settings()
        get_settings().set("CONFIG.CLI_MODE", True)
        # Strip each candidate independently so a whitespace-only CLI value doesn't
        # short-circuit the PR_AGENT_CONFIG_BRANCH env fallback before precedence.
        cli_branch = (getattr(args, "config_branch", None) or "").strip()
        env_branch = (os.environ.get("PR_AGENT_CONFIG_BRANCH") or "").strip()
        get_settings().set("CONFIG.CONFIG_BRANCH", cli_branch or env_branch or None)
        get_settings().set("CONFIG.EXTRA_CONFIG_URL", getattr(args, "extra_config_url", None))
        async def inner():
            output_token = review_json_output_path.set(getattr(args, "json_output", None) if not diff_mode else None)
            try:
                return await run_inner()
            finally:
                review_json_output_path.reset(output_token)

        async def run_inner():
            # A CI artifact (see [artifacts]) reaches prompts from the environment or settings files,
            # the same way it does under the GitHub Action. Each asyncio.run gets a fresh task context.
            inject_artifact_context()
            init_run_details()
            # Read the verdict in the same task where the request installs its collector.
            if args.issue_url:
                result = await PRAgent().handle_request(args.issue_url, [command] + args.rest)
            else:
                target = args.pr_url or "local_diff"
                result = await PRAgent().handle_request(target, [command] + args.rest)
            if result is RequestOutcome.SKIPPED:
                # No tool ran, so there are no command callbacks or failures to drain.
                return True, False

            # litellm defers its success/failure callbacks onto the event loop, which
            # asyncio.run() below tears down the moment this coroutine returns. Give
            # them a chance to run first, or they are silently dropped.
            if litellm_callbacks_registered():
                get_logger().debug("Waiting for event queue to complete")
                await drain_litellm_callbacks(
                    get_settings().litellm.get("callback_timeout_seconds", DEFAULT_CALLBACK_TIMEOUT_SECONDS)
                )

            return result, command_failed()

        result, recorded_failure = asyncio.run(inner())
        if not result:
            parser.print_help()
        if settings.config.get("propagate_tool_errors", False) and (result is False or recorded_failure):
            if result is not False and recorded_failure:
                get_logger().warning("Tool reported success but recorded a failure; exiting with an error")
            return 1

        # CI severity gate (SHINO_REVIEW_CI_GATE=off|findings|strict, default off).
        # Runs only for review commands and never masks the tool-failure exit above.
        command_name = args.command.lower().lstrip("/")
        if command_name in _CI_GATE_REVIEW_COMMANDS:
            gate_mode = _ci_gate_mode()
            if gate_mode != "off":
                review_data, review_markdown = _load_review_gate_inputs(args, run_started_at)
                exit_code = compute_review_exit_code(review_data, review_markdown, gate_mode)
                if exit_code:
                    get_logger().info(f"CI review gate ({gate_mode}) exiting with code {exit_code}")
                return exit_code
        return 0


if __name__ == '__main__':
    raise SystemExit(run())
