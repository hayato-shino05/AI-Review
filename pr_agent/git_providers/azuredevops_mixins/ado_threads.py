from __future__ import annotations

import datetime as _dt
from collections.abc import Iterator
from types import SimpleNamespace

from pr_agent.algo.comment_identity import (
    PRCodeSuggestionsIdentity,
    comment_matches_any_identity,
    comment_matches_identity,
)
from pr_agent.algo.inline_comment_dedup import (
    KEY_ISSUE_LOCATION_MARKER_RE,
    code_fingerprint,
    extract_suggestion_code,
    full_body_fingerprint,
)
from pr_agent.config_loader import get_settings
from pr_agent.git_providers.git_provider import (
    DISCUSSION_CONTEXT_MAX_MESSAGE_CHARS,
    DISCUSSION_CONTEXT_MAX_REPLIES,
    CodeSuggestionThread,
)
from pr_agent.log import get_logger

from .ado_shared import (
    AZURE_AGENT_PROGRESS_MARKER,
    AZURE_AGENT_RESPONSE_MARKER,
    _FALLBACK_SUGGESTION_PATH_RE,
    _is_code_suggestion_body,
    _to_naive_utc,
)

try:
    # noinspection PyUnresolvedReferences
    from azure.devops.released.git import Comment, CommentThread, CommentThreadContext, GitVersionDescriptor
except ImportError:
    pass


