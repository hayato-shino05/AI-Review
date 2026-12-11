from typing import Any

from pr_agent.agent.pr_agent import PRAgent
from pr_agent.agent.request_policy import RequestOutcome
from pr_agent.algo import review_run_store
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.git_providers.utils import apply_repo_settings
from pr_agent.identity_providers.identity_provider import Eligibility
from pr_agent.servers.github_app_auto import _perform_auto_commands_github
from pr_agent.servers.github_app_commands import (
    _handle_info_command,
    _handle_learning_command,
    _handle_state_command,
)
from pr_agent.servers.github_app_concurrency import _review_execution_slot
from pr_agent.servers.github_app_review_config import (
    _REVIEW_PUBLISH_ACTIONS,
    _apply_repo_review_overrides,
    _auto_effort_preset_args,
    _command_action,
    _expand_full_review_command,
    _expand_review_preset,
    _inject_review_preset_args,
    _is_review_publish_command,
    _record_reviewed_head_sha,
    _repo_review_overrides,
    _restore_repo_review_overrides,
    _route_failure_notice,
)
from pr_agent.servers.github_common import (
    _normalise_setting_list,
    _reformat_quote_ask_command,
)
from pr_agent.servers.github_common import handle_line_comments as handle_line_comments
from pr_agent.servers.github_common import matches_review_state as matches_review_state
from pr_agent.servers.review_upgrade import apply_review_upgrade, repo_slug_from_url
from pr_agent.servers.utils import is_ask_command_comment, push_trigger_slot


async def handle_comments_on_pr(body: dict[str, Any],
                                event: str,
                                sender: str,
                                sender_id: str,
                                action: str,
                                log_context: dict[str, Any],
                                agent: PRAgent):
    import pr_agent.servers.github_app as _ga
    if "comment" not in body:
        return {}
    comment_body = body.get("comment", {}).get("body")
    pr_title = body.get("issue", {}).get("title", "")
    pr_body = body.get("issue", {}).get("body", "")
    # Repo slug scopes learned invariants to this repository's memory store;
    # the webhook payload carries it even before api_url is resolved below.
    repo_hint = repo_slug_from_url(
        (body.get("comment") or {}).get("pull_request_url")
        or ((body.get("issue") or {}).get("pull_request") or {}).get("url")
        or ""
    )
    if comment_body and isinstance(comment_body, str):
        orig_body = comment_body
        comment_body = _ga.preprocess_bot_comment(
            comment_body, pr_title=pr_title, pr_body=pr_body, repo=repo_hint
        )
        if comment_body != orig_body:
            _ga.get_logger().info(f"Smart preprocessor translated: {orig_body!r} -> {comment_body!r}")
    if comment_body and isinstance(comment_body, str) and not comment_body.lstrip().startswith("/"):
        reformatted = _reformat_quote_ask_command(comment_body) if '/ask' in comment_body else None
        if reformatted is not None:
            comment_body = reformatted
            _ga.get_logger().info(f"Reformatting comment_body so command is at the beginning: {comment_body}")
        else:
            _ga.get_logger().info("Ignoring comment not starting with /")
            return {}
    disable_eyes = False
    if "issue" in body and "pull_request" in body["issue"] and "url" in body["issue"]["pull_request"]:
        api_url = body["issue"]["pull_request"]["url"]
    elif "comment" in body and "pull_request_url" in body["comment"]:
        api_url = body["comment"]["pull_request_url"]
        try:
            if (is_ask_command_comment(comment_body) and
                    'subject_type' in body["comment"] and body["comment"]["subject_type"] == "line"):
                # comment on a code line in the "files changed" tab
                comment_body = handle_line_comments(body, comment_body)
                disable_eyes = True
        except Exception as e:
            _ga.get_logger().error("Failed to get log context", artifact={'error': e})
    else:
        return {}
    log_context["api_url"] = api_url
    comment_id = body.get("comment", {}).get("id")
    provider = _ga.get_git_provider_with_context(pr_url=api_url)
    if isinstance(sender, str) and sender and hasattr(provider, "set_command_actor"):
        provider.set_command_actor(sender)
    with _ga.get_logger().contextualize(**log_context):
        if _ga.get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
            _ga.get_logger().info(f"Processing comment on PR {api_url=}, comment_body={comment_body}")
            # /remember and /fp are local learnings commands — they never
            # reach the agent (an unknown command there would record a
            # failure run). Returns None for every other comment.
            if _handle_learning_command(body, api_url, comment_body, provider) is not None:
                return True
            # /checks and /labels are local deterministic info commands —
            # same interception pattern; they never reach the agent.
            if _handle_info_command(body, api_url, comment_body, provider) is not None:
                return True
            # /pause|/ignore|/resume|/rate*|/limits|/quota|/repo-config|/resolve —
            # local deterministic commands (CodeRabbit parity); same
            # interception pattern, never reach the agent.
            if _handle_state_command(body, api_url, comment_body, provider) is not None:
                return True
            # /review full (and /full) forces a full-diff review for this run —
            # the keyword is stripped before argv parsing (manual comments
            # never delta-scope anyway; see below).
            comment_body, full_review = _expand_full_review_command(comment_body)
            # /review deep|fast presets become --pr_reviewer.* args; repo
            # strictness/statusCheck apply per-run. Manual commands always run
            # — repo prFilters/autoReview gate auto triggers only.
            is_review_cmd = _command_action(comment_body) in _REVIEW_PUBLISH_ACTIONS
            repo_cfg = _ga._load_repo_review_config(api_url) if is_review_cmd else {}
            # autoEffort (Qodo smart_router lite): a plain /review picks the
            # preset by PR size; an explicit deep|fast always wins because the
            # injector leaves preset commands untouched.
            auto_effort_args = (_auto_effort_preset_args(provider, repo_cfg)
                                if is_review_cmd else [])
            request_arg = _expand_review_preset(
                _inject_review_preset_args(comment_body, auto_effort_args))
            override_previous = (_apply_repo_review_overrides(
                _repo_review_overrides(repo_cfg))
                if is_review_cmd else {})
            # /review full: the keyword is stripped above; no delta bypass is
            # needed here. Delta scoping is request-scoped (pr_processing's
            # ContextVar) and is only ever installed for push-triggered auto
            # commands — a manual comment already reviews the full diff.
            # Toggling the shared github_app.delta_review_enabled setting for
            # this request would race with concurrent /review full commands
            # and auto reviews and could leave the flag stuck off.
            async with _review_execution_slot(api_url):
                try:
                    succeeded = await agent.handle_request(
                        api_url, request_arg,
                        notify=lambda: provider.add_eyes_reaction(comment_id, disable_eyes=disable_eyes),
                        # Preserve compatibility mode while exposing failures to outcome reactions.
                        propagate_tool_errors=True)
                finally:
                    _restore_repo_review_overrides(override_previous)
            # Optional, and disabled by default: tell the author how the command ended without
            # adding another comment to the thread.
            if succeeded is RequestOutcome.SKIPPED:
                return RequestOutcome.SKIPPED
            provider.react_to_outcome(comment_id, bool(succeeded))
            if succeeded is False:
                # The 👎 reaction is the per-event signal; only the throttled
                # aggregate notice (3+ consecutive review failures) earns a
                # comment here, so manual retriggers cannot spam the thread.
                _route_failure_notice(api_url, provider, None)
            elif succeeded and _is_review_publish_command(comment_body):
                # Manual /review publishes advance the delta watermark too, so a
                # later synchronize only diffs commits pushed after this head.
                _record_reviewed_head_sha(api_url, provider)
            return succeeded
        else:
            _ga.get_logger().info(f"User {sender=} is not eligible to process comment on PR {api_url=}")

