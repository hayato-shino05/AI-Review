from pr_agent.servers.review_upgrade import (
    apply_review_upgrade,
    preprocess_bot_comment,
    repo_slug_from_url,
)
import asyncio
import copy
import hmac
import json
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.background import BackgroundTasks
from starlette.middleware import Middleware
from starlette_context import context
from starlette_context.middleware import RawContextMiddleware

from pr_agent.agent.pr_agent import PRAgent, prepare_command
from pr_agent.agent.request_policy import RequestOutcome
from pr_agent.algo import (
    ci_feedback,
    circuit_state,
    label_suggester,
    pr_pause_state,
    pr_processing,
    repo_review_config,
    review_run_store,
)
from pr_agent.algo.repo_memory import repo_memory_root
from pr_agent.algo.run_details import command_failed, init_run_details
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.config_loader import get_settings, global_settings
from pr_agent.git_providers import get_git_provider, get_git_provider_with_context
from pr_agent.git_providers.utils import apply_repo_settings
from pr_agent.identity_providers import get_identity_provider
from pr_agent.identity_providers.identity_provider import Eligibility
from pr_agent.log import LoggingFormat, get_logger, setup_logger
from pr_agent.servers.github_common import (
    _normalise_setting_list,
    _reformat_quote_ask_command,
)
from pr_agent.servers.github_common import handle_line_comments as handle_line_comments
from pr_agent.servers.github_common import matches_review_state as matches_review_state
from pr_agent.servers.request_body_limit import create_server_app
from pr_agent.servers.utils import (
    DefaultDictWithTimeout,
    get_pr_commands,
    is_ask_command_comment,
    push_trigger_slot,
    shared_should_process_pr_logic,
    verify_signature,
    webhook_rate_limit,
)
from pr_agent.telemetry.prometheus import attach_metrics_endpoint, prometheus_metrics_enabled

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


def _pr_lock_key(body: dict[str, Any], event: str) -> str:
    """Stable key identifying the PR a webhook event targets ("" when none)."""
    pr_url = ""
    if event == "issue_comment":
        pr_url = (body.get("comment") or {}).get("pull_request_url") or ""
        if not pr_url:
            pr_url = ((body.get("issue") or {}).get("pull_request") or {}).get("url") or ""
    else:
        pr_url = (body.get("pull_request") or {}).get("url") or ""
    if not pr_url:
        return ""
    repo = (body.get("repository") or {}).get("full_name") or ""
    return f"{repo}|{pr_url}" if repo else pr_url


async def _dispatch_coalesced(key: str, invoke):
    """Run ``invoke()`` serialized per PR; collapse concurrent triggers.

    ``invoke`` is a zero-arg coroutine factory producing the dispatch for ONE
    request. The first caller becomes the runner; callers arriving while a
    runner is active only overwrite ``entry["latest"]`` and get ``_QUEUED``
    back immediately. After each dispatch the runner replays the newest
    pending payload once, so the latest request always gets served.
    """
    if not key:
        return await invoke()
    entry = _pr_review_locks.get(key)
    if entry is None:
        if len(_pr_review_locks) >= _PR_REVIEW_LOCK_MAX:
            # Evict only idle entries (no holder, no waiter, no active run)
            # before growing past the cap.
            for stale in [k for k, e in _pr_review_locks.items()
                          if e["refs"] == 0 and not e["active"]]:
                _pr_review_locks.pop(stale, None)
        entry = _pr_review_locks.setdefault(key, {"refs": 0, "active": False, "latest": None})
    entry["refs"] += 1
    try:
        if entry["active"]:
            # Check-and-set above is await-free, so on a single event loop
            # exactly one coroutine can observe active=False and become the
            # runner; everyone else folds into `latest`.
            entry["latest"] = invoke
            return _QUEUED
        entry["active"] = True
        try:
            current = invoke
            while True:
                result = await current()
                if entry["latest"] is None:
                    return result
                current = entry["latest"]
                entry["latest"] = None
        finally:
            entry["active"] = False
    finally:
        entry["refs"] -= 1
        if entry["refs"] == 0:
            _pr_review_locks.pop(key, None)


# Global cap on concurrent command executions (P2-6). The per-PR coalescing
# above bounds retriggers for ONE PR, but nothing bounded how many PRs/repos
# could run reviews at once — N simultaneous webhooks meant N parallel LLM
# pipelines hammering the model gateway. Requests beyond the cap wait on this
# in-memory gate (they are queued, never dropped) and emit a QUEUE_WAIT log
# line. Manual /retrigger respects the same cap: it runs the identical review
# pipeline as a background task, so the HTTP response is unaffected and the
# review still runs once a slot frees.
_DEFAULT_MAX_CONCURRENT_REVIEWS = 3
_review_gate = {"active": 0, "waiting": 0, "cond": None}


