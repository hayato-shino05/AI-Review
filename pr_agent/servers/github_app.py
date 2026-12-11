import copy
import hmac
import os
import time
import uuid
from typing import Any

import uvicorn
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from starlette.background import BackgroundTasks
from starlette.middleware import Middleware
from starlette.responses import RedirectResponse
from starlette_context import context
from starlette_context.middleware import RawContextMiddleware

from pr_agent.agent.pr_agent import PRAgent
from pr_agent.agent.request_policy import RequestOutcome

# Re-exported for tests and callers that patch or read these through the
# ``github_app`` namespace (child modules do the same lookup at call time).
from pr_agent.algo import ci_feedback as ci_feedback
from pr_agent.algo import circuit_state as circuit_state
from pr_agent.algo import label_suggester as label_suggester
from pr_agent.algo import pr_pause_state as pr_pause_state
from pr_agent.algo import pr_processing as pr_processing
from pr_agent.algo import repo_review_config as repo_review_config
from pr_agent.algo import review_run_store as review_run_store
from pr_agent.algo.repo_memory import repo_memory_root as repo_memory_root
from pr_agent.algo.run_details import command_failed, init_run_details
from pr_agent.algo.setting_utils import normalize_setting_list as normalize_setting_list
from pr_agent.config_loader import get_settings, global_settings
from pr_agent.git_providers import get_git_provider as get_git_provider
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.git_providers.utils import apply_repo_settings as apply_repo_settings
from pr_agent.identity_providers import get_identity_provider as get_identity_provider
from pr_agent.identity_providers.identity_provider import Eligibility as Eligibility
from pr_agent.log import LoggingFormat, get_logger, setup_logger
from pr_agent.servers.github_common import (
    _normalise_setting_list as _normalise_setting_list,
)
from pr_agent.servers.github_common import (
    _reformat_quote_ask_command as _reformat_quote_ask_command,
)
from pr_agent.servers.github_common import handle_line_comments as handle_line_comments
from pr_agent.servers.github_common import matches_review_state as matches_review_state
from pr_agent.servers.request_body_limit import create_server_app
from pr_agent.servers.review_upgrade import apply_review_upgrade as apply_review_upgrade
from pr_agent.servers.review_upgrade import (
    preprocess_bot_comment as preprocess_bot_comment,
)
from pr_agent.servers.review_upgrade import repo_slug_from_url as repo_slug_from_url
from pr_agent.servers.utils import (
    DefaultDictWithTimeout,
    push_trigger_slot,
    shared_should_process_pr_logic,
    verify_signature,
    webhook_rate_limit,
)
from pr_agent.servers.utils import (
    get_pr_commands as get_pr_commands,
)
from pr_agent.servers.utils import (
    is_ask_command_comment as is_ask_command_comment,
)
from pr_agent.telemetry.prometheus import (
    attach_metrics_endpoint,
    prometheus_metrics_enabled,
)

setup_logger(fmt=LoggingFormat.JSON, level=get_settings().get("CONFIG.LOG_LEVEL", "DEBUG"))
base_path = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
build_number_path = os.path.join(base_path, "build_number.txt")
if os.path.exists(build_number_path):
    with open(build_number_path) as f:
        build_number = f.read().strip()
else:
    build_number = "unknown"
router = APIRouter()
_WEBHOOK_DELIVERY_TTL = get_settings().github_app.push_trigger_pending_tasks_ttl
_completed_webhook_deliveries = DefaultDictWithTimeout(
    float,
    ttl=_WEBHOOK_DELIVERY_TTL,
    update_key_time_on_get=False,
)

# Per-PR serialization for review-triggering events. push_trigger_slot only
# covers `synchronize`; opened/reopened/ready_for_review, `/review` comments
# and submitted reviews had no lock, so two overlapping reviews of the same
# PR raced on state-marker read-modify-write and inline-comment dedup
# (last-writer-wins could resurrect resolved findings or duplicate comments).
#
# Entries are reference-counted and removed once no coroutine holds or waits
# on them, so the registry cannot grow without bound or deadlock.
#
# Coalescing: while one dispatch is active for a PR, additional triggers do
# NOT queue their own full dispatch — they only record their payload as
# `latest`. When the active dispatch finishes, at most one rerun executes,
# using the newest recorded payload. N rapid retriggers therefore cost at
# most one extra review instead of N, matching how users expect repeated
# /review commands to behave.
_pr_review_locks: dict[str, dict[str, Any]] = {}
_PR_REVIEW_LOCK_MAX = 512
_QUEUED = object()  # sentinel: request folded into a pending rerun

