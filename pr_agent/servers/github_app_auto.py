from pr_agent.agent.pr_agent import PRAgent, prepare_command
from pr_agent.agent.request_policy import RequestOutcome
from pr_agent.algo import (
    pr_pause_state,
    pr_processing,
    repo_review_config,
    review_run_store,
)
from pr_agent.algo.run_details import command_failed, init_run_details
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.servers.github_app_commands import _repo_pr_from_api_url
from pr_agent.servers.github_app_concurrency import _review_execution_slot
from pr_agent.servers.github_app_review_config import (
    _REVIEW_PUBLISH_ACTIONS,
    _apply_repo_review_overrides,
    _auto_command_check_run,
    _auto_effort_preset_args,
    _delta_review_base_sha,
    _expand_review_preset,
    _inject_review_preset_args,
    _is_review_publish_command,
    _pr_meta_from_body,
    _publish_auto_command_failure,
    _record_reviewed_head_sha,
    _repo_review_overrides,
    _restore_repo_review_overrides,
)


def _check_run_provider(api_url: str):
    """The provider whose check runs the automatic commands complete, or None when they publish none."""
    import pr_agent.servers.github_app as _ga
    if not _ga.get_settings().get("github.publish_as_check_run", False):
        return None
    try:
        provider = _ga.get_git_provider_with_context(pr_url=api_url)
    except Exception as e:
        _ga.get_logger().warning(f"Cannot open check runs for {api_url=}: {e}")
        return None
    return provider if callable(getattr(provider, "start_check_run", None)) else None


def _start_auto_command_check_run(provider, command) -> str | None:
    """Open the command's check run as in_progress: the first sign the pull request was picked up."""
    import pr_agent.servers.github_app as _ga
    action, name = _auto_command_check_run(command)
    if provider is None or name is None:
        return None
    try:
        if not provider.start_check_run(name, f"PR-Agent is running {action}"):
            return None
    except Exception as e:
        _ga.get_logger().warning(f"Failed to open the {name} check run: {e}")
        # Report no check run so the caller does not treat the command as
        # signalled — a later failure then still gets a visible notice.
        return None
    return name


def _finish_auto_command_check_run(provider, name: str | None, command, succeeded: bool) -> None:
    """Complete the command's check run when its tool did not, so it cannot stay in_progress."""
    import pr_agent.servers.github_app as _ga
    if provider is None or name is None:
        return
    action, _ = _auto_command_check_run(command)
    summary = f"PR-Agent ran {action}" if succeeded else f"PR-Agent could not finish {action}"
    try:
        provider.finish_check_run(name, "success" if succeeded else "failure", summary)
    except Exception as e:
        _ga.get_logger().warning(f"Failed to complete the {name} check run: {e}")