class ThreadsMixin:
    def reply_to_comment_from_comment_id(self, thread_id: int, body: str, is_temporary: bool = False) -> Comment:
        return self.reply_to_thread(thread_id, body, is_temporary)

    def get_persistent_comment_bodies(self) -> list[str]:
        bodies = list(getattr(self, "_published_inline_comment_bodies", []))
        for thread in self._get_threads():
            comments = self._value(thread, "comments") or []
            content = self._value(comments[0], "content") if comments else None
            if isinstance(content, str) and content and content not in bodies:
                bodies.append(content)
        return bodies

    def get_agent_mention_aliases(self) -> set[str]:
        aliases = set()
        configured = get_settings().get("azure_devops_server.agent_identity", "")
        if isinstance(configured, str):
            configured = [configured]
        if isinstance(configured, (list, tuple, set)):
            aliases.update(value.strip() for value in configured if isinstance(value, str) and value.strip())
        if aliases:
            return aliases

        for thread in self._get_threads():
            for comment in self._value(thread, "comments") or []:
                content = self._value(comment, "content") or ""
                if not self._is_agent_comment(content):
                    continue
                author = self._value(comment, "author")
                for attribute, serialized_attribute in (
                    ("id", None),
                    ("display_name", "displayName"),
                    ("unique_name", "uniqueName"),
                ):
                    value = self._value(author, attribute, serialized_attribute)
                    if isinstance(value, str) and value.strip():
                        aliases.add(value.strip())
        return aliases

    @classmethod
    def _is_agent_comment(cls, content: str) -> bool:
        if not isinstance(content, str):
            return False
        if AZURE_AGENT_RESPONSE_MARKER in content:
            return True
        return comment_matches_any_identity(content.lstrip(), cls._AGENT_COMMENT_IDENTIFIERS)

    def _iter_code_suggestion_threads(self) -> Iterator[CodeSuggestionThread]:
        verify_author = bool(self._configured_stable_agent_identities())
        for thread in reversed(self._get_threads()):
            comments = self._value(thread, "comments") or []
            if not comments:
                continue
            root_body = self._value(comments[0], "content")
            if not isinstance(root_body, str) or not _is_code_suggestion_body(root_body):
                continue
            yield self._parse_inline_thread(thread, comments, verify_author)

    def _iter_review_threads(self) -> Iterator[CodeSuggestionThread]:
        verify_author = bool(self._configured_stable_agent_identities())
        default_status = get_settings().azure_devops.get("default_comment_status", "closed")
        for thread in reversed(self._get_threads()):
            comments = self._value(thread, "comments") or []
            if not comments:
                continue
            root_body = self._value(comments[0], "content")
            if not isinstance(root_body, str) or not KEY_ISSUE_LOCATION_MARKER_RE.search(root_body):
                continue
            if (self._value(thread, "is_deleted", "isDeleted")
                    or self._value(comments[0], "is_deleted", "isDeleted")
                    or self._value(comments[0], "parent_comment_id", "parentCommentId") not in (None, 0)):
                continue
            # Azure does not identify the status-changing actor. Infer a dismissal only when
            # it differs from the current creation default; historical defaults are unavailable.
            status = self._value(thread, "status")
            if status not in ("wontFix", "byDesign") or status == default_status:
                continue
            review_comments = [comments[0]] + [
                comment for comment in comments[1:]
                if not self._value(comment, "is_deleted", "isDeleted")
                and self._value(comment, "comment_type", "commentType") not in ("system", 3)
            ]
            parsed = self._parse_inline_thread(thread, review_comments, verify_author)
            if (parsed.authored_by_agent is not True
                    or not isinstance(parsed.file, str) or not parsed.file.strip().lstrip("/")
                    or self._suggestion_range_anchor(parsed.start_line, parsed.end_line) is None):
                continue
            parsed.status = "resolved"
            yield parsed

    def _parse_inline_thread(self, thread, comments: list, verify_author: bool) -> CodeSuggestionThread:
        """Extract shared Azure fields from a selected thread and its selected comments."""
        authored_by_agent = None
        if verify_author:
            try:
                authored_by_agent = self.is_comment_authored_by_pr_agent(comments[0])
            except RuntimeError:
                authored_by_agent = None
        replies = []
        for comment in comments[1:]:
            message = self._value(comment, "content")
            if not isinstance(message, str) or AZURE_AGENT_PROGRESS_MARKER in message:
                continue
            author = self._value(comment, "author")
            author_name = (self._value(author, "display_name", "displayName")
                           or self._value(author, "unique_name", "uniqueName"))
            replies.append((author_name, message.replace(AZURE_AGENT_RESPONSE_MARKER, "")))
        context = self._value(thread, "thread_context", "threadContext")
        start_position = self._value(context, "right_file_start", "rightFileStart")
        end_position = self._value(context, "right_file_end", "rightFileEnd") or start_position
        return CodeSuggestionThread(
            thread_id=self._value(thread, "id"),
            status=self._value(thread, "status"),
            file=self._value(context, "file_path", "filePath"),
            start_line=self._value(start_position, "line"),
            end_line=self._value(end_position, "line"),
            suggestion=self._value(comments[0], "content"),
            replies=replies,
            authored_by_agent=authored_by_agent,
        )

    def get_existing_inline_comment_fingerprints(self) -> set[str]:
        fingerprints = set()
        for thread in self._get_threads():
            context = self._value(thread, "thread_context", "threadContext")
            path = self._value(context, "file_path", "filePath")
            start_position = self._value(context, "right_file_start", "rightFileStart")
            end_position = self._value(context, "right_file_end", "rightFileEnd") or start_position
            start_line = self._value(start_position, "line")
            end_line = self._value(end_position, "line")
            anchor = self._suggestion_range_anchor(start_line, end_line)
            comments = self._value(thread, "comments") or []
            content = self._value(comments[0], "content") if comments else None
            if not isinstance(content, str):
                continue
            if isinstance(path, str) and path and anchor:
                if not _is_code_suggestion_body(content):
                    continue
                self._add_suggestion_fingerprints(fingerprints, path, anchor, content)
                continue
            if (not _is_code_suggestion_body(content) and not comment_matches_identity(
                    content, PRCodeSuggestionsIdentity.UNANCHORED.value)):
                continue
            for section in content.split("\n\n---\n\n"):
                match = _FALLBACK_SUGGESTION_PATH_RE.search(section)
                if match:
                    fallback_anchor = self._suggestion_range_anchor(
                        int(match["start"]), int(match["end"])
                    )
                    self._add_suggestion_fingerprints(
                        fingerprints, match["path"], fallback_anchor,
                        self._fallback_suggestion_body(section, match)
                    )
        return fingerprints

    @staticmethod
    def _suggestion_range_anchor(start_line, end_line) -> str | None:
        if (not isinstance(start_line, int) or isinstance(start_line, bool)
                or not isinstance(end_line, int) or isinstance(end_line, bool)
                or start_line < 1 or end_line < start_line):
            return None
        return f"{start_line}-{end_line}"

    @staticmethod
    def _add_suggestion_fingerprints(fingerprints: set[str], path: str, anchor: str, body: str):
        path = path.lstrip("/")
        fingerprints.add(full_body_fingerprint(path, anchor, body))
        code_fp = code_fingerprint(path, anchor, body)
        if code_fp is not None:
            fingerprints.add(code_fp)

    @staticmethod
    def _value(value, attribute: str, serialized_attribute: str | None = None):
        if isinstance(value, dict):
            return value.get(serialized_attribute or attribute)
        return getattr(value, attribute, None)

    @staticmethod
    def _stable_id_sort_key(value):
        if value is None:
            return (0, "")
        text = str(value).strip()
        if not text:
            return (0, "")
        try:
            return (2, int(text))
        except (TypeError, ValueError):
            return (1, text.casefold())

    @classmethod
    def _comment_latest_timestamp(cls, comment):
        timestamps = []
        for attribute, serialized_attribute in (
            ("published_date", "publishedDate"),
            ("last_updated_date", "lastUpdatedDate"),
        ):
            value = cls._value(comment, attribute, serialized_attribute)
            if isinstance(value, str):
                value = value.strip()
                if value.endswith("Z"):
                    value = value[:-1] + "+00:00"
                try:
                    value = _dt.datetime.fromisoformat(value)
                except ValueError:
                    continue
            if isinstance(value, _dt.datetime):
                value = _to_naive_utc(value)
                if value is not None:
                    timestamps.append(value)
        return max(timestamps, default=_dt.datetime.min)

    def _get_threads(self):
        threads = getattr(self, "_threads_cache", None)
        if threads is None:
            threads = list(self.azure_devops_client.get_threads(
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
                project=self.workspace_slug,
            ) or [])
            self._threads_cache = threads
        return threads

    def get_recent_inline_comment_bodies(self) -> list[str]:
        return list(getattr(self, "_published_inline_comment_bodies", []))

    def get_review_thread_comments(self, comment_id: int) -> list[dict]:
        try:
            thread = self.azure_devops_client.get_pull_request_thread(
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
                thread_id=comment_id,
                project=self.workspace_slug,
            )
        except Exception as e:
            get_logger().warning(f"Failed to read Azure DevOps thread {comment_id}: {e}")
            return []

        thread_comments = list(self._value(thread, "comments") or [])
        if len(thread_comments) > DISCUSSION_CONTEXT_MAX_REPLIES + 1:
            thread_comments = thread_comments[:1] + thread_comments[-DISCUSSION_CONTEXT_MAX_REPLIES:]

        comments = []
        for comment in thread_comments:
            content = self._value(comment, "content")
            if not isinstance(content, str) or AZURE_AGENT_PROGRESS_MARKER in content:
                continue
            content = content.replace(AZURE_AGENT_RESPONSE_MARKER, "").strip()
            content = content[:DISCUSSION_CONTEXT_MAX_MESSAGE_CHARS]
            author = self._value(comment, "author")
            author_name = (self._value(author, "display_name", "displayName")
                           or self._value(author, "unique_name", "uniqueName")
                           or "Unknown")
            comments.append(SimpleNamespace(
                id=self._value(comment, "id"),
                body=content,
                author=author,
                user=SimpleNamespace(login=author_name),
            ))
        return comments

    def reconcile_code_suggestion_threads(self) -> int:
        if not get_settings().get("config.persistent_inline_comments", False):
            return 0

        head = getattr(getattr(self.pr, "last_merge_commit", None), "commit_id", None)
        if not head:
            return 0

        file_lines = {}
        fixed = 0
        for thread in self._get_threads():
            if str(self._value(thread, "status") or "").lower() not in {"active", "closed"}:
                continue
            context = self._value(thread, "thread_context", "threadContext")
            path = self._value(context, "file_path", "filePath")
            position = self._value(context, "right_file_start", "rightFileStart")
            start = self._value(position, "line")
            if (not isinstance(path, str) or not path or not isinstance(start, int)
                    or isinstance(start, bool) or start < 1):
                continue
            comments = self._value(thread, "comments") or []
            body = next((self._value(comment, "content") for comment in comments
                         if isinstance(self._value(comment, "content"), str)
                         and self._value(comment, "content")), None)
            if not isinstance(body, str) or "<!-- pr-agent-dedup-code:" not in body:
                continue
            suggestion_code = extract_suggestion_code(body)
            if not suggestion_code or not suggestion_code.strip():
                continue

            if path not in file_lines:
                try:
                    version = GitVersionDescriptor(version=head, version_type="commit")
                    item = self.azure_devops_client.get_item(
                        repository_id=self.repo_slug,
                        path=path,
                        project=self.workspace_slug,
                        version_descriptor=version,
                        download=False,
                        include_content=True,
                    )
                    content = getattr(item, "content", None)
                    if not isinstance(content, str):
                        raise TypeError("Azure DevOps returned non-string file content")
                    file_lines[path] = content.splitlines()
                except Exception as e:
                    get_logger().warning(f"Failed to read {path} while reconciling code suggestions: {e}")
                    file_lines[path] = None
            lines = file_lines[path]
            if lines is None:
                continue
            suggested_lines = suggestion_code.splitlines()
            if lines[start - 1:start - 1 + len(suggested_lines)] != suggested_lines:
                continue
            thread_id = self._value(thread, "id")
            if thread_id is not None and self.set_thread_status(thread_id, "fixed"):
                fixed += 1
        return fixed

    def get_issue_comments(self) -> list[Comment]:
        comment_list = []
        for thread in self._get_threads():
            thread_id = self._value(thread, "id")
            for comment in self._value(thread, "comments") or []:
                content = self._value(comment, "content")
                if not content or comment in comment_list:
                    continue
                if isinstance(comment, dict):
                    comment["body"] = content
                    comment["thread_id"] = thread_id
                else:
                    comment.body = content
                    comment.thread_id = thread_id
                comment_list.append(comment)

        comment_list.sort(
            key=lambda comment: (
                self._comment_latest_timestamp(comment),
                self._stable_id_sort_key(self._value(comment, "id")),
                self._stable_id_sort_key(self._value(comment, "thread_id")),
            ),
            reverse=True,
        )
        return comment_list

    def get_issue_comments_newest_first(self):
        return list(self.get_issue_comments())

    def add_eyes_reaction(self, issue_comment_id: int, disable_eyes: bool = False) -> int | None:
        return None

    def remove_reaction(self, issue_comment_id: int, reaction_id: int) -> bool:
        return True

    def set_thread_status(self, thread_id: int, status: str) -> bool:
        try:
            self.azure_devops_client.update_thread(
                CommentThread(status=status), self.repo_slug, self.pr_num, thread_id, self.workspace_slug
            )
            self._threads_cache = None
            return True
        except Exception as e:
            get_logger().exception(f"Failed to set thread status, error: {e}")
            return False

    def resolve_comment_thread(self, comment_id: int) -> bool:
        return self.set_thread_status(comment_id, "closed")

    def reply_to_thread(self, thread_id: int, body: str, is_temporary: bool = False) -> Comment:
        try:
            content = body if AZURE_AGENT_RESPONSE_MARKER in body else f"{body}\n\n{AZURE_AGENT_RESPONSE_MARKER}"
            if is_temporary and AZURE_AGENT_PROGRESS_MARKER not in content:
                content = f"{content}\n{AZURE_AGENT_PROGRESS_MARKER}"
            comment = Comment(content=content)
            response = self.azure_devops_client.create_comment(
                comment, self.repo_slug, self.pr_num, thread_id, self.workspace_slug
            )
            self._threads_cache = None
            response.thread_id = thread_id
            if is_temporary:
                self.temp_comments.append(response)
            return response
        except Exception as e:
            get_logger().exception(f"Failed to reply to thread, error: {e}")
            if not is_temporary:
                raise

    def get_thread_context(self, thread_id: int) -> CommentThreadContext:
        try:
            thread = self.azure_devops_client.get_pull_request_thread(
                self.repo_slug, self.pr_num, thread_id, self.workspace_slug
            )
            return thread.thread_context
        except Exception as e:
            get_logger().exception(f"Failed to set thread status, error: {e}")