_DEFAULT_MAX_CONCURRENT_REVIEWS = 3
_review_gate: dict[str, Any] = {"active": 0, "waiting": 0, "cond": None}
_retrigger_auth_warned = False
_installations_cache: dict | None = None


# ---------------------------------------------------------------------------
# Split modules (R1.7). Mutable state stays HERE (single object); the child
# modules read it through this module's namespace at call time, so tests that
# patch ``github_app.<name>`` and dashboard.py's reads observe the same values.
# ---------------------------------------------------------------------------
from pr_agent.servers.github_app_auto import (
    _check_run_provider as _check_run_provider,
)
from pr_agent.servers.github_app_auto import (
    _perform_auto_commands_github as _perform_auto_commands_github,
)
from pr_agent.servers.github_app_commands import (
    LEARNING_COMMAND_TEXT_MAX as LEARNING_COMMAND_TEXT_MAX,
)
from pr_agent.servers.github_app_commands import (
    _handle_info_command as _handle_info_command,
)
from pr_agent.servers.github_app_commands import (
    _handle_learning_command as _handle_learning_command,
)
from pr_agent.servers.github_app_commands import (
    _handle_state_command as _handle_state_command,
)
from pr_agent.servers.github_app_commands import (
    _repo_config_file as _repo_config_file,
)
from pr_agent.servers.github_app_commands import (
    _repo_pr_from_api_url as _repo_pr_from_api_url,
)
from pr_agent.servers.github_app_concurrency import (
    _dispatch_coalesced as _dispatch_coalesced,
)
from pr_agent.servers.github_app_concurrency import (
    _get_review_gate_cond as _get_review_gate_cond,
)
from pr_agent.servers.github_app_concurrency import (
    _pr_lock_key as _pr_lock_key,
)
from pr_agent.servers.github_app_concurrency import (
    _review_concurrency_limit as _review_concurrency_limit,
)
from pr_agent.servers.github_app_concurrency import (
    _review_execution_slot as _review_execution_slot,
)
from pr_agent.servers.github_app_handlers import (
    handle_closed_pr as handle_closed_pr,
)
from pr_agent.servers.github_app_handlers import (
    handle_comments_on_pr as handle_comments_on_pr,
)
from pr_agent.servers.github_app_handlers import (
    handle_new_pr_opened as handle_new_pr_opened,
)
from pr_agent.servers.github_app_handlers import (
    handle_pull_request_review_submitted as handle_pull_request_review_submitted,
)
from pr_agent.servers.github_app_handlers import (
    handle_push_trigger_for_new_commits as handle_push_trigger_for_new_commits,
)
from pr_agent.servers.github_app_learnings import (
    _capture_repo_learning as _capture_repo_learning,
)
from pr_agent.servers.github_app_learnings import (
    _poll_reaction_learnings as _poll_reaction_learnings,
)
from pr_agent.servers.github_app_retrigger import (
    _REPO_SLUG_RE as _REPO_SLUG_RE,
)
from pr_agent.servers.github_app_retrigger import (
    _load_installations as _load_installations,
)
from pr_agent.servers.github_app_retrigger import (
    _record_installation as _record_installation,
)
from pr_agent.servers.github_app_retrigger import (
    _resolve_retrigger_installation_id as _resolve_retrigger_installation_id,
)
from pr_agent.servers.github_app_retrigger import (
    _retrigger_repo_allowed as _retrigger_repo_allowed,
)
from pr_agent.servers.github_app_retrigger import (
    _retrigger_token as _retrigger_token,
)
from pr_agent.servers.github_app_review_config import (
    _apply_repo_review_overrides as _apply_repo_review_overrides,
)
from pr_agent.servers.github_app_review_config import (
    _auto_effort_preset_args as _auto_effort_preset_args,
)
from pr_agent.servers.github_app_review_config import (
    _command_action as _command_action,
)
from pr_agent.servers.github_app_review_config import (
    _delta_review_base_sha as _delta_review_base_sha,
)
from pr_agent.servers.github_app_review_config import (
    _expand_full_review_command as _expand_full_review_command,
)
from pr_agent.servers.github_app_review_config import (
    _expand_review_preset as _expand_review_preset,
)
from pr_agent.servers.github_app_review_config import (
    _explicit_review_preset as _explicit_review_preset,
)
from pr_agent.servers.github_app_review_config import (
    _inject_review_preset_args as _inject_review_preset_args,
)
from pr_agent.servers.github_app_review_config import (
    _is_review_publish_command as _is_review_publish_command,
)
from pr_agent.servers.github_app_review_config import (
    _load_repo_review_config as _load_repo_review_config,
)
from pr_agent.servers.github_app_review_config import (
    _pr_size_for_auto_effort as _pr_size_for_auto_effort,
)
from pr_agent.servers.github_app_review_config import (
    _publish_auto_command_failure as _publish_auto_command_failure,
)
from pr_agent.servers.github_app_review_config import (
    _publish_retrigger_failure as _publish_retrigger_failure,
)
from pr_agent.servers.github_app_review_config import (
    _record_reviewed_head_sha as _record_reviewed_head_sha,
)
from pr_agent.servers.github_app_review_config import (
    _repo_review_overrides as _repo_review_overrides,
)
from pr_agent.servers.github_app_review_config import (
    _restore_repo_review_overrides as _restore_repo_review_overrides,
)
from pr_agent.servers.github_app_review_config import (
    _route_failure_notice as _route_failure_notice,
)


