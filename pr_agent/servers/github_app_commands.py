import json
import re
import time
from typing import Any

from pr_agent.algo import (
    ci_feedback,
    circuit_state,
    label_suggester,
    pr_pause_state,
    repo_review_config,
    review_run_store,
)
from pr_agent.servers.review_upgrade import repo_slug_from_url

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
    import pr_agent.servers.github_app as _ga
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
        _ga.get_logger().info("Ignoring learning command from bot author")
        return True
    # Learnings persist across reviews, so only users with a write-level
    # association may teach them — a random commenter must not be able to
    # poison the repo's review knowledge. author_association comes free in
    # the webhook payload; missing/unrecognized values fail closed.
    association = str(comment.get("author_association") or "").upper()
    if association not in _LEARNING_COMMAND_ASSOCIATIONS:
        _ga.get_logger().info(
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
        _ga.get_logger().warning(
            f"Learning command '{cmd}' failed: {type(e).__name__}: {e}")
        saved = False
    if saved:
        note = ("Got it — saved as a manual rule for future reviews."
                if cmd == "remember" else
                "Got it — marked as a false positive for future reviews.")
        try:
            provider.publish_comment(note)
        except Exception as e:
            _ga.get_logger().warning(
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
    import pr_agent.servers.github_app as _ga
    try:
        comments = provider.get_issue_comments()
    except Exception as e:
        _ga.get_logger().warning(f"Could not list issue comments: {type(e).__name__}: {e}")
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
    import pr_agent.servers.github_app as _ga
    try:
        sha = provider.get_pr_head_sha()
        if sha:
            return sha
    except AttributeError:
        pass
    except Exception as e:
        _ga.get_logger().warning(f"get_pr_head_sha failed: {type(e).__name__}: {e}")
    try:
        return str(provider.pr.head.sha or "")
    except Exception as e:
        _ga.get_logger().warning(f"Could not read PR head SHA: {type(e).__name__}: {e}")
        return ""


def _handle_checks_command(api_url: str, provider) -> None:
    """``/checks`` — summarize failed CI check runs for the PR head."""
    import pr_agent.servers.github_app as _ga
    head_sha = _provider_head_sha(provider)
    if not head_sha:
        _ga.get_logger().warning("/checks: no head SHA available")
        return
    repo, _ = _repo_pr_from_api_url(api_url)
    repo = repo or repo_slug_from_url(api_url)
    # Dedup: one summary per head SHA. A marker for the same SHA means the
    # thread already has this answer (or a recorded fetch error for it).
    try:
        bodies = _issue_comment_bodies(provider)
    except Exception as e:
        _ga.get_logger().warning(f"/checks dedup scan failed: {type(e).__name__}: {e}")
        bodies = []
    markers = (ci_feedback.checks_marker(head_sha),
               ci_feedback.checks_error_marker(head_sha))
    if any(marker in body for marker in markers for body in bodies):
        _ga.get_logger().info(f"/checks: summary for {head_sha[:7]} already posted")
        return
    if not hasattr(provider, "get_pr_check_runs"):
        _ga.get_logger().warning("/checks: provider does not support check runs")
        return
    try:
        payload = provider.get_pr_check_runs()
        summary = ci_feedback.summarize_check_runs(
            (payload or {}).get("check_runs"),
            (payload or {}).get("statuses"))
        text = ci_feedback.format_checks_comment(summary, head_sha, repo)
    except Exception as e:
        _ga.get_logger().warning(f"/checks fetch failed: {type(e).__name__}: {e}")
        text = ci_feedback.format_checks_error_comment(head_sha)
    try:
        provider.publish_comment(text)
    except Exception as e:
        _ga.get_logger().warning(f"/checks comment failed: {type(e).__name__}: {e}")


def _provider_pr_attr(provider, attr: str, default=""):
    try:
        value = getattr(getattr(provider, "pr", None), attr, default)
        return value if value is not None else default
    except Exception:
        return default


def _handle_labels_command(body: dict, api_url: str, provider) -> None:
    """``/labels`` — deterministic label suggestions for the PR."""
    import pr_agent.servers.github_app as _ga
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
        _ga.get_logger().warning(f"/labels: get_diff_files failed: {type(e).__name__}: {e}")
    if not file_paths:
        try:
            for f in provider.get_pr_file_paths() or []:
                name = getattr(f, "filename", None)
                if name:
                    file_paths.append(str(name))
        except Exception as e:
            _ga.get_logger().warning(f"/labels: get_pr_file_paths failed: {type(e).__name__}: {e}")
    commit_messages = ""
    try:
        commit_messages = str(provider.get_commit_messages() or "")[:2000]
    except Exception as e:
        _ga.get_logger().warning(f"/labels: get_commit_messages failed: {type(e).__name__}: {e}")
    labels = label_suggester.suggest_labels(
        title=title, body=pr_body, file_paths=file_paths,
        commit_messages=commit_messages)
    try:
        provider.publish_comment(label_suggester.format_labels_comment(labels))
    except Exception as e:
        _ga.get_logger().warning(f"/labels comment failed: {type(e).__name__}: {e}")


def _handle_info_command(body: dict, api_url: str,
                         comment_body: str, provider) -> bool | None:
    """Handle ``/checks`` and ``/labels`` comment commands.

    Returns True when the comment was an info command (handled or
    deliberately ignored), None when it is not one of ours. Failures are
    fail-open: a broken fetch posts a short notice, nothing raises.
    """
    import pr_agent.servers.github_app as _ga
    if not isinstance(comment_body, str):
        return None
    match = _INFO_COMMAND_RE.match(comment_body)
    if not match:
        return None
    comment = body.get("comment") or {}
    user = comment.get("user") or {}
    if str(user.get("type") or "").strip().lower() == "bot":
        _ga.get_logger().info("Ignoring info command from bot author")
        return True
    cmd = match.group("cmd").lower()
    try:
        if cmd == "checks":
            _handle_checks_command(api_url, provider)
        elif cmd == "labels":
            _handle_labels_command(body, api_url, provider)
    except Exception as e:
        _ga.get_logger().warning(f"Info command '{cmd}' failed: {type(e).__name__}: {e}")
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
    import pr_agent.servers.github_app as _ga
    repo, pr = _repo_pr_from_api_url(api_url)
    if not repo or pr is None:
        _ga.get_logger().warning(f"Pause command '{cmd}' without a repo+PR in {api_url=}")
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
        _ga.get_logger().warning(f"Pause command confirmation failed: {type(e).__name__}: {e}")


def _handle_rate_command(api_url: str, provider) -> None:
    """``/rate``|``/rate-limit``|``/limits``|``/quota`` — usage status comment."""
    import pr_agent.servers.github_app as _ga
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
        _ga.get_logger().warning(f"/rate circuit-state read failed: {type(e).__name__}: {e}")
    lines.append("- Circuit breakers: " + (
        ", ".join(open_models) if open_models else "none open"))
    runs = []
    if repo and pr is not None:
        try:
            runs = review_run_store.recent_runs_for_pr(
                repo, pr, limit=_RATE_RUN_LIMIT) or []
        except Exception as e:
            _ga.get_logger().warning(f"/rate run-store read failed: {type(e).__name__}: {e}")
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
        _ga.get_logger().warning(f"/rate comment failed: {type(e).__name__}: {e}")


def _repo_config_file(provider) -> str:
    """Best-effort name of the repo config file in effect, or "" when absent.

    Mirrors ``repo_review_config.load_repo_review_config``'s source order —
    a local checkout root is authoritative, otherwise the provider file API
    probes ``CONFIG_FILE_CANDIDATES``. Used only for the /repo-config presence
    note; the resolved config itself comes from the loader.
    """
    import pr_agent.servers.github_app as _ga
    try:
        root = repo_review_config._local_repo_root(provider)
        if root is not None:
            found = repo_review_config._read_local_config(root)
            return found[0] if found else ""
    except Exception as e:
        _ga.get_logger().debug(f"/repo-config local-root probe failed: {type(e).__name__}: {e}")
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
    import pr_agent.servers.github_app as _ga
    repo, _ = _repo_pr_from_api_url(api_url)
    repo = repo or repo_slug_from_url(api_url)
    filename = _ga._repo_config_file(provider)
    try:
        cfg = repo_review_config.load_repo_review_config(repo, provider)
    except Exception as e:
        _ga.get_logger().warning(f"/repo-config load failed: {type(e).__name__}: {e}")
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
        _ga.get_logger().warning(f"/repo-config comment failed: {type(e).__name__}: {e}")


def _agent_thread_ids(provider) -> list[str]:
    """Unresolved review-thread IDs authored by this app (bounded, fail-open)."""
    import pr_agent.servers.github_app as _ga
    ids: list[str] = []
    lister = getattr(provider, "agent_review_thread_ids", None)
    try:
        if callable(lister):
            result = lister(max_threads=_RESOLVE_MAX_THREADS)
            if isinstance(result, (list, tuple)):
                ids.extend(str(t) for t in result if t)
    except Exception as e:
        _ga.get_logger().warning(f"/resolve thread listing failed: {type(e).__name__}: {e}")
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
                _ga.get_logger().warning(
                    f"/resolve thread iteration failed: {type(e).__name__}: {e}")
    return ids[:_RESOLVE_MAX_THREADS]


def _handle_resolve_command(api_url: str, provider) -> None:
    """``/resolve`` — resolve this app's open inline review threads."""
    import pr_agent.servers.github_app as _ga
    resolver = getattr(provider, "resolve_review_threads", None)
    if not callable(resolver):
        _ga.get_logger().warning("/resolve: provider does not support thread resolution")
        return
    ids = _agent_thread_ids(provider)
    if not ids:
        try:
            provider.publish_comment("No open review threads from this app to resolve.")
        except Exception as e:
            _ga.get_logger().warning(f"/resolve comment failed: {type(e).__name__}: {e}")
        return
    try:
        count = resolver(ids, max_threads=_RESOLVE_MAX_THREADS)
    except Exception as e:
        _ga.get_logger().warning(f"/resolve failed: {type(e).__name__}: {e}")
        count = 0
    try:
        provider.publish_comment(
            f"✅ Resolved {count} of {len(ids)} open review thread(s) from this app.")
    except Exception as e:
        _ga.get_logger().warning(f"/resolve comment failed: {type(e).__name__}: {e}")


def _handle_state_command(body: dict, api_url: str,
                          comment_body: str, provider) -> bool | None:
    """Handle the local deterministic state/info commands above.

    Returns True when the comment was one of ours (handled or deliberately
    ignored), None otherwise. State-changing commands fail closed on a
    missing ``author_association``; bot authors are always ignored.
    """
    import pr_agent.servers.github_app as _ga
    if not isinstance(comment_body, str):
        return None
    match = _STATE_COMMAND_RE.match(comment_body)
    if not match:
        return None
    comment = body.get("comment") or {}
    user = comment.get("user") or {}
    if str(user.get("type") or "").strip().lower() == "bot":
        _ga.get_logger().info("Ignoring state command from bot author")
        return True
    cmd = match.group("cmd").lower()
    if cmd in ("pause", "ignore", "resume", "resolve"):
        association = str(comment.get("author_association") or "").upper()
        if association not in _LEARNING_COMMAND_ASSOCIATIONS:
            _ga.get_logger().info(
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
        _ga.get_logger().warning(f"State command '{cmd}' failed: {type(e).__name__}: {e}")
    return True


def _repo_pr_from_api_url(api_url: str) -> tuple[str, int | None]:
    """Extract ``(owner/repo, pr_number)`` from a ``/repos/{repo}/pulls/{n}`` URL."""
    match = re.search(r"/repos/([^/]+/[^/]+)/pulls/(\d+)", api_url or "")
    if not match:
        return "", None
    return match.group(1), int(match.group(2))
