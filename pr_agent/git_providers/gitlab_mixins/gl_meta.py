from urllib.parse import quote, urlparse

from gitlab import GitlabError
from requests.exceptions import RequestException

from pr_agent.agent.request_policy import policy_metadata, policy_value
from pr_agent.algo.setting_utils import _as_bool_setting
from pr_agent.algo.token_budget import clip_tokens
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from ..git_provider import redact_credentials


class MetaMixin:
    def get_request_policy_metadata(self, required_fields: set[str]) -> dict:
        return policy_metadata(title=self.mr.title, sender=policy_value(self.mr, "author", "username"),
                               repo_full_name=self._superproject_path(), source_branch=self.mr.source_branch,
                               target_branch=self.mr.target_branch,
                               labels=self.get_pr_labels() if "labels" in required_fields else ())

    def is_supported(self, capability: str) -> bool:
        if capability in ['create_inline_comment', 'publish_inline_comments']: # gfm_markdown is supported in gitlab !
            return False
        if capability == "push_code" and get_settings().config.restricted_mode:
            return False
        return True

    def supports_incremental_kind(self, kind: str) -> bool:
        return kind in self._INCREMENTAL_ANCHOR_PREFIXES

    def supports_issue_reference_tickets(self) -> bool:
        return True

    def _get_project_path_from_pr_or_issue_url(self, pr_or_issue_url: str) -> str:
        repo_project_path = None
        if 'issues' in pr_or_issue_url:
            #replace 'issues' with 'merge_requests', since gitlab provider does not support issue urls,
            # just to get the git repo url:
            pr_or_issue_url = pr_or_issue_url.replace('issues', 'merge_requests')
        if 'merge_requests' in pr_or_issue_url:
            repo_project_path, _ = self._parse_merge_request_url(pr_or_issue_url)
        if not repo_project_path:
            get_logger().error(f"url is not a valid merge requests url: {pr_or_issue_url}")
            return ""
        return repo_project_path

    def get_git_repo_url(self, issues_or_pr_url: str) -> str:
        provider_url = issues_or_pr_url
        repo_path = self._get_project_path_from_pr_or_issue_url(provider_url)
        if not repo_path or repo_path not in issues_or_pr_url:
            get_logger().error(f"Unable to retrieve project path from url: {issues_or_pr_url}")
            return ""
        return f"{issues_or_pr_url.split(repo_path)[0]}{repo_path}.git"

    # Given a git repo url, return prefix and suffix of the provider in order to view
    # a given file belonging to that repo.
    # Example: https://gitlab.com/pragent/pr-agent.git and branch: t1 -> prefix:
    # "https://gitlab.com/pragent/pr-agent/-/blob/t1", suffix: "?ref_type=heads"
    # In case git url is not provided, provider will use PR context (which includes branch)
    # to determine the prefix and suffix.
    def get_canonical_url_parts(self, repo_git_url:str=None, desired_branch:str=None) -> tuple[str, str]:
        repo_path = ""
        if not repo_git_url and not self.pr_url:
            get_logger().error("Cannot get canonical URL parts: missing either context PR URL or a repo GIT URL")
            return ("", "")
        if not repo_git_url: #Use PR url as context
            try:
                desired_branch = self._project_default_branch()
            except (GitlabError, RequestException, AttributeError):
                get_logger().exception(f"Cannot get PR: {self.pr_url} default branch. "
                                       f"Tried project ID: {self.id_project}")
                return ("", "")
            # numeric-alias URLs need the "projects/" segment, same as get_line_link
            prefix = f"{self._get_project_web_url()}/-/blob/{quote(desired_branch)}"
        else: #Use repo git url
            repo_path = repo_git_url.split('.git')[0].split('.com/')[-1]
            prefix = f"{self.gitlab_url}/{repo_path}/-/blob/{quote(desired_branch)}"
        suffix = "?ref_type=heads"  # gitlab cloud adds this suffix. gitlab server does not, but it is harmless.
        return (prefix, suffix)

    @property
    def pr(self):
        '''The GitLab terminology is merge request (MR) instead of pull request (PR)'''
        return self.mr

    _default_branch: str | None  # set on first read; annotation only, so `hasattr` means "read it"

    def _project_default_branch(self) -> str | None:
        """Return this project's default branch, fetching it at most once per provider.

        `id_project` is already known, so this one field is the only reason to download a project.
        The answer is cached for the lifetime of this provider instance, so a caller that outlives
        a default-branch change has to build a new provider to see the new one. Keyed on `hasattr`,
        not on the value, so that a repository with no default branch caches that answer too.
        """
        if not hasattr(self, "_default_branch"):
            self._default_branch = self.gl.projects.get(self.id_project).default_branch
        return self._default_branch

    def get_latest_commit_url(self):
        try:
            return self.mr.commits().next().web_url
        except StopIteration: # no commits
            return ""
        except (GitlabError, RequestException, AttributeError) as e:
            get_logger().exception(f"Could not get latest commit URL: {e}")
            return ""

    def get_pr_head_sha(self) -> str:
        try:
            diff_refs = getattr(self.mr, "diff_refs", None)
            head_sha = diff_refs.get("head_sha") if isinstance(diff_refs, dict) else None
            return head_sha if isinstance(head_sha, str) else ""
        except (GitlabError, RequestException, AttributeError) as e:
            get_logger().exception(f"Could not get head SHA: {e}")
            return ""

    def get_comment_url(self, comment):
        return f"{self.mr.web_url}#note_{comment.id}"

    def should_publish_review_as_thread(self) -> bool:
        return _as_bool_setting(get_settings().get("GITLAB.PUBLISH_REVIEW_AS_THREAD", False))

    def should_publish_improve_as_thread(self) -> bool:
        return _as_bool_setting(get_settings().get("GITLAB.PUBLISH_IMPROVE_AS_THREAD", False))

    def should_reply_to_trigger_comment(self) -> bool:
        return _as_bool_setting(get_settings().get("GITLAB.REPLY_TO_TRIGGER_COMMENT", False))

    def supports_review_comment_identity(self) -> bool:
        return True

    def supports_review_finding_state(self) -> bool:
        return True

    def supports_code_suggestion_state(self) -> bool:
        return True

    def get_title(self):
        return self.mr.title

    def get_pr_branch(self):
        return self.mr.source_branch

    def get_owning_namespace(self, *, resolved: bool = False) -> str | None:
        # The top-level group of the project's path_with_namespace works on any host
        # (gitlab.com or self-hosted). Resolve numeric IDs, and all identifiers when
        # checking sibling access, to the canonical path before comparing groups.
        if not getattr(self, "gl", None) or not getattr(self, "id_project", None):
            return None
        project_id = str(self.id_project)
        if resolved or (project_id.isascii() and project_id.isdigit()):
            try:
                project_path = self.gl.projects.get(project_id).path_with_namespace
            except (GitlabError, RequestException, AttributeError) as e:
                get_logger().warning(f"Failed to resolve canonical GitLab project path, error: {e}")
                if resolved:
                    raise
                return None
            if not project_path:
                return None
            return project_path.split('/')[0]
        return project_id.split('/')[0]

    def get_pr_description_full(self):
        return self.mr.description

    def get_issue_comments(self):
        return self.mr.notes.list(get_all=True)[::-1]

    def get_issue_comments_newest_first(self):
        return list(reversed(self.get_issue_comments()))

    def _parse_merge_request_url(self, merge_request_url: str) -> tuple[str, int]:
        parsed_url = urlparse(merge_request_url)

        path_parts = parsed_url.path.strip('/').split('/')

        # Strip the deployment sub-path prefix (e.g. '/gitlab') from the URL path
        # so projects hosted on a GitLab instance using a relative URL parse correctly.
        # Only strip when the URL points at the configured GitLab host, so a prefix
        # from another host is never rewritten into a project on this instance.
        gitlab_base = urlparse(self.gitlab_url)
        base_path_parts = [part for part in gitlab_base.path.split("/") if part]
        same_host = (parsed_url.scheme.lower() == gitlab_base.scheme.lower()
                     and parsed_url.netloc.lower() == gitlab_base.netloc.lower())
        if same_host and base_path_parts and path_parts[:len(base_path_parts)] == base_path_parts:
            path_parts = path_parts[len(base_path_parts):]

        if 'merge_requests' not in path_parts:
            raise ValueError("The provided URL does not appear to be a GitLab merge request URL")

        mr_index = path_parts.index('merge_requests')
        # Ensure there is an ID after 'merge_requests'
        if len(path_parts) <= mr_index + 1:
            raise ValueError("The provided URL does not contain a merge request ID")

        try:
            mr_id = int(path_parts[mr_index + 1])
        except ValueError as e:
            raise ValueError("Unable to convert merge request ID to integer") from e

        # Handle GitLab's numeric-ID alias /projects/<project-id> by using
        # the numeric ID as the API project identifier. Restrict handling to
        # the exact top-level form so namespace paths containing "projects"
        # keep their existing behaviour.
        project_parts = path_parts[:mr_index]
        if (
            len(project_parts) == 3
            and project_parts[0] == "projects"
            and project_parts[1].isascii()
            and project_parts[1].isdigit()
            and project_parts[-1] == "-"
        ):
            project_path = project_parts[1]
        else:
            # Handle the standard GitLab /-/ delimiter.
            project_path = "/".join(project_parts)
            project_path = project_path.removesuffix("/-")

        # Return the project identifier and the MR IID.
        return project_path, mr_id

    def _get_merge_request(self):
        mr = self.gl.projects.get(self.id_project, lazy=True).mergerequests.get(self.id_mr)
        return mr

    def get_user_id(self):
        return None

    def get_commit_messages(self) -> str:
        """
        Retrieves the commit messages of a pull request.

        Returns:
            str: A string containing the commit messages of the pull request.
        """
        max_tokens = get_settings().get("CONFIG.MAX_COMMITS_TOKENS", None)
        try:
            commit_messages_list = [commit['message'] for commit in self.mr.commits(per_page=100)._list]
            commit_messages_str = "\n".join([f"{i + 1}. {message}" for i, message in enumerate(commit_messages_list)])
        except (GitlabError, RequestException, KeyError, TypeError, AttributeError):
            commit_messages_str = ""
        if max_tokens:
            commit_messages_str = clip_tokens(commit_messages_str, max_tokens)
        return commit_messages_str

    def get_pr_id(self):
        try:
            pr_id = self.mr.web_url
            return pr_id
        except AttributeError:
            return ""

    def _get_project_web_url(self) -> str:
        mr_web_url = getattr(self.mr, 'web_url', '')
        if '/-/merge_requests/' in mr_web_url:
            return mr_web_url.split('/-/merge_requests/', 1)[0]
        project_path = str(self.id_project)
        if project_path.isascii() and project_path.isdigit():
            project_path = f"projects/{project_path}"
        return f"{self.gl.url}/{project_path}"

    def get_line_link(self, relevant_file: str, relevant_line_start: int, relevant_line_end: int = None) -> str:
        project_web_url = self._get_project_web_url()
        encoded_file = quote(relevant_file, safe="/")
        relevant_line_start, relevant_line_end = self._normalize_line_range(
            relevant_line_start, relevant_line_end
        )
        if relevant_line_start == -1:
            link = f"{project_web_url}/-/blob/{quote(self.mr.source_branch)}/{encoded_file}?ref_type=heads"
        elif relevant_line_end:
            link = (
                f"{project_web_url}/-/blob/{quote(self.mr.source_branch)}/{encoded_file}?ref_type=heads"
                f"#L{relevant_line_start}-{relevant_line_end}"
            )
        else:
            link = (
                f"{project_web_url}/-/blob/{quote(self.mr.source_branch)}/{encoded_file}?ref_type=heads"
                f"#L{relevant_line_start}"
            )
        return link



    #Clone related
    def _prepare_clone_url_with_token(self, repo_url_to_clone: str) -> str | None:
        if "gitlab." not in repo_url_to_clone:
            get_logger().error(f"Repo URL: {redact_credentials(repo_url_to_clone)} is not a valid gitlab URL.")
            return None
        (scheme, base_url) = repo_url_to_clone.split("gitlab.")
        access_token = getattr(self.gl, 'oauth_token', None) or getattr(self.gl, 'private_token', None)
        if not all([scheme, access_token, base_url]):
            get_logger().error(f"Either no access token found, or repo URL: {redact_credentials(repo_url_to_clone)} "
                               f"is missing prefix: {redact_credentials(scheme)} and/or base URL: {base_url}.")
            return None

        #Note that the ""official"" method found here:
        # https://docs.gitlab.com/user/profile/personal_access_tokens/#clone-repository-using-personal-access-token
        # requires a username, which may not be applicable.
        # The following solution is taken from: https://stackoverflow.com/questions/25409700/using-gitlab-token-to-clone-without-authentication/35003812#35003812
        # For example: For repo url: https://gitlab.codium-inc.com/qodo/autoscraper.git
        # Then to clone one will issue: 'git clone
        # https://oauth2:<access token>@gitlab.codium-inc.com/qodo/autoscraper.git'

        clone_url = f"{scheme}oauth2:{access_token}@gitlab.{base_url}"
        return clone_url