@router.post("/api/v1/github_webhooks", dependencies=[Depends(webhook_rate_limit)])
async def handle_github_webhooks(background_tasks: BackgroundTasks, request: Request, response: Response):
    """
    Receives and processes incoming GitHub webhook requests.
    Verifies the request signature, parses the request body, and passes it to the handle_request function for further
    processing.
    """
    get_logger().debug("Received a GitHub webhook")

    body = await get_body(request)

    installation_id = body.get("installation", {}).get("id")
    _record_installation(body.get("repository", {}).get("full_name", ""), installation_id)
    context["installation_id"] = installation_id
    context["settings"] = copy.deepcopy(global_settings)
    context["git_provider"] = {}
    background_tasks.add_task(
        handle_request,
        body,
        event=request.headers.get("X-GitHub-Event", None),
        delivery_id=request.headers.get("X-GitHub-Delivery", None),
    )
    return {}


@router.post("/api/v1/marketplace_webhooks", dependencies=[Depends(webhook_rate_limit)])
async def handle_marketplace_webhooks(request: Request, response: Response):
    # Marketplace webhooks do not carry the same x-hub-signature-256 header as
    # PR webhooks, so they bypass the signature check in get_body. The handler
    # is intentionally a no-op aside from logging: it never publishes comments,
    # mutates PR state, or triggers AI calls, so a forged request can only
    # poison logs.
    try:
        # Parse the JSON body so a malformed payload returns HTTP 400, but the
        # handler is a no-op aside from logging - assign to _ to satisfy Ruff
        # F841 (unused-local) without losing the validation side effect.
        _ = await request.json()
    except Exception as e:
        get_logger().error("Error parsing marketplace request body", artifact={"error": e})
        raise HTTPException(status_code=400, detail="Error parsing request body") from e
    get_logger().info("Marketplace request body received")


async def get_body(request):
    try:
        body_bytes = await request.body()
    except Exception as e:
        get_logger().error("Error reading request body", artifact={"error": e})
        raise HTTPException(status_code=400, detail="Error reading request body") from e
    webhook_secret = getattr(get_settings().github, 'webhook_secret', None)
    if not webhook_secret:
        # Refuse unauthenticated webhooks. Silently accepting requests when
        # the secret is not configured used to allow any internet caller to
        # trigger expensive AI commands against arbitrary PRs.
        get_logger().error("Rejecting GitHub webhook: GITHUB.WEBHOOK_SECRET is not configured")
        raise HTTPException(status_code=403, detail="Webhook secret not configured")
    signature_header = request.headers.get('x-hub-signature-256', None)
    verify_signature(body_bytes, webhook_secret, signature_header)
    try:
        body = await request.json()
    except Exception as e:
        get_logger().error("Error parsing request body", artifact={"error": e})
        raise HTTPException(status_code=400, detail="Error parsing request body") from e
    return body


