import time
from typing import Any

from pr_agent.servers.review_upgrade import repo_slug_from_url
from pr_agent.servers.utils import DefaultDictWithTimeout


def _find_agent_parent_comment(api_url: str, comment_id: int):
    """Walk a review-comment reply chain to the nearest PR-Agent comment.

    Returns ``(body, path)`` of the first ancestor carrying our markers, or
    ``(None, "")``. Bounded to ``repo_learnings.MAX_PARENT_HOPS`` fetches and
    fully fail-open — a missing provider method or API error just means no
    learning is recorded.
    """
    import pr_agent.servers.github_app as _ga
    from pr_agent.algo import repo_learnings
    try:
        provider = _ga.get_git_provider_with_context(pr_url=api_url)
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
        _ga.get_logger().warning(f"repo learning parent lookup failed: {type(e).__name__}: {e}")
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
    import pr_agent.servers.github_app as _ga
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
        provider = _ga.get_git_provider_with_context(pr_url=api_url)
        reaction_learnings.collect_reaction_signals(provider, api_url, repo_slug)
    except Exception as e:
        _ga.get_logger().warning(f"reaction learning poll skipped: {type(e).__name__}: {e}")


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
    import pr_agent.servers.github_app as _ga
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
        _ga.get_logger().warning(f"repo learning capture failed: {type(e).__name__}: {e}")