def _review_concurrency_limit() -> int:
    """Configured cap; <= 0 means unlimited.

    Read on every acquire so repo-level settings overrides apply without a
    restart, and so tests can change the flag mid-scenario.
    """
    raw = get_settings().get("github_app.max_concurrent_reviews",
                             _DEFAULT_MAX_CONCURRENT_REVIEWS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_CONCURRENT_REVIEWS


def _get_review_gate_cond() -> asyncio.Condition:
    cond = _review_gate["cond"]
    if cond is None:
        cond = asyncio.Condition()
        _review_gate["cond"] = cond
    return cond


@asynccontextmanager
async def _review_execution_slot(api_url: str = ""):
    """Hold one global slot for the duration of an LLM command execution.

    Wraps ``agent.handle_request`` at the execution sites so queued webhook
    payloads still coalesce per PR before ever reaching the gate. Waiters are
    counted so the QUEUE_WAIT line reports queue position. The slot is always
    released in ``finally`` — exceptions and cancellation cannot deadlock the
    gate. State is process-local and in-memory: a restart drops queued and
    in-flight work (P2-7, no resume — see backlog).
    """
    if _review_concurrency_limit() <= 0:
        yield
        return
    cond = _get_review_gate_cond()
    repo, pr = _repo_pr_from_api_url(api_url) if api_url else ("", None)
    async with cond:
        if _review_gate["active"] >= _review_concurrency_limit():
            _review_gate["waiting"] += 1
            try:
                get_logger().info(
                    "QUEUE_WAIT review waiting for concurrency slot",
                    repo=repo, pr=pr, position=_review_gate["waiting"],
                    limit=_review_concurrency_limit(),
                    waiting=_review_gate["waiting"])
                while True:
                    limit = _review_concurrency_limit()
                    if limit <= 0 or _review_gate["active"] < limit:
                        break
                    await cond.wait()
            finally:
                _review_gate["waiting"] -= 1
        _review_gate["active"] += 1
    try:
        yield
    finally:
        async with cond:
            _review_gate["active"] -= 1
            cond.notify_all()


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




def _find_agent_parent_comment(api_url: str, comment_id: int):
    """Walk a review-comment reply chain to the nearest PR-Agent comment.

    Returns ``(body, path)`` of the first ancestor carrying our markers, or
    ``(None, "")``. Bounded to ``repo_learnings.MAX_PARENT_HOPS`` fetches and
    fully fail-open — a missing provider method or API error just means no
    learning is recorded.
    """
    from pr_agent.algo import repo_learnings
    try:
        provider = get_git_provider_with_context(pr_url=api_url)
        get_comment = getattr(provider, "get_review_comment", None)
        if not callable(get_comment):
            return None, ""
        current_id = comment_id
        for _ in range(repo_learnings.MAX_PARENT_HOPS):
            data = get_comment(current_id)
            if not isinstance(data, dict):
                return None, ""
            body = data.get("body")
            if isinstance(body, str) and repo_learnings.has_agent_markers(body):
                return body, str(data.get("path") or "")
            nxt = data.get("in_reply_to_id")
            if not nxt or nxt == current_id:
                return None, ""
            current_id = nxt
    except Exception as e:
        get_logger().warning(f"repo learning parent lookup failed: {type(e).__name__}: {e}")
    return None, ""


# Reactions emit no webhook, so they are polled lazily: at most once per repo
# per interval whenever a comment event arrives. 5 minutes bounds API cost —
# reaction learnings are slow-moving signals, not real-time state.
_REACTION_POLL_INTERVAL_S = 300.0
# Timestamps are only meaningful for a few poll intervals; the TTL dict evicts
# repos that stop sending comment events instead of growing without bound.
_reaction_poll_last = DefaultDictWithTimeout(
    float, ttl=3600, update_key_time_on_get=False)


def _poll_reaction_learnings(body: dict[str, Any]) -> None:
    """Poll 👍/👎 on our review comments into repo learnings (fail-open).

    GitHub sends no webhook for reactions; comment events are the only cheap
    trigger available, so this runs throttled per repo_slug. Any error skips
    the poll and never affects comment dispatch.
    """
    try:
        comment = body.get("comment") or {}
        if not isinstance(comment, dict):
            return
        pull_request = body.get("pull_request") or {}
        issue = body.get("issue") or {}
        api_url = (pull_request.get("url")
                   or comment.get("pull_request_url")
                   or (issue.get("pull_request") or {}).get("url") or "")
        if not api_url:
            return
        repo_slug = ((body.get("repository") or {}).get("full_name")
                     or repo_slug_from_url(api_url))
        if not repo_slug:
            return
        now = time.monotonic()
        if now - _reaction_poll_last.get(repo_slug, 0.0) < _REACTION_POLL_INTERVAL_S:
            return
        _reaction_poll_last[repo_slug] = now
        from pr_agent.algo import reaction_learnings
        provider = get_git_provider_with_context(pr_url=api_url)
        reaction_learnings.collect_reaction_signals(provider, api_url, repo_slug)
    except Exception as e:
        get_logger().warning(f"reaction learning poll skipped: {type(e).__name__}: {e}")


def _capture_repo_learning(body: dict[str, Any], event: str,
                           sender: str, sender_type: str) -> None:
    """P4.2 learnings capture: store human feedback on our review comments.

    Handles ``pull_request_review_comment`` replies (the reply's
    ``in_reply_to_id`` chain leads back to our inline finding) and
    ``issue_comment`` bodies that quote our markers. Reactions have no
    webhook; they are captured separately by ``_poll_reaction_learnings``.
    Everything is fail-open: any error skips the record and never affects
    dispatch.
    """
    try:
        from pr_agent.algo import repo_learnings
        if event not in ("issue_comment", "pull_request_review_comment"):
            return
        comment = body.get("comment") or {}
        if not isinstance(comment, dict):
            return
        user = comment.get("user") or {}
        author_type = str(user.get("type") or sender_type or "").strip().lower()
        if author_type == "bot":
            return
        reply_text = comment.get("body")
        if not isinstance(reply_text, str) or not reply_text.strip():
            return
        pull_request = body.get("pull_request") or {}
        issue = body.get("issue") or {}
        api_url = (pull_request.get("url")
                   or comment.get("pull_request_url")
                   or (issue.get("pull_request") or {}).get("url") or "")
        if not api_url:
            return  # comment on a plain issue, not a PR
        repo_slug = ((body.get("repository") or {}).get("full_name")
                     or repo_slug_from_url(api_url))
        if not repo_slug:
            return
        pr_number = pull_request.get("number") or issue.get("number")
        path = str(comment.get("path") or "")
        fingerprint = ""
        summary = ""
        if event == "pull_request_review_comment":
            parent_id = comment.get("in_reply_to_id")
            if not parent_id:
                return  # a new standalone review comment, not feedback on ours
            parent_body, parent_path = _find_agent_parent_comment(api_url, parent_id)
            if parent_body is None:
                return
            fingerprint = repo_learnings.comment_fingerprint(parent_body)
            if parent_path:
                path = parent_path
            summary = repo_learnings.comment_summary(parent_body)
        else:
            # issue_comment has no parent linkage; only a body quoting our
            # markers identifies which finding the human is talking about.
            fingerprint = repo_learnings.comment_fingerprint(reply_text)
            if not fingerprint:
                return
            summary = repo_learnings.comment_summary(reply_text)
        repo_learnings.record_learning(
            repo_slug,
            pr=pr_number if isinstance(pr_number, int) else None,
            path=path,
            fingerprint=fingerprint,
            reply_text=reply_text,
            author=str(user.get("login") or sender or ""),
            summary=summary,
        )
    except Exception as e:
        get_logger().warning(f"repo learning capture failed: {type(e).__name__}: {e}")


# /remember <text> and /fp <text|fingerprint> are handled entirely in this
# module (they never reach the agent's command table, which would record an
# "unknown command" failure). Text is capped well below the learnings store's
# own bounds; empty/malformed input is ignored silently.
_LEARNING_COMMAND_RE = re.compile(
    r"^/\s*(?P<cmd>remember|fp)\b[ \t]*(?P<text>.*)$",
    re.IGNORECASE | re.DOTALL)
LEARNING_COMMAND_TEXT_MAX = 500
_LEARNING_FP_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{8,64}$")
# GitHub comment.author_association values allowed to teach repo learnings.
_LEARNING_COMMAND_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def _handle_learning_command(body: dict[str, Any], api_url: str,
                             comment_body: str, provider) -> bool | None:
    """Handle ``/remember`` and ``/fp`` comment commands.

    Returns True when the comment was a learning command (handled or
    deliberately ignored), None when it is not one of ours. Records a repo
    learning via ``repo_learnings.record_learning`` and posts a short
    confirmation comment; every failure is fail-open.
    """
    if not isinstance(comment_body, str):
        return None
    match = _LEARNING_COMMAND_RE.match(comment_body)
    if not match:
        return None
    comment = body.get("comment") or {}
    user = comment.get("user") or {}
    # Bot-authored commands are ignored: this app's own comments (and any
    # other bot) must never teach the repo's learnings store.
    if str(user.get("type") or "").strip().lower() == "bot":
        get_logger().info("Ignoring learning command from bot author")
        return True
    # Learnings persist across reviews, so only users with a write-level
    # association may teach them — a random commenter must not be able to
    # poison the repo's review knowledge. author_association comes free in
    # the webhook payload; missing/unrecognized values fail closed.
    association = str(comment.get("author_association") or "").upper()
    if association not in _LEARNING_COMMAND_ASSOCIATIONS:
        get_logger().info(
            f"Ignoring learning command from author_association={association or 'unknown'}")
        return True
    cmd = match.group("cmd").lower()
    text = " ".join(match.group("text").split())[
        :LEARNING_COMMAND_TEXT_MAX].strip()
    if not text:
        return True  # malformed: ignore silently
    repo, pr_num = _repo_pr_from_api_url(api_url)
    if not repo:
        repo = repo_slug_from_url(api_url)
    kind = "manual_rule" if cmd == "remember" else "false_positive"
    try:
        from pr_agent.algo import repo_learnings
        fingerprint = repo_learnings.comment_fingerprint(comment_body)
        if not fingerprint and _LEARNING_FP_TOKEN_RE.match(text):
            # /fp <hex> addresses a finding by its fingerprint directly.
            fingerprint = text
        saved = repo_learnings.record_learning(
            repo,
            pr=pr_num,
            path="",
            fingerprint=fingerprint,
            reply_text=text,
            author=str(user.get("login") or ""),
            kind=kind,
            text_max_chars=LEARNING_COMMAND_TEXT_MAX,
        )
    except Exception as e:
        get_logger().warning(
            f"Learning command '{cmd}' failed: {type(e).__name__}: {e}")
        saved = False
    if saved:
        note = ("Got it — saved as a manual rule for future reviews."
                if cmd == "remember" else
                "Got it — marked as a false positive for future reviews.")
        try:
            provider.publish_comment(note)
        except Exception as e:
            get_logger().warning(
                f"Learning command confirmation failed: {type(e).__name__}: {e}")
    return True


# /checks and /labels are local deterministic commands (Qodo parity): like the
# learning commands they are intercepted here and never reach the agent, where
# an unknown command would record a failure run. Both are read-only info — any
# commenter may use them — but bot-authored comments are ignored to avoid
# loops (this app's own summary comments must not retrigger anything).
_INFO_COMMAND_RE = re.compile(r"^/\s*(?P<cmd>checks|labels)\b", re.IGNORECASE)


def _issue_comment_bodies(provider) -> list[str]:
    """Best-effort list of existing PR comment bodies for dedup checks."""
    try:
        comments = provider.get_issue_comments()
    except Exception as e:
        get_logger().warning(f"Could not list issue comments: {type(e).__name__}: {e}")
        return []
    bodies = []
    for comment in comments or []:
        try:
            body = (comment.get("body") if isinstance(comment, dict)
                    else getattr(comment, "body", None))
            if body:
                bodies.append(str(body))
        except Exception:
            continue
    return bodies


def _provider_head_sha(provider) -> str:
    """PR head SHA via the provider helper, with a PyGithub fallback."""
    try:
        sha = provider.get_pr_head_sha()
        if sha:
            return sha
    except AttributeError:
        pass
    except Exception as e:
        get_logger().warning(f"get_pr_head_sha failed: {type(e).__name__}: {e}")
    try:
        return str(provider.pr.head.sha or "")
    except Exception as e:
        get_logger().warning(f"Could not read PR head SHA: {type(e).__name__}: {e}")
        return ""


def _handle_checks_command(api_url: str, provider) -> None:
    """``/checks`` — summarize failed CI check runs for the PR head."""
    head_sha = _provider_head_sha(provider)
    if not head_sha:
        get_logger().warning("/checks: no head SHA available")
        return
    repo, _ = _repo_pr_from_api_url(api_url)
    repo = repo or repo_slug_from_url(api_url)
    # Dedup: one summary per head SHA. A marker for the same SHA means the
    # thread already has this answer (or a recorded fetch error for it).
    try:
        bodies = _issue_comment_bodies(provider)
    except Exception as e:
        get_logger().warning(f"/checks dedup scan failed: {type(e).__name__}: {e}")
        bodies = []
    markers = (ci_feedback.checks_marker(head_sha),
               ci_feedback.checks_error_marker(head_sha))
    if any(marker in body for marker in markers for body in bodies):
        get_logger().info(f"/checks: summary for {head_sha[:7]} already posted")
        return
    if not hasattr(provider, "get_pr_check_runs"):
        get_logger().warning("/checks: provider does not support check runs")
        return
    try:
        payload = provider.get_pr_check_runs()
        summary = ci_feedback.summarize_check_runs(
            (payload or {}).get("check_runs"),
            (payload or {}).get("statuses"))
        text = ci_feedback.format_checks_comment(summary, head_sha, repo)
    except Exception as e:
        get_logger().warning(f"/checks fetch failed: {type(e).__name__}: {e}")
        text = ci_feedback.format_checks_error_comment(head_sha)
    try:
        provider.publish_comment(text)
    except Exception as e:
        get_logger().warning(f"/checks comment failed: {type(e).__name__}: {e}")


def _provider_pr_attr(provider, attr: str, default=""):
    try:
        value = getattr(getattr(provider, "pr", None), attr, default)
        return value if value is not None else default
    except Exception:
        return default


def _handle_labels_command(body: dict, api_url: str, provider) -> None:
    """``/labels`` — deterministic label suggestions for the PR."""
    issue = body.get("issue") or {}
    title = _provider_pr_attr(provider, "title") or issue.get("title", "")
    pr_body = _provider_pr_attr(provider, "body")
    file_paths: list[str] = []
    try:
        for f in provider.get_diff_files() or []:
            name = getattr(f, "filename", None) or (
                f.get("filename") if isinstance(f, dict) else None)
            if name:
                file_paths.append(str(name))
    except Exception as e:
        get_logger().warning(f"/labels: get_diff_files failed: {type(e).__name__}: {e}")
    if not file_paths:
        try:
            for f in provider.get_pr_file_paths() or []:
                name = getattr(f, "filename", None)
                if name:
                    file_paths.append(str(name))
        except Exception as e:
            get_logger().warning(f"/labels: get_pr_file_paths failed: {type(e).__name__}: {e}")
    commit_messages = ""
    try:
        commit_messages = str(provider.get_commit_messages() or "")[:2000]
    except Exception as e:
        get_logger().warning(f"/labels: get_commit_messages failed: {type(e).__name__}: {e}")
    labels = label_suggester.suggest_labels(
        title=title, body=pr_body, file_paths=file_paths,
        commit_messages=commit_messages)
    try:
        provider.publish_comment(label_suggester.format_labels_comment(labels))
    except Exception as e:
        get_logger().warning(f"/labels comment failed: {type(e).__name__}: {e}")


def _handle_info_command(body: dict, api_url: str,
                         comment_body: str, provider) -> bool | None:
    """Handle ``/checks`` and ``/labels`` comment commands.

    Returns True when the comment was an info command (handled or
    deliberately ignored), None when it is not one of ours. Failures are
    fail-open: a broken fetch posts a short notice, nothing raises.
    """
    if not isinstance(comment_body, str):
        return None
    match = _INFO_COMMAND_RE.match(comment_body)
    if not match:
        return None
    comment = body.get("comment") or {}
    user = comment.get("user") or {}
    if str(user.get("type") or "").strip().lower() == "bot":
        get_logger().info("Ignoring info command from bot author")
        return True
    cmd = match.group("cmd").lower()
    try:
        if cmd == "checks":
            _handle_checks_command(api_url, provider)
        elif cmd == "labels":
            _handle_labels_command(body, api_url, provider)
    except Exception as e:
        get_logger().warning(f"Info command '{cmd}' failed: {type(e).__name__}: {e}")
    return True


# /pause, /ignore, /resume, /rate(-limit), /limits, /quota, /repo-config (aka /configuration) and
# /resolve are local deterministic commands (CodeRabbit parity), intercepted
# here like the learning/info commands so they never reach the agent's command
# table. /pause|/ignore|/resume and /resolve mutate state and require a
# write-level author_association (same gate as /remember); the read-only
# status/repo-config commands are open to any non-bot commenter. Bot authors are
# always ignored to avoid loops.
_STATE_COMMAND_RE = re.compile(
    r"^/\s*(?P<cmd>pause|ignore|resume|rate-limit|limits|quota|rate|repo-config|configuration|resolve)\b",
    re.IGNORECASE)
_RATE_RUN_LIMIT = 20
_RESOLVE_MAX_THREADS = 50
_CONFIG_JSON_MAX_CHARS = 3500
_CONFIG_COMMENT_MAX_CHARS = 3900


def _handle_pause_command(api_url: str, provider, cmd: str, login: str) -> None:
    """``/pause``|``/ignore``|``/resume`` — per-PR auto-review pause state."""
    repo, pr = _repo_pr_from_api_url(api_url)
    if not repo or pr is None:
        get_logger().warning(f"Pause command '{cmd}' without a repo+PR in {api_url=}")
        return
    if cmd in ("pause", "ignore"):
        ok = pr_pause_state.pause(repo, pr, by=login)
        text = ("⏸️ Auto-reviews paused for this PR. Comment `/resume` to re-enable them."
                if ok else
                "⚠️ Could not pause auto-reviews — pause state storage is unavailable.")
    else:
        ok = pr_pause_state.resume(repo, pr)
        text = ("▶️ Auto-reviews resumed for this PR."
                if ok else
                "⚠️ Could not resume auto-reviews — pause state storage is unavailable.")
    try:
        provider.publish_comment(text)
    except Exception as e:
        get_logger().warning(f"Pause command confirmation failed: {type(e).__name__}: {e}")


def _handle_rate_command(api_url: str, provider) -> None:
    """``/rate``|``/rate-limit``|``/limits``|``/quota`` — usage status comment."""
    repo, pr = _repo_pr_from_api_url(api_url)
    repo = repo or repo_slug_from_url(api_url)
    lines = ["### Rate & usage", ""]
    open_models = []
    try:
        models = (circuit_state.load_state() or {}).get("models") or {}
        now = time.time()
        for name, entry in models.items():
            if not isinstance(entry, dict):
                continue
            try:
                remaining = (float(entry.get("opened_at", 0))
                             + float(entry.get("cooldown", 0)) - now)
            except (TypeError, ValueError):
                continue
            if remaining > 0:
                kind = str(entry.get("kind") or "error")
                open_models.append(
                    f"`{name}` ({kind}, ~{max(1, int(remaining))}s cooldown left)")
    except Exception as e:
        get_logger().warning(f"/rate circuit-state read failed: {type(e).__name__}: {e}")
    lines.append("- Circuit breakers: " + (
        ", ".join(open_models) if open_models else "none open"))
    runs = []
    if repo and pr is not None:
        try:
            runs = review_run_store.recent_runs_for_pr(
                repo, pr, limit=_RATE_RUN_LIMIT) or []
        except Exception as e:
            get_logger().warning(f"/rate run-store read failed: {type(e).__name__}: {e}")
    if runs:
        counts: dict[str, int] = {}
        durations = []
        for record in runs:
            outcome = str(record.get("outcome") or "unknown").lower()
            counts[outcome] = counts.get(outcome, 0) + 1
            try:
                duration = float(record.get("duration_s") or 0)
            except (TypeError, ValueError):
                duration = 0.0
            if duration > 0:
                durations.append(duration)
        parts = ", ".join(f"{count} {outcome}" for outcome, count in sorted(counts.items()))
        avg = (f", avg {sum(durations) / len(durations):.0f}s"
               if durations else "")
        lines.append(f"- Last {len(runs)} run(s) on this PR: {parts}{avg}")
    else:
        lines.append("- Run history: no recorded runs for this PR")
    lines.append("")
    lines.append(f"<!-- shino-rate:{repo or 'unknown'}#{pr if pr is not None else '?'} -->")
    try:
        provider.publish_comment("\n".join(lines))
    except Exception as e:
        get_logger().warning(f"/rate comment failed: {type(e).__name__}: {e}")


def _repo_config_file(provider) -> str:
    """Best-effort name of the repo config file in effect, or "" when absent.

    Mirrors ``repo_review_config.load_repo_review_config``'s source order —
    a local checkout root is authoritative, otherwise the provider file API
    probes ``CONFIG_FILE_CANDIDATES``. Used only for the /repo-config presence
    note; the resolved config itself comes from the loader.
    """
    try:
        root = repo_review_config._local_repo_root(provider)
        if root is not None:
            found = repo_review_config._read_local_config(root)
            return found[0] if found else ""
    except Exception as e:
        get_logger().debug(f"/repo-config local-root probe failed: {type(e).__name__}: {e}")
    fetch = getattr(provider, "get_repo_file_content", None)
    if callable(fetch):
        for candidate in repo_review_config.CONFIG_FILE_CANDIDATES:
            try:
                content = fetch(candidate)
            except Exception:
                content = ""
            if isinstance(content, str) and content.strip():
                return candidate
    return ""


_CONFIG_BOOL_FEATURES = (
    ("reviewDrafts", "review draft PRs"),
    ("oncePerPr", "at most one auto review per PR"),
    ("statusCheck", "status-check publishing"),
    ("autoEffort", "PR-size effort routing"),
    ("mergeRiskLabels", "merge-risk labels"),
    ("publishInProgressComment", "in-progress review comment"),
    ("notifyOnReReview", "re-review notifications"),
    ("showPreviousReviews", "previous-review context"),
    ("showResolvedFindings", "resolved-findings section"),
    ("showContextSources", "context-sources footer"),
)


def _config_feature_bullets(cfg: dict) -> list[str]:
    """Short bullet list of the features the resolved config turns on."""
    cfg = cfg or {}
    bullets = []
    auto_review = cfg.get("autoReview")
    bullets.append(
        "- `autoReview`: "
        + (", ".join(str(e) for e in auto_review) if auto_review
           else "default (all server-configured auto triggers)"))
    bullets.append(
        "- `oncePerPr`: " + ("on" if cfg.get("oncePerPr") else "off (default)"))
    strictness = cfg.get("strictness")
    profile = cfg.get("profile")
    if strictness is not None:
        bullets.append(f"- `strictness`: {strictness}")
    elif profile:
        bullets.append(f"- `profile`: {profile}")
    routing = cfg.get("commentRouting")
    if isinstance(routing, dict) and routing:
        parts = ", ".join(f"{k}={v}" for k, v in sorted(routing.items()))
        bullets.append(f"- `commentRouting`: {parts}")
    filters = cfg.get("prFilters")
    if isinstance(filters, dict):
        active = [k for k, v in filters.items() if v]
        if active:
            bullets.append("- `prFilters`: " + ", ".join(sorted(active)))
    for key, label in _CONFIG_BOOL_FEATURES:
        if key in ("reviewDrafts", "oncePerPr") or key not in cfg:
            continue
        value = cfg.get(key)
        if isinstance(value, bool):
            bullets.append(f"- `{key}` ({label}): {'on' if value else 'off'}")
        elif value:
            bullets.append(f"- `{key}` ({label}): {value}")
    path_filters = cfg.get("pathFilters")
    if isinstance(path_filters, dict):
        inc = len(path_filters.get("include") or [])
        exc = len(path_filters.get("exclude") or [])
        if inc or exc:
            bullets.append(f"- `pathFilters`: {inc} include / {exc} exclude globs")
    path_instructions = cfg.get("pathInstructions")
    if isinstance(path_instructions, list) and path_instructions:
        bullets.append(f"- `pathInstructions`: {len(path_instructions)} entr{'y' if len(path_instructions) == 1 else 'ies'}")
    for key in ("maxFiles", "maxHunks"):
        if key in cfg:
            bullets.append(f"- `{key}`: {cfg[key]}")
    return bullets


def _handle_config_command(api_url: str, provider) -> None:
    """``/repo-config`` (``/configuration``) — resolved repo config comment."""
    repo, _ = _repo_pr_from_api_url(api_url)
    repo = repo or repo_slug_from_url(api_url)
    filename = _repo_config_file(provider)
    try:
        cfg = repo_review_config.load_repo_review_config(repo, provider)
    except Exception as e:
        get_logger().warning(f"/repo-config load failed: {type(e).__name__}: {e}")
        cfg = {}
    lines = ["### Review configuration", ""]
    if not filename:
        lines.append("No `.shino-review.json` / `.coderabbit.yaml` found for this repo — defaults apply.")
    else:
        lines.append(f"Resolved config from `{filename}`"
                     + (f" for `{repo}`" if repo else "") + ":")
        try:
            rendered = (json.dumps(cfg, indent=2, ensure_ascii=False, sort_keys=True)
                        if cfg else "{}")
        except Exception:
            rendered = "{}"
        if len(rendered) > _CONFIG_JSON_MAX_CHARS:
            rendered = rendered[:_CONFIG_JSON_MAX_CHARS] + "\n… (truncated)"
        lines.append("```json\n" + rendered + "\n```")
    bullets = _config_feature_bullets(cfg)
    if bullets:
        lines.append("")
        lines.append("Effectively configured:")
        lines.extend(bullets)
    text = "\n".join(lines)
    try:
        provider.publish_comment(text[:_CONFIG_COMMENT_MAX_CHARS])
    except Exception as e:
        get_logger().warning(f"/repo-config comment failed: {type(e).__name__}: {e}")


def _agent_thread_ids(provider) -> list[str]:
    """Unresolved review-thread IDs authored by this app (bounded, fail-open)."""
    ids: list[str] = []
    lister = getattr(provider, "agent_review_thread_ids", None)
    try:
        if callable(lister):
            result = lister(max_threads=_RESOLVE_MAX_THREADS)
            if isinstance(result, (list, tuple)):
                ids.extend(str(t) for t in result if t)
    except Exception as e:
        get_logger().warning(f"/resolve thread listing failed: {type(e).__name__}: {e}")
    if not ids:
        # Fallback for providers exposing only the key-issue iterator.
        iter_roots = getattr(provider, "iter_agent_review_thread_roots", None)
        if callable(iter_roots):
            try:
                for thread in iter_roots() or []:
                    thread_id = thread.get("thread_id") if isinstance(thread, dict) else None
                    if thread_id:
                        ids.append(str(thread_id))
                    if len(ids) >= _RESOLVE_MAX_THREADS:
                        break
            except Exception as e:
                get_logger().warning(
                    f"/resolve thread iteration failed: {type(e).__name__}: {e}")
    return ids[:_RESOLVE_MAX_THREADS]


def _handle_resolve_command(api_url: str, provider) -> None:
    """``/resolve`` — resolve this app's open inline review threads."""
    resolver = getattr(provider, "resolve_review_threads", None)
    if not callable(resolver):
        get_logger().warning("/resolve: provider does not support thread resolution")
        return
    ids = _agent_thread_ids(provider)
    if not ids:
        try:
            provider.publish_comment("No open review threads from this app to resolve.")
        except Exception as e:
            get_logger().warning(f"/resolve comment failed: {type(e).__name__}: {e}")
        return
    try:
        count = resolver(ids, max_threads=_RESOLVE_MAX_THREADS)
    except Exception as e:
        get_logger().warning(f"/resolve failed: {type(e).__name__}: {e}")
        count = 0
    try:
        provider.publish_comment(
            f"✅ Resolved {count} of {len(ids)} open review thread(s) from this app.")
    except Exception as e:
        get_logger().warning(f"/resolve comment failed: {type(e).__name__}: {e}")


def _handle_state_command(body: dict, api_url: str,
                          comment_body: str, provider) -> bool | None:
    """Handle the local deterministic state/info commands above.

    Returns True when the comment was one of ours (handled or deliberately
    ignored), None otherwise. State-changing commands fail closed on a
    missing ``author_association``; bot authors are always ignored.
    """
    if not isinstance(comment_body, str):
        return None
    match = _STATE_COMMAND_RE.match(comment_body)
    if not match:
        return None
    comment = body.get("comment") or {}
    user = comment.get("user") or {}
    if str(user.get("type") or "").strip().lower() == "bot":
        get_logger().info("Ignoring state command from bot author")
        return True
    cmd = match.group("cmd").lower()
    if cmd in ("pause", "ignore", "resume", "resolve"):
        association = str(comment.get("author_association") or "").upper()
        if association not in _LEARNING_COMMAND_ASSOCIATIONS:
            get_logger().info(
                f"Ignoring '{cmd}' command from author_association={association or 'unknown'}")
            return True
    try:
        if cmd in ("pause", "ignore", "resume"):
            _handle_pause_command(api_url, provider, cmd, str(user.get("login") or ""))
        elif cmd in ("rate", "rate-limit", "limits", "quota"):
            _handle_rate_command(api_url, provider)
        elif cmd in ("repo-config", "configuration"):
            _handle_config_command(api_url, provider)
        elif cmd == "resolve":
            _handle_resolve_command(api_url, provider)
    except Exception as e:
        get_logger().warning(f"State command '{cmd}' failed: {type(e).__name__}: {e}")
    return True


# ``/review full`` and ``/full`` force a full-diff review for that run
# (CodeRabbit ``full review`` parity): the delta-review watermark is bypassed
# and the keyword is stripped so it cannot reach CliArgs as a stray arg.
_FULL_REVIEW_RE = re.compile(
    r"^\s*/\s*(?P<cmd>review|review_pr|auto_review|full)\b(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL)
_FULL_REVIEW_ARG_RE = re.compile(r"^\s+full\b(?P<tail>.*)$", re.IGNORECASE | re.DOTALL)


def _expand_full_review_command(command):
    """Rewrite ``/review full …`` / ``/full …`` to a plain review command.

    Returns ``(command, is_full)``. ``is_full`` tells the caller to disable
    delta scoping for this request only; the returned command never carries
    the ``full`` keyword.
    """
    if not isinstance(command, str):
        return command, False
    match = _FULL_REVIEW_RE.match(command)
    if not match:
        return command, False
    cmd = match.group("cmd").lower()
    rest = match.group("rest") or ""
    if cmd == "full":
        # "/full review" would otherwise emit "/review review".
        rest = re.sub(r"^\s+review\b", "", rest, count=1, flags=re.IGNORECASE)
        return f"/review{rest}", True
    arg_match = _FULL_REVIEW_ARG_RE.match(rest)
    if not arg_match:
        return command, False
    return f"/{cmd}{arg_match.group('tail')}", True


async def handle_comments_on_pr(body: dict[str, Any],
                                event: str,
                                sender: str,
                                sender_id: str,
                                action: str,
                                log_context: dict[str, Any],
                                agent: PRAgent):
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
        comment_body = preprocess_bot_comment(
            comment_body, pr_title=pr_title, pr_body=pr_body, repo=repo_hint
        )
        if comment_body != orig_body:
            get_logger().info(f"Smart preprocessor translated: {orig_body!r} -> {comment_body!r}")
    if comment_body and isinstance(comment_body, str) and not comment_body.lstrip().startswith("/"):
        reformatted = _reformat_quote_ask_command(comment_body) if '/ask' in comment_body else None
        if reformatted is not None:
            comment_body = reformatted
            get_logger().info(f"Reformatting comment_body so command is at the beginning: {comment_body}")
        else:
            get_logger().info("Ignoring comment not starting with /")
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
            get_logger().error("Failed to get log context", artifact={'error': e})
    else:
        return {}
    log_context["api_url"] = api_url
    comment_id = body.get("comment", {}).get("id")
    provider = get_git_provider_with_context(pr_url=api_url)
    if isinstance(sender, str) and sender and hasattr(provider, "set_command_actor"):
        provider.set_command_actor(sender)
    with get_logger().contextualize(**log_context):
        if get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
            get_logger().info(f"Processing comment on PR {api_url=}, comment_body={comment_body}")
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
            repo_cfg = _load_repo_review_config(api_url) if is_review_cmd else {}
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
            get_logger().info(f"User {sender=} is not eligible to process comment on PR {api_url=}")

async def handle_new_pr_opened(body: dict[str, Any],
                               event: str,
                               sender: str,
                               sender_id: str,
                               action: str,
                               log_context: dict[str, Any],
                               agent: PRAgent):

    pull_request, api_url = _check_pull_request_event(action, body, log_context)
    if not (pull_request and api_url):
        get_logger().info(f"Invalid PR event: {action=} {api_url=}")
        return {}
    pr_title = pull_request.get("title", "")
    pr_body = pull_request.get("body", "")
    repo_slug = (body.get("repository") or {}).get("full_name") or repo_slug_from_url(api_url)
    apply_review_upgrade(pr_title=pr_title, pr_body=pr_body, repo=repo_slug)
    if action in normalize_setting_list(get_settings().github_app.handle_pr_actions, split_commas=True):
        # logic to ignore PRs with specific titles (e.g. "[Auto] ...")
        apply_repo_settings(api_url)
        if get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
            return await _perform_auto_commands_github("pr_commands", agent, body, api_url, log_context)
        else:
            get_logger().info(f"User {sender=} is not eligible to process PR {api_url=}")


# The check run each automatic command publishes its output to when `github.publish_as_check_run`
# is on, keyed by command and valued by the `name` the tool passes to `_publish_check_run`.
_AUTO_COMMAND_CHECK_RUNS = {"describe": "describe", "review": "review", "improve": "suggestions"}


def _check_run_provider(api_url: str):
    """The provider whose check runs the automatic commands complete, or None when they publish none."""
    if not get_settings().get("github.publish_as_check_run", False):
        return None
    try:
        provider = get_git_provider_with_context(pr_url=api_url)
    except Exception as e:
        get_logger().warning(f"Cannot open check runs for {api_url=}: {e}")
        return None
    return provider if callable(getattr(provider, "start_check_run", None)) else None


def _auto_command_check_run(command) -> tuple[str, str | None]:
    """The command's leading token and the check run its tool publishes to, if any."""
    tokens = command if isinstance(command, list) else str(command).split()
    action = tokens[0] if tokens else ""
    return action, _AUTO_COMMAND_CHECK_RUNS.get(action.lstrip("/").lower())


def _start_auto_command_check_run(provider, command) -> str | None:
    """Open the command's check run as in_progress: the first sign the pull request was picked up."""
    action, name = _auto_command_check_run(command)
    if provider is None or name is None:
        return None
    try:
        if not provider.start_check_run(name, f"PR-Agent is running {action}"):
            return None
    except Exception as e:
        get_logger().warning(f"Failed to open the {name} check run: {e}")
        # Report no check run so the caller does not treat the command as
        # signalled — a later failure then still gets a visible notice.
        return None
    return name


def _finish_auto_command_check_run(provider, name: str | None, command, succeeded: bool) -> None:
    """Complete the command's check run when its tool did not, so it cannot stay in_progress."""
    if provider is None or name is None:
        return
    action, _ = _auto_command_check_run(command)
    summary = f"PR-Agent ran {action}" if succeeded else f"PR-Agent could not finish {action}"
    try:
        provider.finish_check_run(name, "success" if succeeded else "failure", summary)
    except Exception as e:
        get_logger().warning(f"Failed to complete the {name} check run: {e}")


async def handle_pull_request_review_submitted(body: dict[str, Any],
                                               event: str,
                                               sender: str,
                                               sender_id: str,
                                               sender_type: str,
                                               action: str,
                                               log_context: dict[str, Any],
                                               agent: PRAgent):
    pull_request, api_url = _check_pull_request_event(action, body, log_context)
    if not (pull_request and api_url):
        get_logger().info(f"Invalid PR review event: {action=} {api_url=}")
        return {}
    if sender_type == "Bot":
        get_logger().info(f"Skipping pull_request_review from bot sender: {sender=}")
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
            get_settings().get("GITHUB_APP.REVIEW_AUTHOR_TYPES", ["User"])
        )
        if str(author_type).strip()
    }
    if review_author_type not in review_author_types:
        get_logger().info(
            f"Skipping review submission from {review_author_type=}: author type is not configured"
        )
        return {}
    if not matches_review_state(
        review_state, get_settings().get("GITHUB_APP.REVIEW_STATES", ["changes_requested"])
    ):
        get_logger().info(f"Skipping review submission with {review_state=}: state is not configured")
        return {}

    if get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
        return await _perform_auto_commands_github("review_commands", agent, body, api_url, log_context)
    else:
        get_logger().info(f"User {sender=} is not eligible to process review on PR {api_url=}")