def get_log_context(body, event, action, build_number):
    sender = ""
    sender_id = ""
    sender_type = ""
    try:
        sender = body.get("sender", {}).get("login")
        sender_id = body.get("sender", {}).get("id")
        sender_type = body.get("sender", {}).get("type")
        repo = body.get("repository", {}).get("full_name", "")
        git_org = body.get("organization", {}).get("login", "")
        installation_id = body.get("installation", {}).get("id", "")
        app_name = get_settings().get("CONFIG.APP_NAME", "Unknown")
        log_context = {"action": action, "event": event, "sender": sender, "server_type": "github_app",
                       "request_id": uuid.uuid4().hex, "build_number": build_number, "app_name": app_name,
                        "repo": repo, "git_org": git_org, "installation_id": installation_id}
    except Exception as e:
        get_logger().error("Failed to get log context", artifact={'error': e})
        log_context = {}
    return log_context, sender, sender_id, sender_type


def is_bot_user(sender, sender_type):
    try:
        # logic to ignore PRs opened by bot
        ignore_bot_pr = get_settings().get("GITHUB_APP.IGNORE_BOT_PR", None)
        if ignore_bot_pr is None:
            ignore_bot_pr = get_settings().get("GITHUB.IGNORE_BOT_PR", False)
        if ignore_bot_pr and sender_type == "Bot":
            if 'pr-agent' not in sender:
                get_logger().info(f"Ignoring PR from '{sender=}' because it is a bot")
            return True
    except Exception as e:
        get_logger().error(f"Failed 'is_bot_user' logic: {e}")
    return False


def should_process_pr_logic(body) -> bool:
    return shared_should_process_pr_logic(body, provider="github")


async def _dispatch_request(body: dict[str, Any], event: str, action: str):
    """Return False when a command fails, preserving ignored events as completed work."""
    agent = PRAgent()
    log_context, sender, sender_id, sender_type = get_log_context(body, event, action, build_number)

    # logic to ignore PRs opened by bot, PRs with specific titles, labels, source branches, or target branches
    if is_bot_user(sender, sender_type) and 'check_run' not in body:
        get_logger().debug("Request ignored: bot user detected")
        return {}
    if action != 'created' and 'check_run' not in body:
        if not should_process_pr_logic(body):
            get_logger().debug("Request ignored: PR logic filtering")
            return {}

    if 'check_run' in body:  # handle failed checks
        pass
    # handle submitted pull request reviews
    elif event == 'pull_request_review' and action == 'submitted':
        get_logger().debug('Request body', artifact=body, event=event)
        return await handle_pull_request_review_submitted(
            body, event, sender, sender_id, sender_type, action, log_context, agent
        )
    # handle comments on PRs
    elif action == 'created':
        get_logger().debug('Request body', artifact=body, event=event)
        _capture_repo_learning(body, event, sender, sender_type)
        _poll_reaction_learnings(body)
        return await handle_comments_on_pr(body, event, sender, sender_id, action, log_context, agent)
    # handle new PRs
    elif event == 'pull_request' and action != 'synchronize' and action != 'closed':
        get_logger().debug('Request body', artifact=body, event=event)
        return await handle_new_pr_opened(body, event, sender, sender_id, action, log_context, agent)
    elif event == "issue_comment" and 'edited' in action:
        pass # handle_checkbox_clicked
    # handle pull_request event with synchronize action - "push trigger" for new commits
    elif event == 'pull_request' and action == 'synchronize':
        return await handle_push_trigger_for_new_commits(body, event, sender,sender_id,  action, log_context, agent)
    elif event == 'pull_request' and action == 'closed':
        # Always handled: records the closure line for analytics even when
        # CONFIG.ANALYTICS_FOLDER is unset (the stats log stays gated inside).
        handle_closed_pr(body, event, action, log_context)
    else:
        get_logger().info(f"event {event=} action {action=} does not require any handling")
    return {}