async def handle_new_pr_opened(body: dict[str, Any],
                               event: str,
                               sender: str,
                               sender_id: str,
                               action: str,
                               log_context: dict[str, Any],
                               agent: PRAgent):
    import pr_agent.servers.github_app as _ga

    pull_request, api_url = _check_pull_request_event(action, body, log_context)
    if not (pull_request and api_url):
        _ga.get_logger().info(f"Invalid PR event: {action=} {api_url=}")
        return {}
    pr_title = pull_request.get("title", "")
    pr_body = pull_request.get("body", "")
    repo_slug = (body.get("repository") or {}).get("full_name") or repo_slug_from_url(api_url)
    apply_review_upgrade(pr_title=pr_title, pr_body=pr_body, repo=repo_slug)
    if action in normalize_setting_list(_ga.get_settings().github_app.handle_pr_actions, split_commas=True):
        # logic to ignore PRs with specific titles (e.g. "[Auto] ...")
        apply_repo_settings(api_url)
        if _ga.get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
            return await _perform_auto_commands_github("pr_commands", agent, body, api_url, log_context)
        else:
            _ga.get_logger().info(f"User {sender=} is not eligible to process PR {api_url=}")


async def handle_pull_request_review_submitted(body: dict[str, Any],
                                               event: str,
                                               sender: str,
                                               sender_id: str,
                                               sender_type: str,
                                               action: str,
                                               log_context: dict[str, Any],
                                               agent: PRAgent):
    import pr_agent.servers.github_app as _ga
    pull_request, api_url = _check_pull_request_event(action, body, log_context)
    if not (pull_request and api_url):
        _ga.get_logger().info(f"Invalid PR review event: {action=} {api_url=}")
        return {}
    if sender_type == "Bot":
        _ga.get_logger().info(f"Skipping pull_request_review from bot sender: {sender=}")
        return {}

    apply_repo_settings(api_url)
    # Mirror the other auto-command entry points: without this the
    # review_commands path skips apply_review_upgrade entirely, so elite
    # instructions AND learned invariants never reach the prompt.
    pr_title = pull_request.get("title", "")
    pr_body = pull_request.get("body", "")
    repo_slug = (body.get("repository") or {}).get("full_name") or repo_slug_from_url(api_url)
    apply_review_upgrade(pr_title=pr_title, pr_body=pr_body, repo=repo_slug)
    review = body.get("review", {})
    review_state = review.get("state", "") if isinstance(review, dict) else ""
    review_author_type = ""
    if isinstance(review, dict):
        review_author = review.get("user", {})
        if isinstance(review_author, dict):
            review_author_type = str(review_author.get("type", "")).strip().lower()
    review_author_types = {
        str(author_type).strip().lower()
        for author_type in _normalise_setting_list(
            _ga.get_settings().get("GITHUB_APP.REVIEW_AUTHOR_TYPES", ["User"])
        )
        if str(author_type).strip()
    }
    if review_author_type not in review_author_types:
        _ga.get_logger().info(
            f"Skipping review submission from {review_author_type=}: author type is not configured"
        )
        return {}
    if not matches_review_state(
        review_state, _ga.get_settings().get("GITHUB_APP.REVIEW_STATES", ["changes_requested"])
    ):
        _ga.get_logger().info(f"Skipping review submission with {review_state=}: state is not configured")
        return {}

    if _ga.get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
        return await _perform_auto_commands_github("review_commands", agent, body, api_url, log_context)
    else:
        _ga.get_logger().info(f"User {sender=} is not eligible to process review on PR {api_url=}")