async def handle_push_trigger_for_new_commits(body: dict[str, Any],
                        event: str,
                        sender: str,
                        sender_id: str,
                        action: str,
                        log_context: dict[str, Any],
                        agent: PRAgent):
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
    if not get_settings().github_app.handle_push_trigger:
        return {}

    # TODO: do we still want to get the list of commits to filter bot/merge commits?
    before_sha = body.get("before")
    after_sha = body.get("after")
    merge_commit_sha = pull_request.get("merge_commit_sha")
    if before_sha == after_sha:
        return {}
    if get_settings().github_app.push_trigger_ignore_merge_commits and after_sha == merge_commit_sha:
        return {}

    async with push_trigger_slot(
        api_url,
        allow_backlog=get_settings().github_app.push_trigger_pending_tasks_backlog,
        ttl=get_settings().github_app.push_trigger_pending_tasks_ttl,
    ) as proceed:
        if not proceed:
            return {}
        if get_identity_provider().verify_eligibility("github", sender_id, api_url) is not Eligibility.NOT_ELIGIBLE:
            get_logger().info(f"Performing incremental review for {api_url=} because of {event=} and {action=}")
            return await _perform_auto_commands_github("push_commands", agent, body, api_url, log_context)


def handle_closed_pr(body, event, action, log_context):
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
            get_logger().warning(
                f"PR closure record failed for {api_url=}: {type(e).__name__}: {e}")
    if not is_merged:
        return
    if not get_settings().get("CONFIG.ANALYTICS_FOLDER", ""):
        return
    pr_statistics = get_git_provider()(pr_url=api_url).calc_pr_statistics(pull_request)
    log_context["api_url"] = api_url
    get_logger().info("PR-Agent statistics for closed PR", analytics=True, pr_statistics=pr_statistics, **log_context)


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


