import json

from github import GithubException, GithubObject
from requests.exceptions import RequestException

from pr_agent.algo.inline_comment_dedup import KEY_ISSUE_LOCATION_MARKER_RE
from pr_agent.git_providers.git_provider import CodeSuggestionThread
from pr_agent.log import get_logger


def _review_comment_root_id(comment) -> int:
    # Read the list response through the base getter: the completable raw_data getter
    # fetches the comment again. Reading in_reply_to_id also fetches root comments,
    # because GitHub omits that field on roots.
    payload = GithubObject.raw_data.fget(comment)
    return payload.get("in_reply_to_id") or comment.id


class ThreadsMixin:
    def get_review_thread_comments(self, comment_id: int) -> list[dict]:
        """
        Retrieves all comments in the same thread as the given comment.

        Args:
            comment_id: Review comment ID

        Returns:
            List of comments in the same thread
        """
        try:
            # Fetch the review comments once, including all pages.
            all_comments = self._get_pr_review_comments()

            # Find the target comment by ID
            target_comment = next((c for c in all_comments if c.id == comment_id), None)
            if not target_comment:
                return []

            # Get root comment id
            root_comment_id = _review_comment_root_id(target_comment)
            # Build the thread - include the root comment and all replies to it
            thread_comments = [
                c for c in all_comments if
                _review_comment_root_id(c) == root_comment_id
            ]


            return thread_comments

        except (GithubException, RequestException, AttributeError) as e:
            get_logger().exception("Failed to get review comments for an inline ask command",
                                   artifact={"comment_id": comment_id, "error": e})
            return []

    def _post_graphql(self, query: str) -> tuple[int, dict, str]:
        """POST a GraphQL document and return PyGithub's raw ``(status, headers, body)``.

        PyGithub resolves a relative path under the REST prefix, so "/graphql" becomes "/api/v3/graphql"
        on GitHub Enterprise Server. ``graphql_url`` is the endpoint PyGithub derives from ``base_url``
        instead: "/api/graphql" there and "/graphql" on github.com.
        """
        requester = self.github_client._Github__requester
        return requester.requestJson("POST", requester.graphql_url, input={"query": query})

    def _review_thread_nodes(self, *, root_only: bool = False, root_details: bool = False):
        """List review threads, optionally fetching only their root comment IDs.

        ``root_details`` fetches the first comment's path/lines/body/author so
        callers can match a thread back to a review finding; it implies
        ``root_only`` (one comment per thread).
        """
        owner, repo_name = self.repo.split("/")
        cursor = None
        comment_fields = (
            "id databaseId path line originalLine startLine originalStartLine body author { login }"
            if root_details else "id"
        )
        query = f"""
        query($owner: String!, $repo: String!, $number: Int!, $cursor: String, $comment_limit: Int!) {{
            repository(owner: $owner, name: $repo) {{
                pullRequest(number: $number) {{
                    reviewThreads(first: 100, after: $cursor) {{
                        pageInfo {{ hasNextPage endCursor }}
                        nodes {{
                            id
                            isResolved
                            resolvedBy {{ login }}
                            comments(first: $comment_limit) {{
                                nodes {{ {comment_fields} }}
                            }}
                        }}
                    }}
                }}
            }}
        }}
        """
        comment_limit = 1 if (root_only or root_details) else 100
        while True:
            _, response = self.github_client._Github__requester.graphql_query(
                query, {
                    "owner": owner, "repo": repo_name, "number": self.pr_num, "cursor": cursor,
                    "comment_limit": comment_limit,
                }
            )
            review_threads = (response.get("data", {}).get("repository", {})
                              .get("pullRequest", {}).get("reviewThreads", {}))
            yield from review_threads.get("nodes") or []
            page_info = review_threads.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break
            cursor = page_info.get("endCursor")
            if not cursor:
                raise RuntimeError("Review thread pagination has no end cursor")

    def _iter_review_threads(self):
        """Yield human-resolved PR-Agent key issues for the previous-findings context."""
        agent_login = self._agent_login()
        if not agent_login or self._deployment_type() not in {"user", "app"}:
            return
        threads = []
        for thread in self._review_thread_nodes():
            resolved_by = (thread.get("resolvedBy") or {}).get("login")
            if (thread.get("isResolved") is True and isinstance(resolved_by, str)
                    and resolved_by.strip() and resolved_by.casefold() != agent_login.casefold()):
                threads.append(thread)
        if not threads:
            return
        comments = self._get_pr_review_comments()
        by_node_id = {getattr(comment, "node_id", None): comment for comment in comments}
        for thread in reversed(threads):
            nodes = (thread.get("comments") or {}).get("nodes") or []
            if not nodes:
                continue
            root = by_node_id.get(nodes[0].get("id"))
            body = getattr(root, "body", None)
            if not isinstance(body, str) or not KEY_ISSUE_LOCATION_MARKER_RE.search(body):
                continue
            try:
                if not self.is_comment_authored_by_pr_agent(root):
                    continue
            except RuntimeError:
                continue
            path = getattr(root, "path", None)
            end_line = getattr(root, "line", None) or getattr(root, "original_line", None)
            start_line = (getattr(root, "start_line", None)
                          or getattr(root, "original_start_line", None) or end_line)
            if not isinstance(path, str) or not path.strip() or not isinstance(start_line, int) \
                    or not isinstance(end_line, int) or start_line < 1 or end_line < start_line:
                continue
            replies = []
            for node in nodes[1:]:
                reply = by_node_id.get(node.get("id"))
                if reply is not None:
                    author = getattr(getattr(reply, "user", None), "login", None)
                    replies.append((author, getattr(reply, "body", None)))
            yield CodeSuggestionThread(
                thread_id=thread.get("id"), status="resolved", file=path,
                start_line=start_line, end_line=end_line, suggestion=body,
                replies=replies, authored_by_agent=True,
            )

    def get_review_comment(self, comment_id: int) -> dict | None:
        """Fetch one pull-request review comment's raw REST payload.

        Used by the repo-learnings capture path to walk a reply thread back to
        PR-Agent's parent comment. Returns None on any failure.
        """
        try:
            _, data = self.pr._requester.requestJsonAndCheck(
                "GET", f"{self.base_url}/repos/{self.repo}/pulls/comments/{comment_id}"
            )
            return data if isinstance(data, dict) else None
        except (GithubException, RequestException) as e:
            get_logger().warning(f"Failed to fetch review comment {comment_id}: {e}")
            return None

    def resolve_comment_thread(self, comment_id: int) -> bool:
        """Resolve the review thread containing the given comment via GitHub GraphQL API."""
        try:
            # Get the comment's node_id via REST
            headers, data = self.pr._requester.requestJsonAndCheck(
                "GET", f"{self.base_url}/repos/{self.repo}/pulls/comments/{comment_id}"
            )
            # Fetch the root to find replies beyond the first comment page.
            root_only = not data.get("in_reply_to_id")
            if not root_only:
                try:
                    headers, data = self.pr._requester.requestJsonAndCheck(
                        "GET", f"{self.base_url}/repos/{self.repo}/pulls/comments/{data['in_reply_to_id']}"
                    )
                    root_only = True
                except (GithubException, RequestException) as e:
                    get_logger().warning(
                        f"Could not fetch root of comment {comment_id}: status {getattr(e, 'status', 'network error')}"
                    )
            comment_node_id = data.get("node_id", "")
            if not comment_node_id:
                get_logger().warning(f"No node_id found for comment {comment_id}")
                return False

            # Find the review thread containing this comment (paginated)
            thread_id = None
            is_already_resolved = False
            for thread in self._review_thread_nodes(root_only=root_only):
                comment_ids = [c["id"] for c in thread.get("comments", {}).get("nodes", [])]
                if comment_node_id in comment_ids:
                    if thread.get("isResolved"):
                        is_already_resolved = True
                    else:
                        thread_id = thread["id"]
                    break

            if is_already_resolved:
                get_logger().info(f"Thread for comment {comment_id} is already resolved")
                return True

            if not thread_id:
                get_logger().warning(f"No thread found for comment {comment_id}")
                return False

            # Resolve the thread
            mutation = f"""
            mutation {{
                resolveReviewThread(input: {{threadId: "{thread_id}"}}) {{
                    thread {{
                        isResolved
                    }}
                }}
            }}
            """
            resolve_tuple = self._post_graphql(mutation)
            if not isinstance(resolve_tuple, tuple) or len(resolve_tuple) != 3:
                get_logger().error(f"Unexpected mutation response format for thread {thread_id}: {type(resolve_tuple)}")
                return False
            resolve_json = json.loads(resolve_tuple[2])
            errors = resolve_json.get("errors")
            if errors:
                get_logger().error(f"GraphQL errors resolving thread {thread_id}: {errors}")
                return False
            is_resolved = (resolve_json.get("data", {}).get("resolveReviewThread", {})
                           .get("thread", {}).get("isResolved", False))
            if not is_resolved:
                get_logger().warning(
                    f"Resolve mutation returned isResolved=false for thread "
                    f"{thread_id} — possible permission issue"
                )
                return False
            get_logger().info(f"Resolved review thread {thread_id}")
            return True
        except (GithubException, RequestException, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
            get_logger().exception(f"Failed to resolve comment thread: {e}")
            return False

    def iter_agent_review_thread_roots(self):
        """Yield unresolved review threads rooted at a comment PR-Agent authored.

        Each item carries ``thread_id`` plus the root comment's ``database_id``,
        ``path``, ``start_line``/``end_line`` and ``body`` so the caller can
        match the thread back to a review finding. Only threads whose root
        comment carries the key-issue signature ("Prompt To Fix With AI") are
        yielded, and only when this deployment can prove the author login —
        an unverifiable identity yields nothing rather than risking resolving
        someone else's thread. Any listing failure logs a warning and stops
        iteration; it never raises into the review path.
        """
        try:
            agent_login = self._agent_login()
            if not agent_login or self._deployment_type() not in {"user", "app"}:
                return
            for thread in self._review_thread_nodes(root_only=True, root_details=True):
                if thread.get("isResolved") is True:
                    continue
                nodes = (thread.get("comments") or {}).get("nodes") or []
                if not nodes:
                    continue
                root = nodes[0]
                author = (root.get("author") or {}).get("login")
                if not isinstance(author, str) or author.casefold() != agent_login.casefold():
                    continue
                body = root.get("body")
                if not isinstance(body, str) or "Prompt To Fix With AI" not in body:
                    continue
                thread_id = thread.get("id")
                if not isinstance(thread_id, str) or not thread_id:
                    continue
                start_line = (root.get("startLine") or root.get("originalStartLine")
                              or root.get("line") or root.get("originalLine"))
                end_line = (root.get("line") or root.get("originalLine")
                            or root.get("startLine") or root.get("originalStartLine"))
                yield {
                    "thread_id": thread_id,
                    "database_id": root.get("databaseId"),
                    "path": root.get("path") or "",
                    "start_line": start_line if isinstance(start_line, int) else None,
                    "end_line": end_line if isinstance(end_line, int) else None,
                    "body": body,
                }
        except (GithubException, RequestException, RuntimeError, ValueError, KeyError,
                TypeError, AttributeError) as e:
            get_logger().warning(f"Could not list review threads for resolution: {e}")
            return

    def agent_review_thread_ids(self, max_threads: int = 50) -> list[str]:
        """IDs of unresolved review threads rooted at a comment this app authored.

        Unlike :meth:`iter_agent_review_thread_roots` there is no body-marker
        filter — ``/resolve`` must cover every open thread the app started, not
        only key-issue findings. Same identity rule: the root comment's author
        must match the deployment's agent login, and an unverifiable identity
        yields an empty list rather than risking someone else's threads. Any
        listing failure logs a warning and returns what was collected; it never
        raises.
        """
        try:
            cap = max(0, int(max_threads or 0))
        except (TypeError, ValueError):
            cap = 0
        if cap <= 0:
            return []
        ids: list[str] = []
        try:
            agent_login = self._agent_login()
            if not agent_login or self._deployment_type() not in {"user", "app"}:
                return []
            for thread in self._review_thread_nodes(root_only=True, root_details=True):
                if thread.get("isResolved") is True:
                    continue
                nodes = (thread.get("comments") or {}).get("nodes") or []
                if not nodes:
                    continue
                author = (nodes[0].get("author") or {}).get("login")
                if not isinstance(author, str) or author.casefold() != agent_login.casefold():
                    continue
                thread_id = thread.get("id")
                if isinstance(thread_id, str) and thread_id:
                    ids.append(thread_id)
                    if len(ids) >= cap:
                        break
        except (GithubException, RequestException, RuntimeError, ValueError, KeyError,
                TypeError, AttributeError) as e:
            get_logger().warning(f"Could not list agent review threads: {e}")
        return ids

    def resolve_review_threads(self, thread_ids, max_threads: int = 20) -> int:
        """Resolve up to ``max_threads`` review threads via batched GraphQL mutations.

        Returns the number of threads GitHub confirmed resolved. Never raises:
        a failed batch is logged and simply contributes zero, so thread
        resolution can never break a review run.
        """
        try:
            cap = max(0, int(max_threads or 0))
        except (TypeError, ValueError):
            cap = 0
        if cap <= 0:
            return 0
        ids = []
        seen = set()
        for thread_id in thread_ids or []:
            if isinstance(thread_id, str) and thread_id and thread_id not in seen:
                seen.add(thread_id)
                ids.append(thread_id)
            if len(ids) >= cap:
                break
        resolved = 0
        for offset in range(0, len(ids), 20):
            try:
                resolved += self._resolve_review_thread_batch(ids[offset:offset + 20])
            except Exception as e:
                get_logger().warning(f"Failed to resolve a review thread batch: {e}")
        return resolved

    def _resolve_review_thread_batch(self, thread_ids: list[str]) -> int:
        """Resolve one batch of threads in a single aliased GraphQL mutation."""
        fields = "\n".join(
            f't{index}: resolveReviewThread(input: {{threadId: {json.dumps(thread_id)}}}) '
            f'{{ thread {{ isResolved }} }}'
            for index, thread_id in enumerate(thread_ids)
        )
        status, _headers, body = self._post_graphql(f"mutation {{\n{fields}\n}}")
        try:
            payload = json.loads(body) if isinstance(body, str) else {}
        except (TypeError, ValueError):
            get_logger().warning(
                f"Unexpected resolveReviewThread response (status {status}): {str(body)[:200]}")
            return 0
        if not isinstance(payload, dict):
            return 0
        errors = payload.get("errors")
        if errors:
            get_logger().warning(f"GraphQL errors resolving review threads: {errors}")
        data = payload.get("data") or {}
        resolved = 0
        for index in range(len(thread_ids)):
            node = data.get(f"t{index}")
            if isinstance(node, dict) and (node.get("thread") or {}).get("isResolved") is True:
                resolved += 1
        if resolved:
            get_logger().info(f"Resolved {resolved} review thread(s) for fixed findings")
        return resolved

    def fetch_sub_issues(self, issue_url):
        """
        Fetch sub-issues linked to the given GitHub issue URL using GraphQL via PyGitHub.
        """
        sub_issues = set()

        # Extract owner, repo, and issue number from URL
        parts = issue_url.rstrip("/").split("/")
        owner, repo, issue_number = parts[-4], parts[-3], parts[-1]

        try:
            # Fetch the issue and its sub-issues in one GraphQL request.
            query = f"""
            query {{
                repository(owner: "{owner}", name: "{repo}") {{
                    issue(number: {issue_number}) {{
                        id
                        subIssues(first: 100) {{
                            nodes {{
                                url
                            }}
                        }}
                    }}
                }}
            }}
            """
            response_tuple = self._post_graphql(query)

            if isinstance(response_tuple, tuple) and len(response_tuple) == 3:
                response_json = json.loads(response_tuple[2])
            else:
                get_logger().error(f"Unexpected response format: {response_tuple}")
                return sub_issues

            issue_data = (((response_json.get("data") or {})
                           .get("repository") or {})
                           .get("issue") or {})
            if not issue_data.get("id"):
                get_logger().warning(f"Issue ID not found for {issue_url}")
                return sub_issues

            sub_issues_data = issue_data.get("subIssues") or {}
            if not sub_issues_data:
                get_logger().error("Invalid sub-issues response structure")
                return sub_issues

            nodes = sub_issues_data.get("nodes") or []
            get_logger().info(f"GitHub Sub-issues fetched: {len(nodes)}", artifact={"nodes": nodes})

            for sub_issue in nodes:
                if not sub_issue:
                    continue
                url = sub_issue.get("url") if isinstance(sub_issue, dict) else None
                if isinstance(url, str) and url.strip():
                    sub_issues.add(url)

        except (GithubException, RequestException, ValueError, AttributeError, KeyError, TypeError) as e:
            # Cover json.JSONDecodeError through ValueError, and a payload that parses but is not a
            # mapping through AttributeError, since the .get() chains above would walk into it.
            get_logger().exception(f"Failed to fetch sub-issues. Error: {e}")

        return sub_issues
