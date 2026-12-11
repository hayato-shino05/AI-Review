import re
from typing import Any

from pr_agent.algo import pr_processing, repo_review_config, review_run_store
from pr_agent.servers.github_app_commands import (
    _provider_pr_attr,
    _repo_pr_from_api_url,
)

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


# The check run each automatic command publishes its output to when `github.publish_as_check_run`
# is on, keyed by command and valued by the `name` the tool passes to `_publish_check_run`.
_AUTO_COMMAND_CHECK_RUNS = {"describe": "describe", "review": "review", "improve": "suggestions"}


def _auto_command_check_run(command) -> tuple[str, str | None]:
    """The command's leading token and the check run its tool publishes to, if any."""
    tokens = command if isinstance(command, list) else str(command).split()
    action = tokens[0] if tokens else ""
    return action, _AUTO_COMMAND_CHECK_RUNS.get(action.lstrip("/").lower())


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
    import pr_agent.servers.github_app as _ga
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
            _ga.get_logger().warning(
                f"autoEffort file-count fetch failed: {type(e).__name__}: {e}")
    return lines, files


def _auto_effort_preset_args(provider, repo_cfg: dict) -> list[str]:
    """``--pr_reviewer.*`` args for the PR-size-chosen preset, or ``[]``.

    Only runs when the repo opted in via ``autoEffort``; ``standard``
    (the common middle case) yields no args so defaults apply untouched.
    """
    import pr_agent.servers.github_app as _ga
    try:
        if (repo_cfg or {}).get("autoEffort") is not True:
            return []
        lines, files = _pr_size_for_auto_effort(provider)
        preset = repo_review_config.auto_effort_preset(lines, files)
        return repo_review_config.preset_to_args(preset)
    except Exception as e:
        _ga.get_logger().warning(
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
    import pr_agent.servers.github_app as _ga
    try:
        repo = ""
        if body:
            repo = (body.get("repository") or {}).get("full_name") or ""
        if not repo:
            repo = _repo_pr_from_api_url(api_url)[0]
        return repo_review_config.load_repo_review_config(repo, api_url)
    except Exception as e:
        _ga.get_logger().warning(
            f"Repo review config load failed for {api_url=}: {type(e).__name__}: {e}")
        return {}


def _apply_repo_review_overrides(overrides: dict) -> dict:
    """Set ``pr_reviewer.*`` overrides on the request-scoped settings.

    Returns ``{setting_key: previous_value}`` for restoration; the webhook
    request's settings are already a per-request copy, but restoring keeps
    coalesced reruns and in-process callers honest.
    """
    import pr_agent.servers.github_app as _ga
    previous = {}
    settings = _ga.get_settings()
    for key, value in (overrides or {}).items():
        setting_key = f"pr_reviewer.{key}"
        try:
            previous[setting_key] = settings.get(setting_key)
            settings.set(setting_key, value)
        except Exception as e:
            _ga.get_logger().warning(
                f"Failed to apply repo review override {setting_key}={value}: {e}")
    return previous


def _restore_repo_review_overrides(previous: dict) -> None:
    import pr_agent.servers.github_app as _ga
    settings = _ga.get_settings()
    for setting_key, value in (previous or {}).items():
        try:
            settings.set(setting_key, value)
        except Exception as e:
            _ga.get_logger().warning(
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
    import pr_agent.servers.github_app as _ga
    try:
        repo, pr = _repo_pr_from_api_url(api_url)
        if not repo or pr is None:
            return
        if provider is None:
            provider = _ga.get_git_provider_with_context(pr_url=api_url)
        head_getter = getattr(provider, "get_pr_head_sha", None)
        head_sha = head_getter() if callable(head_getter) else ""
        if not head_sha:
            return
        pr_processing.record_reviewed_head(repo, pr, head_sha)
    except Exception as e:
        _ga.get_logger().warning(
            f"Failed to record reviewed head SHA for {api_url=}: {type(e).__name__}: {e}")


def _delta_review_base_sha(api_url: str, provider) -> str:
    """Last reviewed head SHA to delta-scope a push retrigger against, or "".

    Returns "" — meaning "review the full diff" — when the feature flag is
    off, no watermark exists, the head is unresolvable, or the stored SHA is
    already the current head.
    """
    import pr_agent.servers.github_app as _ga
    try:
        if not _ga.get_settings().get("github_app.delta_review_enabled", False):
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
        _ga.get_logger().warning(f"Delta review base lookup failed for {api_url=}: {type(e).__name__}: {e}")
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
    import pr_agent.servers.github_app as _ga
    if not api_url:
        return False
    if not repo or pr is None:
        repo, pr = _repo_pr_from_api_url(api_url)
    if provider is None or not repo or pr is None:
        return False
    try:
        status = review_run_store.alert_status(repo, pr)
    except Exception as e:
        _ga.get_logger().warning(f"Failure-alert status unavailable: {type(e).__name__}: {e}")
        status = {"consecutive_failures": 0, "alert_due": False, "last_error": None}
    consecutive = int(status.get("consecutive_failures") or 0)
    aggregate = consecutive >= review_run_store.FAILURE_ALERT_THRESHOLD
    if aggregate and not status.get("alert_due"):
        _ga.get_logger().info(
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
        _ga.get_logger().warning(f"Review failure notice failed: {type(e).__name__}: {e}")
        return False
    if aggregate:
        try:
            review_run_store.mark_alert_posted(repo, pr)
        except Exception as e:
            _ga.get_logger().warning(f"Failed to mark failure alert posted: {type(e).__name__}: {e}")
    return True


def _publish_retrigger_failure(api_url: str, repo: str, pr: int) -> None:
    """Post a visible failure notice when a retriggered review dies silently.

    Retriggers have no comment thread of their own, so without this a failed
    review leaves the PR looking untouched — indistinguishable from success.
    """
    import pr_agent.servers.github_app as _ga
    try:
        provider = _ga.get_git_provider_with_context(pr_url=api_url)
        _route_failure_notice(
            api_url, provider,
            "⚠️ The AI review failed to run (model/provider error). "
            "Use the Retrigger link in the latest review to try again.",
            repo=repo, pr=pr)
    except Exception as e:
        _ga.get_logger().warning(f"Retrigger failure notice failed: {type(e).__name__}: {e}")


def _publish_auto_command_failure(provider, failed_commands, api_url: str = "") -> None:
    """Post one visible notice when auto commands fail without a check-run signal.

    Auto commands have no triggering comment to react to, and with
    ``github.publish_as_check_run`` off a failed command otherwise leaves the
    PR looking untouched — indistinguishable from "nothing was configured".
    """
    import pr_agent.servers.github_app as _ga
    if not _ga.get_settings().config.publish_output:
        return
    actions = ", ".join(_auto_command_check_run(command)[0] for command in failed_commands)
    _route_failure_notice(
        api_url, provider,
        f"⚠️ PR-Agent auto commands failed to run: {actions}. "
        "Check the server logs or retrigger the review.")