def _repo_pr_from_api_url(api_url: str) -> tuple[str, int | None]:
    """Extract ``(owner/repo, pr_number)`` from a ``/repos/{repo}/pulls/{n}`` URL."""
    match = re.search(r"/repos/([^/]+/[^/]+)/pulls/(\d+)", api_url or "")
    if not match:
        return "", None
    return match.group(1), int(match.group(2))


# Commands that publish a code review (and therefore advance the delta-review
# watermark). "answer" reuses PRReviewer but does not re-review the diff, so it
# must not mark the head as reviewed.
_REVIEW_PUBLISH_ACTIONS = frozenset({"review", "review_pr", "auto_review"})


def _command_action(command) -> str:
    """First token of a command (list argv or text), normalized like ``/review``."""
    tokens = command if isinstance(command, list) else str(command).split()
    if not tokens:
        return ""
    return str(tokens[0]).lstrip("/").lower()


_REVIEW_PRESET_RE = re.compile(r"^(\s*\S+)\s+(deep|fast)\b(.*)$", re.IGNORECASE | re.DOTALL)


def _explicit_review_preset(command) -> bool:
    """True when ``command`` carries an explicit ``deep``/``fast`` preset word."""
    match = _REVIEW_PRESET_RE.match(command) if isinstance(command, str) else None
    return bool(match and match.group(1).lstrip("/").lower() in _REVIEW_PUBLISH_ACTIONS)


