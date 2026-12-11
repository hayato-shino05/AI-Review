from __future__ import annotations

import datetime as _dt
import re

AZURE_DEVOPS_AVAILABLE = True
ADO_APP_CLIENT_DEFAULT_ID = "499b84ac-1321-427f-aa17-267ca6975798/.default"
AZURE_AGENT_RESPONSE_MARKER = "<!-- pr-agent-response -->"
AZURE_AGENT_PROGRESS_MARKER = "<!-- pr-agent-progress -->"
MAX_PR_DESCRIPTION_AZURE_LENGTH = 4000-1
_FALLBACK_SUGGESTION_PATH_RE = re.compile(
    r"^`(?P<path>[^`]+)` \(lines (?P<start>\d+)-(?P<end>\d+)\)",
    re.MULTILINE,
)
_SUGGESTIONS_HEADER_PREFIX = "## PR Code Suggestions"
_FALLBACK_SUGGESTIONS_HEADER = "## Unanchored Code Suggestions"


def _is_not_found_error(error: Exception) -> bool:
    status_code = getattr(error, "status_code", None)
    if status_code is None:
        response = getattr(error, "response", None)
        status_code = getattr(response, "status_code", None)
    if status_code is not None:
        return status_code == 404
    if getattr(error, "type_key", None) == "GitItemNotFoundException":
        return True
    return re.search(r"\b404\b", str(error)) is not None


def _is_code_suggestion_body(body: str) -> bool:
    return "```suggestion" in body or "```diff" in body


try:
    # noinspection PyUnresolvedReferences
    from azure.devops.connection import Connection  # noqa: F401  (availability probe / SDK gateway)

    # noinspection PyUnresolvedReferences
    from azure.devops.released.git import (  # noqa: F401  (availability probe / SDK gateway)
        Comment,
        CommentPosition,
        CommentThread,
        CommentThreadContext,
        GitClient,
        GitPullRequest,
        GitVersionDescriptor,
    )
    from azure.devops.released.work_item_tracking import WorkItemTrackingClient  # noqa: F401

    # noinspection PyUnresolvedReferences
    from azure.identity import DefaultAzureCredential  # noqa: F401
    from msrest.authentication import BasicAuthentication  # noqa: F401
except ImportError:
    AZURE_DEVOPS_AVAILABLE = False


def _to_naive_utc(dt):
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(_dt.UTC).replace(tzinfo=None)
    return dt


class _AzureCommitInner:
    def __init__(self, raw):
        self.message = getattr(raw, "comment", "") or ""
        author = getattr(raw, "author", None)
        author_date = _to_naive_utc(getattr(author, "date", None)) if author else None
        self.author = type("_AzureAuthor", (), {"date": author_date})()


class _AzureCommitAdapter:
    """Mimics PyGithub `Commit` shape (.sha, .commit.author.date, .commit.message, .parents)."""

    def __init__(self, raw):
        self.sha = raw.commit_id
        self.commit_id = raw.commit_id
        self.commit = _AzureCommitInner(raw)
        self.parents = list(getattr(raw, "parents", None) or [])


def _get_azure_change_path(change):
    try:
        item = change["item"]
    except (KeyError, TypeError):
        item = getattr(change, "item", None)
        if item is None:
            additional = getattr(change, "additional_properties", None) or {}
            item = additional.get("item") or {}

    if isinstance(item, dict):
        if item.get("gitObjectType", item.get("git_object_type")) == "tree":
            return None
        return item.get("path")

    if getattr(item, "git_object_type", getattr(item, "gitObjectType", None)) == "tree":
        return None
    return getattr(item, "path", None)


def _get_azure_change_old_path(change):
    additional = getattr(change, "additional_properties", None)
    if not isinstance(additional, dict):
        additional = {}

    for attribute, serialized_attribute in (
        ("original_path", "originalPath"),
        ("source_server_item", "sourceServerItem"),
    ):
        values = (
            getattr(change, attribute, None),
            getattr(change, serialized_attribute, None),
            additional.get(serialized_attribute),
            additional.get(attribute),
        )
        for value in values:
            if isinstance(value, str) and value.strip():
                return value
    return None


def _get_azure_change_type(change):
    additional = getattr(change, "additional_properties", None)
    if not isinstance(additional, dict):
        additional = {}

    for value in (
        getattr(change, "change_type", None),
        getattr(change, "changeType", None),
        additional.get("changeType"),
        additional.get("change_type"),
    ):
        if isinstance(value, str) and value.strip():
            return value
    return "Unknown"
