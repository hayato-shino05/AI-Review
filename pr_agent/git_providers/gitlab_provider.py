import re

import gitlab
from gitlab import GitlabError
from requests.exceptions import RequestException

from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from .git_provider import GitProvider
from .gitlab_mixins import (  # noqa: F401
    DiffsMixin,
    FilesMixin,
    IncrementalMixin,
    MetaMixin,
    PublishMixin,
    SubmodulesMixin,
    SuggestionsMixin,
)
from .gitlab_mixins._shared import (  # noqa: F401  (module attributes re-exported at the original path)
    DiffNotFoundError,
    GitLabDiffNotReadyError,
    IncompleteGitLabDiffError,
    _DIFF_READY_RETRY_DELAYS,
    _GITLAB_ACCESS_LEVEL_REPORTER,
    _GitLabIncrementalCommit,
    _GitLabIncrementalNote,
    _diff_ready_sleep,
    _eligible_own_inline_thread,
    _flagged_line_removed,
    _is_outdated_own_inline_thread,
    _is_stale_file_update_error,
    _parse_gitlab_iso_datetime,
    _removed_lines_from_patch,
    _suggestion_thread_location,
)
from .request_timeout import get_http_request_timeout, refresh_session_request_timeout


class GitLabProvider(SubmodulesMixin, DiffsMixin, IncrementalMixin, FilesMixin,
                     PublishMixin, SuggestionsMixin, MetaMixin, GitProvider):

    def __init__(self, merge_request_url: str | None = None, incremental: bool | None = False):
        gitlab_url = get_settings().get("GITLAB.URL", None)
        if not gitlab_url:
            raise ValueError("GitLab URL is not set in the config file")
        self.gitlab_url = gitlab_url
        ssl_verify = get_settings().get("GITLAB.SSL_VERIFY", True)
        gitlab_access_token = get_settings().get("GITLAB.PERSONAL_ACCESS_TOKEN", None)
        if not gitlab_access_token:
            raise ValueError("GitLab personal access token is not set in the config file")
        # Authentication method selection via configuration
        auth_method = get_settings().get("GITLAB.AUTH_TYPE", "oauth_token")

        # Basic validation of authentication type
        if auth_method not in ["oauth_token", "private_token"]:
            raise ValueError(f"Unsupported GITLAB.AUTH_TYPE: '{auth_method}'. "
                           f"Must be 'oauth_token' or 'private_token'.")

        # Create GitLab instance based on authentication method
        try:
            if auth_method == "oauth_token":
                self.gl = gitlab.Gitlab(
                    url=gitlab_url,
                    oauth_token=gitlab_access_token,
                    ssl_verify=ssl_verify,
                    timeout=get_http_request_timeout(),
                )
            else:  # private_token
                self.gl = gitlab.Gitlab(
                    url=gitlab_url,
                    private_token=gitlab_access_token,
                    ssl_verify=ssl_verify,
                    timeout=get_http_request_timeout(),
                )
            refresh_session_request_timeout(self.gl)
        except (GitlabError, RequestException, ValueError) as e:
            get_logger().error(f"Failed to create GitLab instance: {e}")
            raise ValueError(f"Unable to authenticate with GitLab: {e}") from e
        self.max_comment_chars = 65000
        self.id_project = None
        self.id_mr = None
        self.mr = None
        self.diff_files = None
        self.git_files = None
        self._merge_request_changes_cache = None
        self.temp_comments = []
        self._published_inline_comment_bodies: list[str] = []
        self._submodule_cache: dict[tuple[str, str, str], list[dict]] = {}
        self.pr_url = merge_request_url
        self._set_merge_request(merge_request_url)
        self.RE_HUNK_HEADER = re.compile(
            r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@[ ]?(.*)")
        self.incremental = incremental

    def _set_merge_request(self, merge_request_url: str):
        self.id_project, self.id_mr = self._parse_merge_request_url(merge_request_url)
        self.mr = self._get_merge_request()
        try:
            # the versions endpoint is ordered newest-first, so the latest diff is the first entry
            self.last_diff = self.mr.diffs.list(page=1, per_page=1, get_all=False)[0]
        except IndexError as e:
            get_logger().error(f"Could not get diff for merge request {self.id_mr}")
            raise DiffNotFoundError(f"Could not get diff for merge request {self.id_mr}") from e