def _expand_review_preset(command):
    """Rewrite ``/review deep`` / ``/review fast`` into settings-override args.

    The preset word is replaced by ``--pr_reviewer.<key>=<value>`` arguments
    so the overrides flow through the normal CliArgs validation and land on
    the request-scoped settings object — they cannot leak into later
    commands. Returns the command unchanged for non-review actions or when
    the second token is not a known preset. The remainder of the command
    (``m3``) is preserved verbatim, including quoting.
    """
    if not isinstance(command, str):
        return command
    match = _REVIEW_PRESET_RE.match(command)
    if not match:
        return command
    action_token, preset, rest = match.groups()
    if action_token.lstrip("/").lower() not in _REVIEW_PUBLISH_ACTIONS:
        return command
    preset_args = repo_review_config.preset_to_args(preset)
    if not preset_args:
        return command
    return f"{action_token} {' '.join(preset_args)}{rest}"


def _pr_size_for_auto_effort(provider) -> tuple[int | None, int | None]:
    """``(changed_lines, num_files)`` for effort routing; None when unknown.

    Reads the PR payload attributes first (free — already fetched); falls
    back to the bounded ``get_pr_file_names`` listing only for the file
    count. Every failure degrades to None, which the preset picker treats
    as "cannot classify".
    """
    lines = None
    try:
        additions = _provider_pr_attr(provider, "additions")
        deletions = _provider_pr_attr(provider, "deletions")
        lines = int(additions) + int(deletions)
    except (TypeError, ValueError):
        lines = None
    files = None
    try:
        files = int(_provider_pr_attr(provider, "changed_files"))
    except (TypeError, ValueError):
        files = None
    if files is None:
        try:
            names = provider.get_pr_file_names()
            if isinstance(names, list):
                files = len(names)
        except Exception as e:
            get_logger().warning(
                f"autoEffort file-count fetch failed: {type(e).__name__}: {e}")
    return lines, files


