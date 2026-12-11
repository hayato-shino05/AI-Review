import hashlib
import os
from urllib.parse import quote, urlparse

from github import Auth, GithubException, GithubIntegration
from github.Issue import Issue
from jwt.exceptions import PyJWTError
from requests.exceptions import RequestException

from pr_agent.agent.request_policy import policy_metadata, policy_value
from pr_agent.config_loader import get_settings
from pr_agent.git_providers.git_provider import Range
from pr_agent.log import get_logger

from ._cache import _next_page_url


class MetaMixin:
    def get_request_policy_metadata(self, required_fields: set[str]) -> dict:
        pr = self.pr
        if pr is None:  # Issue commands have no PR-specific policy fields.
            return policy_metadata(title="", sender="",
                                   repo_full_name=policy_value(self.issue_main, "repository", "full_name"),
                                   source_branch="", target_branch="")
        return policy_metadata(title=pr.title, sender=policy_value(pr, "user", "login"),
                               repo_full_name=self.repo, source_branch=policy_value(pr, "head", "ref"),
                               target_branch=policy_value(pr, "base", "ref"),
                               labels=self.get_pr_labels() if "labels" in required_fields else ())

    def _get_issue_handle(self, issue_url) -> Issue | None:
        repo_name, issue_number = self._parse_issue_url(issue_url)
        if not repo_name or not issue_number:
            get_logger().error(f"Given url: {issue_url} is not a valid issue.")
            return None
        # else: Check if can get a valid Repo handle:
        try:
            repo_obj = self.github_client.get_repo(repo_name)
            if not repo_obj:
                get_logger().error(f"Given url: {issue_url}, belonging to owner/repo: {repo_name} does "
                                   f"not have a valid repository: {self.get_git_repo_url(issue_url)}")
                return None
            # else: Valid repo handle:
            return repo_obj.get_issue(issue_number)
        except (GithubException, RequestException):
            get_logger().exception(f"Failed to get an issue object for issue: {issue_url}, "
                                   f"belonging to owner/repo: {repo_name}")
            return None

    def is_supported(self, capability: str) -> bool:
        if capability == "push_code" and get_settings().config.restricted_mode:
            return False
        return True

    def supports_line_question_history(self) -> bool:
        return True

    def supports_checkbox_commands(self) -> bool:
        return True

    def supports_inline_help_footer(self) -> bool:
        return True

    def supports_pr_chat(self) -> bool:
        return True

    @classmethod
    def supports_issue_indexing(cls) -> bool:
        return True

    def supports_changelog_update_review(self) -> bool:
        return True

    def supports_issue_url_tickets(self) -> bool:
        return True

    def supports_commit_suggestion_fences(self) -> bool:
        """GitHub renders ```suggestion blocks in PR review comments as one-click commits."""
        return True

    def _get_owner_and_repo_path(self, given_url: str) -> str:
        try:
            repo_path = None
            if 'issues' in given_url:
                repo_path, _ = self._parse_issue_url(given_url)
            elif 'pull' in given_url:
                repo_path, _ = self._parse_pr_url(given_url)
            elif given_url.endswith('.git'):
                parsed_url = urlparse(given_url)
                repo_path = (parsed_url.path.split('.git')[0])[1:] # /<owner>/<repo>.git -> <owner>/<repo>
            if not repo_path:
                get_logger().error(f"url is neither an issues url nor a PR url nor a valid git url: "
                                   f"{given_url}. Returning empty result.")
                return ""
            return repo_path
        except ValueError:
            get_logger().exception(f"unable to parse url: {given_url}. Returning empty result.")
            return ""

    def get_git_repo_url(self, issues_or_pr_url: str) -> str:
        repo_path = self._get_owner_and_repo_path(issues_or_pr_url) #Return: <OWNER>/<REPO>
        if not repo_path or repo_path not in issues_or_pr_url:
            get_logger().error(f"Unable to retrieve owner/path from url: {issues_or_pr_url}")
            return ""
        return f"{self.base_url_html}/{repo_path}.git" #https://github.com / <OWNER>/<REPO>.git

    # Given a git repo url, return prefix and suffix of the provider in order to view a
    # given file belonging to that repo.
    # Example: https://github.com/the-pr-agent/pr-agent.git and branch: v0.8 -> prefix:
    # "https://github.com/the-pr-agent/pr-agent/blob/v0.8", suffix: ""
    # In case git url is not provided, provider will use PR context (which includes
    # branch) to determine the prefix and suffix.
    def get_canonical_url_parts(self, repo_git_url:str, desired_branch:str) -> tuple[str, str]:
        owner = None
        repo = None
        scheme_and_netloc = None

        #Either user provided an external git url, which may be different than what this
        # provider was initialized with, or an issue:
        if repo_git_url or self.issue_main:
            desired_branch = desired_branch if repo_git_url else self.issue_main.repository.default_branch
            html_url = repo_git_url or self.issue_main.html_url
            parsed_git_url = urlparse(html_url)
            scheme_and_netloc = parsed_git_url.scheme + "://" + parsed_git_url.netloc
            repo_path = self._get_owner_and_repo_path(html_url)
            if repo_path.count('/') == 1: #Has to have the form <owner>/<repo>
                owner, repo = repo_path.split('/')
            else:
                get_logger().error(f"Invalid repo_path: {repo_path} from url: {html_url}")
                return ("", "")

        #"else" - User did not provide an external git url, or not an issue, use self.repo object
        if (not owner or not repo) and self.repo:
            owner, repo = self.repo.split('/')
            scheme_and_netloc = self.base_url_html
            desired_branch = self.repo_obj.default_branch
        #"else": Not invoked from a PR context,but no provided git url for context
        if not all([scheme_and_netloc, owner, repo]):
            get_logger().error("Unable to get canonical url parts since missing context (PR or explicit git url)")
            return ("", "")

        prefix = f"{scheme_and_netloc}/{owner}/{repo}/blob/{quote(desired_branch)}"
        suffix = ""  # github does not add a suffix
        return (prefix, suffix)

    def get_pr_url(self) -> str:
        return self.pr.html_url

    def get_latest_commit_url(self) -> str:
        return self.last_commit_id.html_url

    def get_pr_head_sha(self) -> str:
        head = getattr(self.pr, "head", None)
        head_sha = getattr(head, "sha", None)
        return head_sha if isinstance(head_sha, str) else ""

    def get_comment_url(self, comment) -> str:
        return comment.html_url

    def supports_review_comment_identity(self) -> bool:
        return True

    def supports_review_finding_state(self) -> bool:
        deployment_type = self._deployment_type()
        # User deployments resolve the authenticated account through the API.
        # App deployments resolve their own `<slug>[bot]` login through the app JWT.
        if deployment_type == "user":
            return True
        if deployment_type == "app":
            return bool(self._agent_login())
        return False

    def _deployment_type(self) -> str:
        deployment_type = getattr(self, "deployment_type", None)
        if deployment_type is None:
            deployment_type = get_settings().get("GITHUB.DEPLOYMENT_TYPE", "user")
        return deployment_type

    def _resolve_app_login(self) -> str:
        """Return the app's own `<slug>[bot]` login, or "" when it cannot be resolved.

        An app authenticates the API with an installation token, which cannot call
        `GET /user`. The app's slug comes from the app JWT instead, so the identity does
        not depend on PR-Agent having already commented on the pull request.
        """
        cached = getattr(self, "_app_login", None)
        if isinstance(cached, str) and cached:
            return cached
        try:
            integration = GithubIntegration(
                auth=Auth.AppAuth(
                    app_id=str(get_settings().github.app_id),
                    private_key=get_settings().github.private_key,
                ),
                base_url=self.base_url,
            )
            slug = (getattr(integration.get_app(), "slug", "") or "").strip()
            if slug:
                # Only a success is cached. Caching the failure too would let one timed-out
                # `GET /app` demote every later command in the same request, which is the
                # behaviour this change exists to remove.
                self._app_login = f"{slug}[bot]"
                return self._app_login
        except (GithubException, RequestException, PyJWTError, AssertionError, AttributeError, KeyError) as e:
            # Keep PyJWTError: a malformed configured private key fails while signing the app JWT,
            # not at the API call, and must leave the login unresolved rather than end the run.
            # AssertionError: Auth.AppAuth validates app_id and private_key with bare asserts, so
            # an empty or missing setting fails at construction, before any of the above can apply.
            get_logger().warning(f"Could not resolve the GitHub App login: {e}")
        return ""

    def _resolve_user_login(self) -> str:
        """Return the authenticated login, falling back to the Actions bot identity.

        The workflow token cannot call `GET /user`, but every comment it posts is authored by
        `github-actions[bot]`.

        This fallback is a deliberate widening, and the one place where the identity is assumed
        rather than read: inside a GitHub Actions run the workflow token is the only credential
        PR-Agent has, so a comment marked as PR-Agent's and authored by `github-actions[bot]`
        will be edited. Anything else in the same workflow that posts under the workflow token -
        another action, another step - shares that identity. The exposure is bounded by the
        identity marker (the comment must already carry PR-Agent's own marker) and by the fact
        that GitHub reserves the `[bot]` suffix, so no human account can hold this login. It
        applies only when `GITHUB_ACTIONS=true` and `GET /user` failed; a deployment that can
        resolve its real login never reaches it.

        When `github.agent_login` is set (host-only), it is used instead of that fallback, so a
        workflow that posts with a GitHub App installation token can name the app's
        `<app-slug>[bot]` login.
        """
        try:
            login = self.get_user_id()
        except (GithubException, RequestException) as e:
            get_logger().warning(f"Could not resolve the GitHub user login: {e}")
            login = ""
        if isinstance(login, str) and login.strip():
            return login.strip()
        # A GitHub App installation token cannot call `GET /user` either, but it posts as
        # `<app-slug>[bot]`, not `github-actions[bot]`. The operator names that login here;
        # the setting is host-only because it decides which comments PR-Agent may edit.
        configured = get_settings().get("GITHUB.AGENT_LOGIN", "")
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
        if os.getenv("GITHUB_ACTIONS", "").strip().lower() == "true":
            return "github-actions[bot]"
        return ""

    def _agent_login(self) -> str:
        """Login PR-Agent posts as, or "" when this deployment cannot establish one."""
        cached = getattr(self, "github_user_id", None)
        if isinstance(cached, str) and cached.strip():
            return cached.strip()
        if self._deployment_type() == "app":
            return self._resolve_app_login()
        return self._resolve_user_login()

    def is_comment_authored_by_pr_agent(self, comment) -> bool:
        if isinstance(comment, dict):
            author = comment.get("user") or comment.get("author")
        else:
            author = getattr(comment, "user", None) or getattr(comment, "author", None)
        if isinstance(author, dict):
            login = author.get("login")
        else:
            login = getattr(author, "login", None)
        if not isinstance(login, str) or not login.strip():
            raise RuntimeError("GitHub comment author cannot be verified")

        if self._deployment_type() not in {"user", "app"}:
            raise RuntimeError("Unsupported GitHub deployment identity")

        agent_login = self._agent_login()
        if not agent_login:
            raise RuntimeError("GitHub identity cannot be verified")
        return login.casefold() == agent_login.casefold()

    def supports_thread_resolution(self) -> bool:
        return True

    def get_title(self):
        return self.pr.title

    def get_pr_branch(self):
        return self.pr.head.ref

    def get_owning_namespace(self, *, resolved: bool = False) -> str | None:
        # Be robust to providers built without full __init__ (e.g. __new__ in tests/helpers):
        # without a repo there is no org to resolve, so skip global settings quietly.
        if not getattr(self, "repo", None):
            return None
        repo_path = self.github_client.get_repo(self.repo).full_name if resolved else self.repo
        return repo_path.split("/")[0] if isinstance(repo_path, str) and "/" in repo_path else None

    def get_pr_description_full(self):
        return self.pr.body

    def get_user_id(self):
        if not self.github_user_id:
            self.github_user_id = ""
            try:
                user = self.github_client.get_user()
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Could not resolve the GitHub user id: {e}")
                return self.github_user_id
            try:
                # Read the payload under its own handler: a malformed body is a response-shape
                # problem, and catching it here keeps a programming error in the call above visible.
                self.github_user_id = user.raw_data['login']
            except (KeyError, TypeError, AttributeError) as e:
                get_logger().warning(f"Could not read the login from the user payload: {e}")
        return self.github_user_id

    # The reaction API accepts only this closed set; anything else is rejected with 422.
    SUPPORTED_REACTIONS = ("+1", "-1", "laugh", "confused", "heart", "hooray", "rocket", "eyes")

    def add_reaction(self, issue_comment_id: int, reaction: str) -> int | None:
        if reaction not in self.SUPPORTED_REACTIONS:
            get_logger().warning(
                f"GitHub does not support the reaction {reaction!r}; "
                f"choose one of {', '.join(self.SUPPORTED_REACTIONS)}")
            return None
        try:
            headers, data_patch = self.pr._requester.requestJsonAndCheck(
                "POST", f"{self.base_url}/repos/{self.repo}/issues/comments/{issue_comment_id}/reactions",
                input={"content": reaction}
            )
        except (GithubException, RequestException) as e:
            get_logger().warning(f"Failed to add the {reaction} reaction, error: {e}")
            return None
        return data_patch.get("id") if isinstance(data_patch, dict) else None

    def remove_reaction(self, issue_comment_id: int, reaction_id: str) -> bool:
        try:
            # self.pr.get_issue_comment(issue_comment_id).delete_reaction(reaction_id)
            headers, data_patch = self.pr._requester.requestJsonAndCheck(
                "DELETE",
                f"{self.base_url}/repos/{self.repo}/issues/comments/{issue_comment_id}/reactions/{reaction_id}"
            )
            return True
        except (GithubException, RequestException) as e:
            get_logger().exception(f"Failed to remove eyes reaction, error: {e}")
            return False

    def _parse_pr_url(self, pr_url: str) -> tuple[str, int]:
        parsed_url = urlparse(pr_url)

        is_api_url = parsed_url.netloc == "api.github.com" or parsed_url.path.startswith("/api/v3/")
        if parsed_url.path.startswith("/api/v3/"):
            parsed_url = urlparse(parsed_url.path[len("/api/v3") :])

        path_parts = parsed_url.path.strip('/').split('/')
        if is_api_url:
            if len(path_parts) < 5 or path_parts[3] != 'pulls':
                raise ValueError("The provided URL does not appear to be a GitHub PR URL")
            repo_name = '/'.join(path_parts[1:3])
            try:
                pr_number = int(path_parts[4])
            except ValueError as e:
                raise ValueError("Unable to convert PR number to integer") from e
            return repo_name, pr_number

        if len(path_parts) < 4 or path_parts[2] != 'pull':
            raise ValueError("The provided URL does not appear to be a GitHub PR URL")

        repo_name = '/'.join(path_parts[:2])
        try:
            pr_number = int(path_parts[3])
        except ValueError as e:
            raise ValueError("Unable to convert PR number to integer") from e

        return repo_name, pr_number

    def _parse_issue_url(self, issue_url: str) -> tuple[str, int]:
        parsed_url = urlparse(issue_url)

        is_api_url = parsed_url.netloc == "api.github.com" or parsed_url.path.startswith("/api/v3/")
        if parsed_url.path.startswith("/api/v3/"):
            parsed_url = urlparse(parsed_url.path[len("/api/v3") :])

        path_parts = parsed_url.path.strip('/').split('/')
        if is_api_url:
            if len(path_parts) < 5 or path_parts[3] != 'issues':
                raise ValueError("The provided URL does not appear to be a GitHub ISSUE URL")
            repo_name = '/'.join(path_parts[1:3])
            try:
                issue_number = int(path_parts[4])
            except ValueError as e:
                raise ValueError("Unable to convert issue number to integer") from e
            return repo_name, issue_number

        if len(path_parts) < 4 or path_parts[2] != 'issues':
            raise ValueError("The provided URL does not appear to be a GitHub PR issue")

        repo_name = '/'.join(path_parts[:2])
        try:
            issue_number = int(path_parts[3])
        except ValueError as e:
            raise ValueError("Unable to convert issue number to integer") from e

        return repo_name, issue_number

    def get_pr_labels(self, update=False):
        # A failed read must never look like "this PR has no labels": publish_labels issues a PUT
        # that replaces the whole set, so an empty result would wipe every label a human added.
        # Report None so callers skip publishing. A previously read set is deliberately not reused
        # here: it can already be out of date, and publishing against it would drop any label
        # added since that read, which is the same data loss this guards against.
        # Fetch and read under separate handlers: the response-shape errors below would otherwise
        # also swallow the same types raised by the fetch, where they mean a programming error.
        if not update:
            try:
                labels = self.pr.labels
            except (GithubException, RequestException) as e:
                get_logger().exception(f"Failed to get labels, error: {e}")
                return None
            try:
                return [label.name for label in labels]
            except (TypeError, AttributeError) as e:
                get_logger().exception(f"Failed to read the labels payload, error: {e}")
                return None

        # Refresh every page without allowing malformed or incomplete pages to replace labels.
        url = f"{self.pr.issue_url}/labels"
        label_names = []
        visited_urls = set()
        while url:
            if url in visited_urls:
                get_logger().warning("Failed to refresh labels: repeated pagination URL")
                return None
            visited_urls.add(url)
            try:
                headers, labels = self.pr._requester.requestJsonAndCheck("GET", url)
            except (GithubException, RequestException) as e:
                get_logger().exception(f"Failed to get labels, error: {e}")
                return None
            try:
                if not isinstance(labels, list):
                    raise TypeError("Expected a list of labels")
                names = [label["name"] for label in labels]
                if not all(isinstance(name, str) for name in names):
                    raise TypeError("Expected string label names")
                label_names.extend(names)
                next_url = _next_page_url(headers)
                if next_url:
                    original = urlparse(f"{self.pr.issue_url}/labels")
                    next_page = urlparse(next_url)
                    if (next_page.scheme, next_page.netloc) != (original.scheme, original.netloc):
                        raise ValueError("Invalid label pagination URL")
                    # Only reuse query parameters; never fetch the link's untrusted path.
                    url = original._replace(query=next_page.query).geturl()
                else:
                    url = ""
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                get_logger().exception(f"Failed to read the labels payload, error: {e}")
                return None
        return label_names

    def get_line_link(self, relevant_file: str, relevant_line_start: int, relevant_line_end: int = None) -> str:
        sha_file = hashlib.sha256(relevant_file.encode('utf-8')).hexdigest()
        relevant_line_start, relevant_line_end = self._normalize_line_range(
            relevant_line_start, relevant_line_end
        )
        if relevant_line_start == -1:
            link = f"{self.base_url_html}/{self.repo}/pull/{self.pr_num}/files#diff-{sha_file}"
        elif relevant_line_end:
            link = (f"{self.base_url_html}/{self.repo}/pull/{self.pr_num}/files"
                    f"#diff-{sha_file}R{relevant_line_start}-R{relevant_line_end}")
        else:
            link = f"{self.base_url_html}/{self.repo}/pull/{self.pr_num}/files#diff-{sha_file}R{relevant_line_start}"
        return link

    def get_lines_link_original_file(self, filepath: str, component_range: Range) -> str:
        """
        Returns the link to the original file on GitHub that corresponds to the given filepath and component range.

        Args:
            filepath (str): The path of the file.
            component_range (Range): The range of lines that represent the component.

        Returns:
            str: The link to the original file on GitHub.

        Example:
            >>> filepath = "path/to/file.py"
            >>> component_range = Range(line_start=10, line_end=20)
            >>> link = get_lines_link_original_file(filepath, component_range)
            >>> print(link)
            "https://github.com/{repo}/blob/{commit_sha}/{filepath}/#L11-L21"
        """
        line_start = component_range.line_start + 1
        line_end = component_range.line_end + 1
        # link = (f"https://github.com/{self.repo}/blob/{self.last_commit_id.sha}/{filepath}/"
        #         f"#L{line_start}-L{line_end}")
        link = (f"{self.base_url_html}/{self.repo}/blob/{self.last_commit_id.sha}/{filepath}/"
                f"#L{line_start}-L{line_end}")

        return link

    def is_pr_draft(self) -> bool | None:
        try:
            if self.pr is None:
                return None
            draft = getattr(self.pr, "draft", None)
            return bool(draft) if draft is not None else None
        except (GithubException, RequestException, AttributeError, KeyError, TypeError) as e:
            get_logger().warning(f"Could not read PR draft status, error: {e}")
            return None

    def calc_pr_statistics(self, pull_request_data: dict):
            return {}

    def _list_comment_reactions(self, resource: str) -> list[dict]:
        """GET the reactions on one comment; returns [] on any failure."""
        try:
            _, data = self.pr._requester.requestJsonAndCheck(
                "GET", f"{self.base_url}/repos/{self.repo}/{resource}/reactions",
                parameters={"per_page": 100},
            )
            if not isinstance(data, list):
                return []
            return [item for item in data if isinstance(item, dict)]
        except (GithubException, RequestException) as e:
            get_logger().warning(f"Failed to list reactions for {resource}: {e}")
            return []

    def list_review_comment_reactions(self, comment_id: int) -> list[dict]:
        """Reactions on a pull-request review (inline) comment."""
        return self._list_comment_reactions(f"pulls/comments/{comment_id}")

    def list_issue_comment_reactions(self, comment_id: int) -> list[dict]:
        """Reactions on an issue (top-level PR) comment."""
        return self._list_comment_reactions(f"issues/comments/{comment_id}")