async def handle_push_trigger_for_new_commits(body: dict[str, Any],
                        event: str,
                        sender: str,
                        sender_id: str,
                        action: str,
                        log_context: dict[str, Any],
                        agent: PRAgent):
    import pr_agent.servers.github_app as _ga
    pull_request, api_url = _check_pull_request_event(action, body, log_context)
    if not (pull_request and api_url):
        return {}
    pr_title = pull_request.get("title", "")
    pr_body = pull_request.get("body", "")
    repo_slug = (body.get("repository") or {}).get("full_name") or repo_slug_from_url(api_url)
    apply_review_upgrade(pr_title=pr_title, pr_body=pr_body, repo=repo_slug)

    # we need to apply the repo settings to get the correct settings for the PR.
    # This is quite expensive - a call to the git provider is made for each PR event.
    apply_repo_settings(api_url)
    if not _ga.get_settings().github_app.handle_push_trigger:
        return {}

    # TODO: do we still want to get the list of commits to filter bot/merge commits?
    before_sha = body.get("before")
    after_sha = body.get("after")
    merge_commit_sha = pull_request.get("merge_commit_sha")
    if before_sha == after_sha:
        return {}
    if _ga.get_settings().github_app.push_trigger_ignore_merge_commits and after_sha == merge_commit_sha:
        return {}

    async with push_trigger_slot(
        api_url,
        allow_backlog=_ga.get_settings().github_app.push_trigger_pending_tasks_backlog,
        ttl=_ga.get_settings().github_app.push_trigger_pending_tasks_ttl,
    ) as proceed:
        if not proceed:
            return {}
        if _ga.get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
            _ga.get_logger().info(f"Performing incremental review for {api_url=} because of {event=} and {action=}")
            return await _perform_auto_commands_github("push_commands", agent, body, api_url, log_context)


def handle_closed_pr(body, event, action, log_context):
    import pr_agent.servers.github_app as _ga
    pull_request = body.get("pull_request", {}) or {}
    is_merged = bool(pull_request.get("merged", False))
    api_url = pull_request.get("url", "")
    # Append-only closure record: the dashboard derives merge/close analytics
    # (and future per-finding resolution joins) from these __close__ lines.
    # Fail-open inside record_pr_closure — analytics must never break dispatch.
    repo, pr = review_run_store.parse_repo_pr(api_url)
    if repo and pr is not None:
        try:
            review_run_store.record_pr_closure(repo, pr, merged=is_merged)
        except Exception as e:
            _ga.get_logger().warning(
                f"PR closure record failed for {api_url=}: {type(e).__name__}: {e}")
    if not is_merged:
        return
    if not _ga.get_settings().get("CONFIG.ANALYTICS_FOLDER", ""):
        return
    pr_statistics = _ga.get_git_provider()(pr_url=api_url).calc_pr_statistics(pull_request)
    log_context["api_url"] = api_url
    _ga.get_logger().info("PR-Agent statistics for closed PR", analytics=True, pr_statistics=pr_statistics, **log_context)



def _check_pull_request_event(action: str, body: dict, log_context: dict) -> tuple[dict[str, Any], str]:
    invalid_result = {}, ""
    pull_request = body.get("pull_request")
    if not pull_request:
        return invalid_result
    api_url = pull_request.get("url")
    if not api_url:
        return invalid_result
    log_context["api_url"] = api_url
    if pull_request.get("state") != "open":
        return invalid_result
    if (action in ("review_requested", "synchronize")
            and pull_request.get("created_at") == pull_request.get("updated_at")):
        # avoid double reviews when opening a PR for the first time
        return invalid_result
    return pull_request, api_url