def _auto_effort_preset_args(provider, repo_cfg: dict) -> list[str]:
    """``--pr_reviewer.*`` args for the PR-size-chosen preset, or ``[]``.

    Only runs when the repo opted in via ``autoEffort``; ``standard``
    (the common middle case) yields no args so defaults apply untouched.
    """
    try:
        if (repo_cfg or {}).get("autoEffort") is not True:
            return []
        lines, files = _pr_size_for_auto_effort(provider)
        preset = repo_review_config.auto_effort_preset(lines, files)
        return repo_review_config.preset_to_args(preset)
    except Exception as e:
        get_logger().warning(
            f"autoEffort preset selection failed: {type(e).__name__}: {e}")
        return []


def _inject_review_preset_args(command, preset_args: list[str]):
    """Insert preset args after the action token of a plain review command.

    Explicit ``deep``/``fast`` always wins (the command is returned
    unchanged); non-review commands and already-expanded commands pass
    through. Mirrors ``_expand_review_preset``'s arg placement so both flow
    through the same CliArgs validation.
    """
    if not preset_args or not isinstance(command, str):
        return command
    if _command_action(command) not in _REVIEW_PUBLISH_ACTIONS:
        return command
    if _explicit_review_preset(command):
        return command
    match = re.match(r"^(\s*\S+)(.*)$", command, re.DOTALL)
    if not match:
        return command
    return f"{match.group(1)} {' '.join(preset_args)}{match.group(2)}"