async def handle_request(body: dict[str, Any], event: str, delivery_id: str | None = None):
    """
    Handle incoming GitHub webhook requests.

    Args:
        body: The request body.
        event: The GitHub event type (e.g. "pull_request", "issue_comment", etc.).
        delivery_id: GitHub's stable identifier for this webhook delivery and its redeliveries.
    """
    action = body.get("action") # "created", "opened", "reopened", "ready_for_review", "review_requested", "synchronize"
    get_logger().debug(f"Handling request with event: {event}, action: {action}")
    if not action:
        get_logger().debug("No action found in request body, exiting handle_request")
        return {}
    settings = get_settings()
    # is_auto_command is per-request state, not process state: this server is
    # long-lived, so a flag left True by an earlier auto command must never
    # leak into a later manual /review or /answer (it would let the
    # skip-unchanged gate silently drop the user's command). Auto-command
    # dispatch re-sets the flag for its own request below.
    settings.set("config.is_auto_command", False)

    async def _invoke():
        if not delivery_id or not settings.get("GITHUB_APP.WEBHOOK_DELIVERY_DEDUPLICATION", False):
            return await _dispatch_request(body, event, action)

        async with push_trigger_slot(
            f"github-webhook-delivery:{delivery_id}",
            allow_backlog=False,
            ttl=_WEBHOOK_DELIVERY_TTL,
        ) as proceed:
            if not proceed or _completed_webhook_deliveries[delivery_id] > time.monotonic():
                return {}
            succeeded = await _dispatch_request(body, event, action)
            if succeeded is not False:
                _completed_webhook_deliveries[delivery_id] = time.monotonic() + _WEBHOOK_DELIVERY_TTL
            return succeeded

    result = await _dispatch_coalesced(_pr_lock_key(body, event), _invoke)
    if result is _QUEUED:
        _ack_queued_trigger(body, event)
    return {}


def _ack_queued_trigger(body: dict[str, Any], event: str) -> None:
    """Best-effort acknowledgement when a comment trigger is coalesced.

    The request is not dropped — the active runner replays the newest pending
    payload after finishing — but without an immediate signal the author sees
    no reaction until the queued rerun actually starts minutes later.
    """
    try:
        if event != "issue_comment":
            return
        comment = body.get("comment") or {}
        api_url = (comment.get("pull_request_url")
                   or ((body.get("issue") or {}).get("pull_request") or {}).get("url"))
        comment_id = comment.get("id")
        if not api_url or not comment_id:
            return
        provider = get_git_provider_with_context(pr_url=api_url)
        provider.add_eyes_reaction(comment_id)
    except Exception as e:
        get_logger().warning(f"Queued-trigger ack failed: {type(e).__name__}: {e}")


@router.get("/")
async def root():
    return {"status": "ok"}


@router.get("/retrigger")
async def retrigger_review(background_tasks: BackgroundTasks, repo: str = "", pr: int = 0,
                           token: str = ""):
    global _retrigger_auth_warned
    expected_token = _retrigger_token()
    if expected_token:
        if not token or not hmac.compare_digest(token, expected_token):
            raise HTTPException(status_code=403, detail="Invalid retrigger token")
    elif not _retrigger_auth_warned:
        # Endpoint stays open (published review links must keep working) but
        # this is logged once so the exposure is visible in the server logs.
        _retrigger_auth_warned = True
        get_logger().warning(
            "RETRIGGER_TOKEN is unset; /retrigger is unauthenticated "
            "(bounded by repo-slug validation, AI_REVIEW_ALLOWED_REPOS and the per-PR lock)"
        )
    if repo and pr and _retrigger_repo_allowed(repo):
        installation_id = _resolve_retrigger_installation_id(repo)
        if not installation_id:
            raise HTTPException(
                status_code=502,
                detail=f"Could not resolve GitHub App installation for {repo}")
        api_url = f"https://api.github.com/repos/{repo}/pulls/{pr}"

        async def _run_retrigger():
            try:
                from starlette_context import context
                context["installation_id"] = installation_id
                context["api_url"] = api_url
                context["server_type"] = "github_app"
                context["sender"] = "shino-review"
                # Mirror the webhook path: request-local settings and provider
                # cache. Without these, apply_repo_settings/update_settings_from_args
                # would write the repo's .pr_agent.toml into the shared
                # global_settings and leak it into every later review.
                context["settings"] = copy.deepcopy(global_settings)
                context["git_provider"] = {}
                # Same per-PR serialization key format as webhook events
                # ("<full_name>|<api_url>") so a retrigger cannot race a
                # webhook-driven review of the same PR; concurrent retriggers
                # coalesce into a single rerun of the newest request.
                async def _invoke():
                    # Fresh collector so `command_failed()` below cannot read a
                    # verdict left behind by an earlier command in this process.
                    init_run_details()
                    async with _review_execution_slot(api_url):
                        return await PRAgent().handle_request(api_url, "/review")

                result = await _dispatch_coalesced(f"{repo}|{api_url}", _invoke)
                if result is _QUEUED:
                    get_logger().info(f"Retrigger coalesced into pending rerun: {api_url}")
                elif result is False:
                    # A tool that already surfaced its failure (failure comment,
                    # incomplete-files notice) records command_failed before the
                    # error propagates; posting the generic notice too would
                    # double-comment the PR.
                    if not command_failed():
                        _publish_retrigger_failure(api_url, repo, pr)
                elif result is not RequestOutcome.SKIPPED and result:
                    _record_reviewed_head_sha(api_url)
            except Exception as e:
                get_logger().error(f"Error in retrigger task: {e}")
                try:
                    _publish_retrigger_failure(api_url, repo, pr)
                except Exception:
                    pass

        background_tasks.add_task(_run_retrigger)
        return RedirectResponse(url=f"https://github.com/{repo}/pull/{pr}", status_code=303)
    if repo or pr:
        raise HTTPException(status_code=400, detail="Invalid repo or pr parameter")
    return HTMLResponse("Missing repo or pr parameter", status_code=400)