async def _perform_auto_commands_github(commands_conf: str, agent: PRAgent, body: dict, api_url: str,
                                        log_context: dict):
    import pr_agent.servers.github_app as _ga
    # Repo-level .shino-review.json (Greptile-style): loaded once per event.
    # reviewDrafts overrides feedback_on_draft_pr when present; prFilters /
    # autoReview gate AUTO-triggered commands only — manual /review always runs.
    repo_cfg = _ga._load_repo_review_config(api_url, body)
    review_drafts = (repo_cfg.get("reviewDrafts")
                     if repo_cfg.get("reviewDrafts") is not None
                     else _ga.get_settings().github_app.feedback_on_draft_pr)
    if commands_conf == "pr_commands" and body.get("action") == "ready_for_review" and review_drafts:
        _ga.get_logger().info(f"Skipping draft-ready commands because draft feedback is enabled: {api_url}")
        return
    is_draft = body.get("pull_request", {}).get("draft", True)
    if is_draft and not review_drafts:
        _ga.get_logger().info(f"Skipping draft PR {api_url=}")
        return
    if repo_cfg:
        pr_meta = _pr_meta_from_body(body)
        # allowOnlyFolders needs the changed-file list, which webhook payloads
        # don't carry — fetch it only when the repo actually configured the
        # filter, and fail open on any error (empty list => filter passes).
        filters = repo_cfg.get("prFilters") or {}
        if filters.get("allowOnlyFolders"):
            try:
                folder_provider = _ga.get_git_provider_with_context(pr_url=api_url)
                pr_meta["changed_files"] = folder_provider.get_pr_file_names()
            except Exception as e:
                _ga.get_logger().warning(
                    f"allowOnlyFolders file fetch failed for {api_url=}: {e}")
        allowed, reason = repo_review_config.should_review_pr(repo_cfg, pr_meta)
        if not allowed:
            _ga.get_logger().info(f"Repo review config skipping auto commands for {api_url=}: {reason}")
            return
    # oncePerPr (Greptile-style): auto commands run at most once per PR. A
    # prior successful review-family run for this repo+PR skips them; manual
    # /review comments never reach this path. cfg.get is defensive — the key
    # is new and older .shino-review.json files / sanitizers may lack it.
    if repo_cfg.get("oncePerPr"):
        repo_slug, pr_num = _repo_pr_from_api_url(api_url)
        prior_run = review_run_store.latest_run_for_pr(
            repo_slug, pr_num, outcome="success",
            commands=_REVIEW_PUBLISH_ACTIONS)
        if prior_run is not None:
            _ga.get_logger().info(
                f"oncePerPr: already reviewed at {prior_run.get('ts')}, "
                f"skipping auto commands for {api_url=}")
            return
    # /pause|/ignore (CodeRabbit parity): a paused PR skips AUTO commands
    # only — manual /review comments never reach this function.
    pause_repo, pause_pr = _repo_pr_from_api_url(api_url)
    if (pause_repo and pause_pr is not None
            and pr_pause_state.is_paused(pause_repo, pause_pr)):
        _ga.get_logger().info(
            f"Auto reviews paused for {pause_repo}#{pause_pr}; "
            f"skipping auto commands for {api_url=}")
        return
    if commands_conf in ("pr_commands", "review_commands") and _ga.get_settings().config.disable_auto_feedback:
        # auto commands for PR/review, and auto feedback is disabled
        _ga.get_logger().info(f"Auto feedback is disabled, skipping auto commands for PR {api_url=}")
        return
    if not _ga.should_process_pr_logic(body): # Here we already updated the configuration with the repo settings
        return {}
    commands = (
        _ga.get_pr_commands("github_app")
        if commands_conf == "pr_commands"
        else normalize_setting_list(_ga.get_settings().get(f"github_app.{commands_conf}"))
    )
    if not commands:
        _ga.get_logger().info(f"No {commands_conf} configured, skipping auto commands")
        return
    # Mark this request as automation-triggered for the duration of the auto
    # commands only, then restore the previous value so the flag cannot leak
    # into a later manual command handled by this process.
    previous_is_auto_command = _ga.get_settings().get("config.is_auto_command", False)
    _ga.get_settings().set("config.is_auto_command", True)
    # .shino-review.json strictness/statusCheck map to pr_reviewer overrides
    # for this run only; the request-scoped settings are restored in `finally` below.
    override_previous = _apply_repo_review_overrides(
        _repo_review_overrides(repo_cfg))
    provider = _ga._check_run_provider(api_url)
    try:
        command_provider = _ga.get_git_provider_with_context(pr_url=api_url)
    except Exception as e:
        _ga.get_logger().warning(f"Cannot access the GitHub provider for cache reset, {api_url=}: {e}")
        command_provider = None
    succeeded = True
    unreported_failures = []
    # Delta review (opt-in): on a push retrigger, scope /review to files changed
    # since the last published review's head SHA. "" keeps the full-diff path.
    delta_base_sha = (_delta_review_base_sha(api_url, command_provider)
                      if commands_conf == "push_commands" else "")
    # autoEffort preset args for plain /review commands in this batch; ""
    # args means defaults apply (feature off or "standard" size).
    auto_effort_args = _auto_effort_preset_args(command_provider, repo_cfg)
    try:
        for command in commands:
            check_run = None
            command_succeeded = True
            is_review_publish = _is_review_publish_command(command)
            try:
                reset_diff_cache = getattr(command_provider, "reset_diff_cache_for_command", None)
                if callable(reset_diff_cache):
                    reset_diff_cache()
                # autoEffort applies to auto-triggered plain /review too; the
                # size lookup runs once per event, not once per command.
                new_command = prepare_command(_expand_review_preset(
                    _inject_review_preset_args(command, auto_effort_args)))
                _ga.get_logger().info(f"{commands_conf}. Performing auto command '{new_command}', for {api_url=}")
                def notify_start(new_command=new_command):
                    nonlocal check_run
                    check_run = _start_auto_command_check_run(provider, new_command)
                # Install a fresh collector so `command_failed()` below cannot read a verdict left
                # behind by the previous command; the tool replaces it with its own on entry.
                init_run_details()
                # The delta scope is request- and command-scoped: only review commands
                # consume it, and it is cleared immediately afterwards so it cannot leak
                # into a later manual command handled by this process.
                pr_processing.set_delta_review_since(
                    delta_base_sha if (delta_base_sha and is_review_publish) else None)
                try:
                    async with _review_execution_slot(api_url):
                        result = await agent.handle_request(api_url, new_command, notify=notify_start)
                finally:
                    pr_processing.set_delta_review_since(None)
                if result is RequestOutcome.SKIPPED:
                    return RequestOutcome.SKIPPED
                if result is False:
                    command_succeeded = False
                elif command_failed():
                    # `propagate_tool_errors` is false by default, so a tool that failed internally
                    # still returns normally. Reporting that as success would put a green tick on a
                    # pull request that never got its review.
                    _ga.get_logger().warning(f"Command '{command}' reported success but recorded a failure")
                    command_succeeded = False
            except Exception as e:
                command_succeeded = False
                _ga.get_logger().error(f"Failed to perform command {command}: {e}")
            _finish_auto_command_check_run(provider, check_run, command, command_succeeded)
            if command_succeeded and is_review_publish:
                # Advance the delta watermark only after the review published.
                _record_reviewed_head_sha(api_url, command_provider)
            # A command that failed before its check run opened (or while check
            # runs are disabled) leaves no PR-visible signal; collect those so a
            # single failure comment can cover them after the loop.
            if not command_succeeded and check_run is None:
                unreported_failures.append(command)
            succeeded = succeeded and command_succeeded
        if unreported_failures:
            _publish_auto_command_failure(command_provider, unreported_failures, api_url=api_url)
        return succeeded
    finally:
        _restore_repo_review_overrides(override_previous)
        _ga.get_settings().set("config.is_auto_command", previous_is_auto_command)