def _pr_meta_from_body(body: dict[str, Any]) -> dict[str, Any]:
    """Extract the fields ``should_review_pr`` needs from a webhook body."""
    pull_request = body.get("pull_request") or {}
    user = pull_request.get("user") or {}
    head = pull_request.get("head") or {}
    base = pull_request.get("base") or {}
    labels = [
        label.get("name")
        for label in (pull_request.get("labels") or [])
        if isinstance(label, dict) and label.get("name")
    ]
    return {
        "labels": labels,
        "author": user.get("login") or "",
        "head_branch": head.get("ref") or "",
        "base_branch": base.get("ref") or "",
        "draft": bool(pull_request.get("draft")),
        "event": body.get("action") or "",
        "title": pull_request.get("title") or "",
    }


def _load_repo_review_config(api_url: str, body: dict[str, Any] | None = None) -> dict:
    """Load ``.shino-review.json`` for the event's repo; ``{}`` on any failure."""
    try:
        repo = ""
        if body:
            repo = (body.get("repository") or {}).get("full_name") or ""
        if not repo:
            repo = _repo_pr_from_api_url(api_url)[0]
        return repo_review_config.load_repo_review_config(repo, api_url)
    except Exception as e:
        get_logger().warning(
            f"Repo review config load failed for {api_url=}: {type(e).__name__}: {e}")
        return {}


def _apply_repo_review_overrides(overrides: dict) -> dict:
    """Set ``pr_reviewer.*`` overrides on the request-scoped settings.

    Returns ``{setting_key: previous_value}`` for restoration; the webhook
    request's settings are already a per-request copy, but restoring keeps
    coalesced reruns and in-process callers honest.
    """
    previous = {}
    settings = get_settings()
    for key, value in (overrides or {}).items():
        setting_key = f"pr_reviewer.{key}"
        try:
            previous[setting_key] = settings.get(setting_key)
            settings.set(setting_key, value)
        except Exception as e:
            get_logger().warning(
                f"Failed to apply repo review override {setting_key}={value}: {e}")
    return previous


def _restore_repo_review_overrides(previous: dict) -> None:
    settings = get_settings()
    for setting_key, value in (previous or {}).items():
        try:
            settings.set(setting_key, value)
        except Exception as e:
            get_logger().warning(
                f"Failed to restore repo review override {setting_key}: {e}")


def _repo_review_overrides(repo_cfg: dict) -> dict:
    """All ``.shino-review.json``-driven ``pr_reviewer.*`` overrides for a run.

    Combines the strictness mapping with the statusCheck gate so both the
    auto-command path and the manual /review path apply the same per-repo
    settings; keys are applied request-scoped by ``_apply_repo_review_overrides``.
    """
    overrides = repo_review_config.strictness_to_overrides(repo_cfg)
    overrides.update(repo_review_config.status_check_override(repo_cfg))
    return overrides


def _is_review_publish_command(command) -> bool:
    return _command_action(command) in _REVIEW_PUBLISH_ACTIONS


def _record_reviewed_head_sha(api_url: str, provider=None) -> None:
    """Persist the PR head SHA after a review publishes (delta watermark).

    Called only on the success path; every failure is swallowed because the
    watermark is an optimization and must never affect a published review.
    """
    try:
        repo, pr = _repo_pr_from_api_url(api_url)
        if not repo or pr is None:
            return
        if provider is None:
            provider = get_git_provider_with_context(pr_url=api_url)
        head_getter = getattr(provider, "get_pr_head_sha", None)
        head_sha = head_getter() if callable(head_getter) else ""
        if not head_sha:
            return
        pr_processing.record_reviewed_head(repo, pr, head_sha)
    except Exception as e:
        get_logger().warning(
            f"Failed to record reviewed head SHA for {api_url=}: {type(e).__name__}: {e}")


def _delta_review_base_sha(api_url: str, provider) -> str:
    """Last reviewed head SHA to delta-scope a push retrigger against, or "".

    Returns "" — meaning "review the full diff" — when the feature flag is
    off, no watermark exists, the head is unresolvable, or the stored SHA is
    already the current head.
    """
    try:
        if not get_settings().get("github_app.delta_review_enabled", False):
            return ""
        repo, pr = _repo_pr_from_api_url(api_url)
        if not repo or pr is None:
            return ""
        since_sha = pr_processing.get_last_reviewed_head(repo, pr)
        if not since_sha:
            return ""
        head_getter = getattr(provider, "get_pr_head_sha", None)
        head_sha = head_getter() if callable(head_getter) else ""
        if not head_sha or head_sha == since_sha:
            return ""
        return since_sha
    except Exception as e:
        get_logger().warning(f"Delta review base lookup failed for {api_url=}: {type(e).__name__}: {e}")
        return ""


def _route_failure_notice(api_url: str, provider, regular_body: str | None,
                          repo: str = "", pr: int | None = None) -> bool:
    """Publish a review-failure notice, throttling repeats across failures.

    Below ``FAILURE_ALERT_THRESHOLD`` consecutive review failures the caller's
    per-event ``regular_body`` is posted (unchanged legacy behavior; ``None``
    posts nothing). Once the streak reaches the threshold a single aggregate
    "review keeps failing" notice is posted and further notices are suppressed
    until ``FAILURE_ALERT_INTERVAL_S`` elapses. Returns True when a comment
    was published.
    """
    if not api_url:
        return False
    if not repo or pr is None:
        repo, pr = _repo_pr_from_api_url(api_url)
    if provider is None or not repo or pr is None:
        return False
    try:
        status = review_run_store.alert_status(repo, pr)
    except Exception as e:
        get_logger().warning(f"Failure-alert status unavailable: {type(e).__name__}: {e}")
        status = {"consecutive_failures": 0, "alert_due": False, "last_error": None}
    consecutive = int(status.get("consecutive_failures") or 0)
    aggregate = consecutive >= review_run_store.FAILURE_ALERT_THRESHOLD
    if aggregate and not status.get("alert_due"):
        get_logger().info(
            f"Suppressing repeated review-failure notice for {repo}#{pr} "
            f"({consecutive} consecutive failures, throttled)")
        return False
    if aggregate:
        last_error = str(status.get("last_error") or "unknown error")
        body = (f"⚠️ PR-Agent review keeps failing — {consecutive} consecutive failures. "
                f"Last error: {last_error}. Check the server logs; further notices are throttled.")
    elif regular_body is None:
        return False
    else:
        body = regular_body
    try:
        provider.publish_comment(body)
    except Exception as e:
        get_logger().warning(f"Review failure notice failed: {type(e).__name__}: {e}")
        return False
    if aggregate:
        try:
            review_run_store.mark_alert_posted(repo, pr)
        except Exception as e:
            get_logger().warning(f"Failed to mark failure alert posted: {type(e).__name__}: {e}")
    return True


def _publish_retrigger_failure(api_url: str, repo: str, pr: int) -> None:
    """Post a visible failure notice when a retriggered review dies silently.

    Retriggers have no comment thread of their own, so without this a failed
    review leaves the PR looking untouched — indistinguishable from success.
    """
    try:
        provider = get_git_provider_with_context(pr_url=api_url)
        _route_failure_notice(
            api_url, provider,
            "⚠️ The AI review failed to run (model/provider error). "
            "Use the Retrigger link in the latest review to try again.",
            repo=repo, pr=pr)
    except Exception as e:
        get_logger().warning(f"Retrigger failure notice failed: {type(e).__name__}: {e}")