if get_settings().github_app.override_deployment_type:
    # Override the deployment type to app
    get_settings().set("GITHUB.DEPLOYMENT_TYPE", "app")
_require_app_deployment = os.environ.get(
    "SHINO_REQUIRE_APP_DEPLOYMENT", "").strip().lower() in {"1", "true", "yes", "on"}
if str(get_settings().get("GITHUB.DEPLOYMENT_TYPE", "app")).lower() != "app":
    # The webhook server reviews every installed/authorized repo under one
    # identity; running it on a user PAT attributes all reviews to that user
    # and breaks per-installation scoping. Loud warning, not a hard fail, so
    # local/dev deployments keep working.
    get_logger().warning(
        "GITHUB.DEPLOYMENT_TYPE is not 'app' — the webhook server is running "
        "under a user token; all reviews will be attributed to that user"
    )
    if _require_app_deployment:
        # P0-5 marketplace lockdown: the provider-level guard will fail every
        # GitHubProvider init closed; surface it loudly at startup too.
        get_logger().error(
            "SHINO_REQUIRE_APP_DEPLOYMENT is set but GITHUB.DEPLOYMENT_TYPE "
            "is not 'app' — every GitHubProvider init will fail closed until "
            "the deployment type is fixed"
        )
# get_settings().set("CONFIG.PUBLISH_OUTPUT_PROGRESS", False)
middleware = [Middleware(RawContextMiddleware)]
if prometheus_metrics_enabled():
    attach_metrics_endpoint(router)
app = create_server_app(middleware=middleware)
app.include_router(router)

from pr_agent.servers import dashboard_auth  # noqa: E402

app.add_middleware(dashboard_auth.DashboardAuthMiddleware)
app.include_router(dashboard_auth.router)

from pr_agent.servers import ops_panel  # noqa: E402

app.include_router(ops_panel.router)

from pr_agent.servers import dashboard  # noqa: E402

app.include_router(dashboard.router)

from fastapi.staticfiles import StaticFiles  # noqa: E402

_DASHBOARD_WEB = os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), "web")
if os.path.isdir(_DASHBOARD_WEB):
    app.mount("/dashboard", StaticFiles(directory=_DASHBOARD_WEB, html=True),
              name="dashboard")


def start():
    # PR_AGENT_UVICORN_LOOP / PR_AGENT_UVICORN_HTTP override the auto-detected
    # pair; setting either one opts out of auto-detection entirely (unset values
    # fall back to uvicorn's asyncio/h11 defaults).
    loop = os.environ.get("PR_AGENT_UVICORN_LOOP")
    http = os.environ.get("PR_AGENT_UVICORN_HTTP")
    if loop is None and http is None:
        try:
            import httptools  # noqa: F401
            import uvloop  # noqa: F401
            loop, http = "uvloop", "httptools"
        except ImportError:
            loop, http = None, None
    uvicorn.run(app, host=os.environ.get("PR_AGENT_HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "3000")), loop=loop, http=http)


if __name__ == '__main__':
    start()