def _publish_auto_command_failure(provider, failed_commands, api_url: str = "") -> None:
    """Post one visible notice when auto commands fail without a check-run signal.

    Auto commands have no triggering comment to react to, and with
    ``github.publish_as_check_run`` off a failed command otherwise leaves the
    PR looking untouched — indistinguishable from "nothing was configured".
    """
    if not get_settings().config.publish_output:
        return
    actions = ", ".join(_auto_command_check_run(command)[0] for command in failed_commands)
    _route_failure_notice(
        api_url, provider,
        f"⚠️ PR-Agent auto commands failed to run: {actions}. "
        "Check the server logs or retrigger the review.")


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


async def _perform_auto_commands_github(commands_conf: str, agent: PRAgent, body: dict, api_url: str,
                                        log_context: dict):
    # Repo-level .shino-review.json (Greptile-style): loaded once per event.
    # reviewDrafts overrides feedback_on_draft_pr when present; prFilters /
    # autoReview gate AUTO-triggered commands only — manual /review always runs.
    repo_cfg = _load_repo_review_config(api_url, body)
    review_drafts = (repo_cfg.get("reviewDrafts")
                     if repo_cfg.get("reviewDrafts") is not None
                     else get_settings().github_app.feedback_on_draft_pr)
    if commands_conf == "pr_commands" and body.get("action") == "ready_for_review" and review_drafts:
        get_logger().info(f"Skipping draft-ready commands because draft feedback is enabled: {api_url}")
        return
    is_draft = body.get("pull_request", {}).get("draft", True)
    if is_draft and not review_drafts:
        get_logger().info(f"Skipping draft PR {api_url=}")
        return
    if repo_cfg:
        pr_meta = _pr_meta_from_body(body)
        # allowOnlyFolders needs the changed-file list, which webhook payloads
        # don't carry — fetch it only when the repo actually configured the
        # filter, and fail open on any error (empty list => filter passes).
        filters = repo_cfg.get("prFilters") or {}
        if filters.get("allowOnlyFolders"):
            try:
                folder_provider = get_git_provider_with_context(pr_url=api_url)
                pr_meta["changed_files"] = folder_provider.get_pr_file_names()
            except Exception as e:
                get_logger().warning(
                    f"allowOnlyFolders file fetch failed for {api_url=}: {e}")
        allowed, reason = repo_review_config.should_review_pr(repo_cfg, pr_meta)
        if not allowed:
            get_logger().info(f"Repo review config skipping auto commands for {api_url=}: {reason}")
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
            get_logger().info(
                f"oncePerPr: already reviewed at {prior_run.get('ts')}, "
                f"skipping auto commands for {api_url=}")
            return
    # /pause|/ignore (CodeRabbit parity): a paused PR skips AUTO commands
    # only — manual /review comments never reach this function.
    pause_repo, pause_pr = _repo_pr_from_api_url(api_url)
    if (pause_repo and pause_pr is not None
            and pr_pause_state.is_paused(pause_repo, pause_pr)):
        get_logger().info(
            f"Auto reviews paused for {pause_repo}#{pause_pr}; "
            f"skipping auto commands for {api_url=}")
        return
    if commands_conf in ("pr_commands", "review_commands") and get_settings().config.disable_auto_feedback:
        # auto commands for PR/review, and auto feedback is disabled
        get_logger().info(f"Auto feedback is disabled, skipping auto commands for PR {api_url=}")
        return
    if not should_process_pr_logic(body): # Here we already updated the configuration with the repo settings
        return {}
    commands = (
        get_pr_commands("github_app")
        if commands_conf == "pr_commands"
        else normalize_setting_list(get_settings().get(f"github_app.{commands_conf}"))
    )
    if not commands:
        get_logger().info(f"No {commands_conf} configured, skipping auto commands")
        return
    # Mark this request as automation-triggered for the duration of the auto
    # commands only, then restore the previous value so the flag cannot leak
    # into a later manual command handled by this process.
    previous_is_auto_command = get_settings().get("config.is_auto_command", False)
    get_settings().set("config.is_auto_command", True)
    # .shino-review.json strictness/statusCheck map to pr_reviewer overrides
    # for this run only; the request-scoped settings are restored in `finally` below.
    override_previous = _apply_repo_review_overrides(
        _repo_review_overrides(repo_cfg))
    provider = _check_run_provider(api_url)
    try:
        command_provider = get_git_provider_with_context(pr_url=api_url)
    except Exception as e:
        get_logger().warning(f"Cannot access the GitHub provider for cache reset, {api_url=}: {e}")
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
                get_logger().info(f"{commands_conf}. Performing auto command '{new_command}', for {api_url=}")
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
                    get_logger().warning(f"Command '{command}' reported success but recorded a failure")
                    command_succeeded = False
            except Exception as e:
                command_succeeded = False
                get_logger().error(f"Failed to perform command {command}: {e}")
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
        get_settings().set("config.is_auto_command", previous_is_auto_command)


from fastapi.responses import HTMLResponse
from starlette.responses import RedirectResponse


@router.get("/")
async def root():
    return {"status": "ok"}


_retrigger_auth_warned = False
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_INSTALLATIONS_FILENAME = "installations.json"
_installations_cache: dict | None = None


def _installations_path() -> Path:
    return repo_memory_root() / _INSTALLATIONS_FILENAME


def _load_installations() -> dict:
    """repo -> installation_id map learned from webhook payloads (cached)."""
    global _installations_cache
    if _installations_cache is not None:
        return _installations_cache
    data: dict = {}
    try:
        raw = json.loads(_installations_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = {str(k): int(v) for k, v in raw.items()
                    if isinstance(v, int) or str(v).isdigit()}
    except Exception:
        data = {}
    _installations_cache = data
    return data


def _record_installation(repo: str, installation_id) -> None:
    """Persist the repo -> installation_id pair carried by each webhook."""
    try:
        iid = int(installation_id)
    except (TypeError, ValueError):
        return
    if not repo or "/" not in repo or iid <= 0:
        return
    data = _load_installations()
    if data.get(repo) == iid:
        return
    data[repo] = iid
    _installations_cache = data
    try:
        path = _installations_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        get_logger().warning(f"Could not persist installation map: {e}")


def _resolve_retrigger_installation_id(repo: str) -> int | None:
    """Repo -> GitHub App installation id for /retrigger.

    Order: webhook-learned map, then a GitHub API lookup, then None — fail
    closed rather than retrigger under a guessed installation (confused-
    deputy risk under multi-install deployments).
    """
    known = _load_installations().get(repo)
    if known:
        return known
    owner, _, name = repo.partition("/")
    if not owner or not name:
        return None
    try:
        from github import Auth, GithubIntegration
        integration = GithubIntegration(auth=Auth.AppAuth(
            app_id=str(get_settings().github.app_id),
            private_key=get_settings().github.private_key))
        iid = int(getattr(integration.get_repo_installation(owner, name), "id", 0) or 0)
    except Exception as e:
        get_logger().warning(f"Installation lookup failed for {repo}: {e}")
        return None
    if iid > 0:
        _record_installation(repo, iid)
        return iid
    return None


def _retrigger_token() -> str | None:
    """Token required on /retrigger, only when RETRIGGER_TOKEN is set explicitly.

    The webhook secret is deliberately NOT a fallback: published review links
    cannot carry a secret, so falling back to it made every retrigger link
    return 403. Operators who want the endpoint locked down set RETRIGGER_TOKEN
    and append ``&token=`` to links themselves.
    """
    token = os.environ.get("RETRIGGER_TOKEN", "").strip()
    return token or None


def _retrigger_repo_allowed(repo: str) -> bool:
    if not _REPO_SLUG_RE.match(repo):
        return False
    allowed = [s.strip() for s in os.environ.get("AI_REVIEW_ALLOWED_REPOS", "").split(",") if s.strip()]
    return not allowed or repo in allowed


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
            import uvloop  # noqa: F401
            import httptools  # noqa: F401
            loop, http = "uvloop", "httptools"
        except ImportError:
            loop, http = None, None
    uvicorn.run(app, host=os.environ.get("PR_AGENT_HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "3000")), loop=loop, http=http)


if __name__ == '__main__':
    start()
