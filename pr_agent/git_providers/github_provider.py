import threading

_thread_local = threading.local()

from github import Auth, Github, GithubException, GithubRetry
from requests.exceptions import RequestException
from starlette_context import context
from starlette_context.errors import ContextDoesNotExistError

from ..algo.comment_identity import (
    comment_matches_any_identity,
    get_pr_review_comment_identifiers,
)
from ..config_loader import get_settings
from ..log import get_logger
from .git_provider import (
    GitProvider,
    IncompletePullRequestFilesError,  # noqa: F401
    IncrementalPR,
    redact_credentials,
)
from .github_mixins import (  # noqa: F401
    CacheMixin,
    CheckRunsApproveMixin,
    CommentsPublishMixin,
    FilesMixin,
    MetaMixin,
    RepoSettingsMixin,
    ThreadsMixin,
)
from .github_mixins._cache import (  # noqa: F401  (module attributes asserted by tests / external importers)
    _ENV_TRUTHY_VALUES,
    _PR_COMMENTS_CACHE_TTL_SECONDS,
    _REPO_FETCH_CACHE_TTL_SECONDS,
    _SHARED_API_CACHE_MAX_ENTRIES,
    REQUIRE_APP_DEPLOYMENT_ENV,
    _is_github_rate_limit_error,
    _is_permanent_github_error,
    _issue_comments_cache,
    _next_page_url,
    _pr_review_comments_cache,
    _repo_file_content_cache,
    _repo_languages_cache,
    _repo_settings_cache,
    _reset_shared_api_caches,
    _shared_api_cache_lock,
    _shared_cache_get,
    _shared_cache_invalidate,
    _shared_cache_put,
    env_flag_enabled,
)
from .github_mixins.threads import _review_comment_root_id  # noqa: F401


class GithubProvider(CacheMixin, ThreadsMixin, RepoSettingsMixin, MetaMixin, FilesMixin, CommentsPublishMixin, CheckRunsApproveMixin, GitProvider):
    def __init__(self, pr_url: str | None = None):
        self.repo_obj = None
        try:
            self.installation_id = context.get("installation_id", None)
        except ContextDoesNotExistError:
            self.installation_id = None
        self.max_comment_chars = 65000
        self.base_url = get_settings().get("GITHUB.BASE_URL", "https://api.github.com").rstrip("/") # "https://api.github.com"
        self.base_url_html = self.base_url.split("api/")[0].rstrip("/") if "api/" in self.base_url else "https://github.com"
        self.github_client = self._get_github_client()
        self.repo = None
        self.pr_num = None
        self.pr = None
        self.issue_main = None
        self.github_user_id = None
        self.diff_files = None
        self.git_files = None
        self.incremental = IncrementalPR(False)
        self._repo_settings_snapshot: tuple[str, str] | None = None
        self._repo_settings_acquired = False
        self._check_run_ids: dict = {}
        self._check_runs_in_progress: set = set()
        self._check_run_base_summaries: dict = {}
        self._check_runs_progress_blocked: set = set()
        self._diff_files_lock = threading.Lock()
        self._published_inline_comment_bodies: list[str] = []
        if pr_url and 'pull' in pr_url:
            self.set_pr(pr_url)
            self.pr_commits = list(self.pr.get_commits())
            if self.pr_commits:
                self.last_commit_id = self.pr_commits[-1]
            else:
                self.last_commit_id = self._get_repo().get_commit(self.pr.head.sha)
            # pr_url for github actions can be as api.github.com, so we need to get the url from the pr object
            self.pr_url = self.get_pr_url()
        elif pr_url and 'issue' in pr_url: #url is an issue
            self.issue_main = self._get_issue_handle(pr_url)
        else: #Instantiated the provider without a PR / Issue
            self.pr_commits = None

    def reset_diff_cache_for_command(self) -> None:
        self.diff_files = None
        if context.exists():
            context.pop("diff_files", None)
        self.incremental = IncrementalPR(False)

    def get_incremental_commits(self, incremental: IncrementalPR | None = None):
        # Constructed per call: a default in the signature is one object shared by every provider that omits it.
        # Invalidate completed diffs when the file scope is being reconfigured.
        self.diff_files = None
        if context.exists():
            context.pop("diff_files", None)
        self.incremental = incremental if incremental is not None else IncrementalPR(False)
        if self.incremental.is_incremental:
            self.unreviewed_files_map = dict()
            self._get_incremental_commits()

    def set_pr(self, pr_url: str):
        repo, pr_num = self._parse_pr_url(pr_url)
        if (self.repo, self.pr_num) != (repo, pr_num):
            self._published_inline_comment_bodies = []
            self._inline_comment_store = None
            self._languages = None
        self.repo, self.pr_num = repo, pr_num
        self.pr = self._get_pr()

    def _get_incremental_commits(self):
        if not self.pr_commits:
            self.pr_commits = list(self.pr.get_commits())

        self.previous_review = self.get_previous_review(full=True, incremental=True)
        if self.previous_review:
            self.incremental.commits_range = self.get_commit_range()
            if self.incremental.commits_range and self.incremental.last_seen_commit is None:
                # Every commit post-dates the review (e.g. the branch was fully rebased), so there
                # is no baseline commit to diff against. Fall back to a full review rather than
                # diffing against a None ref, which silently yields empty original content.
                get_logger().info(
                    "Incremental review cannot anchor a base commit (no commit predates the "
                    "previous review); falling back to a full review"
                )
                self.incremental.is_incremental = False
                return
            # Get all files changed during the commit range

            for commit in self.incremental.commits_range:
                if commit.commit.message.startswith(f"Merge branch '{self._get_repo().default_branch}'"):
                    get_logger().info(f"Skipping merge commit {commit.commit.message}")
                    continue
                self.unreviewed_files_map.update({
                    file.filename: file for file in commit.get_files(commit_files_per_page=300)
                })
        else:
            get_logger().info("No previous review found, will review the entire PR")
            self.incremental.is_incremental = False

    @staticmethod
    def _commit_timeline_date(commit):
        """Prefer the committer date: rebasing rewrites content but preserves the author
        date, so anchoring on it classifies rewritten commits as already-reviewed."""
        committer_date = getattr(getattr(commit.commit, 'committer', None), 'date', None)
        return committer_date or commit.commit.author.date

    def get_commit_range(self):
        last_review_time = self.previous_review.created_at
        first_new_commit_index = None
        for index in range(len(self.pr_commits) - 1, -1, -1):
            if self._commit_timeline_date(self.pr_commits[index]) > last_review_time:
                self.incremental.first_new_commit = self.pr_commits[index]
                first_new_commit_index = index
            else:
                self.incremental.last_seen_commit = self.pr_commits[index]
                break
        return self.pr_commits[first_new_commit_index:] if first_new_commit_index is not None else []

    def get_previous_review(self, *, full: bool, incremental: bool):
        if not (full or incremental):
            raise ValueError("At least one of full or incremental must be True")
        if not getattr(self, "comments", None):
            self.comments = list(self.get_issue_comments())
        identifiers = get_pr_review_comment_identifiers(full=full, incremental=incremental)
        for index in range(len(self.comments) - 1, -1, -1):
            comment = self.comments[index]
            if not comment_matches_any_identity(comment.body, identifiers):
                continue
            try:
                if self.is_comment_authored_by_pr_agent(comment):
                    return comment
            except RuntimeError:
                get_logger().debug("Could not verify the author of a GitHub review anchor")
        return None

    _code_suggestion_publish_exceptions = (GithubException, RequestException)

    def _get_github_client(self):
        self.deployment_type = get_settings().get("GITHUB.DEPLOYMENT_TYPE", "user")
        self.auth = None
        if (env_flag_enabled(REQUIRE_APP_DEPLOYMENT_ENV)
                and str(self.deployment_type).lower() != "app"):
            # Fail closed before any auth branch: with the flag set, a 'user'
            # deployment must never reach the user_token fallback below.
            raise ValueError(
                f"{REQUIRE_APP_DEPLOYMENT_ENV} is set but "
                f"GITHUB.DEPLOYMENT_TYPE is {self.deployment_type!r}; "
                "marketplace builds require deployment_type='app'"
            )
        if self.deployment_type == 'app':
            try:
                private_key = get_settings().github.private_key
                # The app id is an integer in the settings toml. PyJWT >=2.11 requires a
                # string `iss` claim; PyGithub 2.7+ normalizes an int app id to a string
                # upstream (#2955, PyGithub#3272), so the cast is harmless on the 2.10 pin.
                app_id = str(get_settings().github.app_id)
            except AttributeError as e:
                raise ValueError("GitHub app ID and private key are required when using GitHub app deployment") from e
            if not self.installation_id:
                raise ValueError("GitHub app installation ID is required when using GitHub app deployment")
            auth = Auth.AppInstallationAuth(
                Auth.AppAuth(app_id=app_id, private_key=private_key),
                installation_id=self.installation_id,
            )
            self.auth = auth
        elif self.deployment_type == 'user':
            try:
                token = get_settings().github.user_token
            except AttributeError as e:
                raise ValueError(
                    "GitHub token is required when using user deployment. See: "
                    "https://docs.pr-agent.ai/installation/locally/#run-from-source") from e
            self.auth = Auth.Token(token)
        if self.auth:
            github_config = get_settings().github
            # PyGithub 2.x defaults to pacing and retries (0.25s between requests, 1s between
            # writes, 10 retries); these had no equivalent on 1.59. The settings mirror the
            # 1.59 behaviour, so the upgrade stays behaviour-neutral unless an operator opts in.
            seconds_between_requests = github_config.get("seconds_between_requests", 0)
            seconds_between_writes = github_config.get("seconds_between_writes", 0)
            api_retries = github_config.get("api_retries", 0)
            retry = GithubRetry(total=api_retries) if api_retries else None
            return Github(
                auth=self.auth,
                base_url=self.base_url,
                per_page=100,
                seconds_between_requests=seconds_between_requests,
                seconds_between_writes=seconds_between_writes,
                retry=retry,
            )
        else:
            raise ValueError("Could not authenticate to GitHub")

    def _get_repo(self):
        if hasattr(self, 'repo_obj') and \
                hasattr(self.repo_obj, 'full_name') and \
                self.repo_obj.full_name == self.repo:
            return self.repo_obj
        else:
            self.repo_obj = self.github_client.get_repo(self.repo)
            return self.repo_obj


    def _get_pr(self):
        return self._get_repo().get_pull(self.pr_num)

    #Clone related
    def _prepare_clone_url_with_token(self, repo_url_to_clone: str) -> str | None:
        scheme = "https://"

        #For example, to clone:
        #https://github.com/Codium-ai/pr-agent-pro.git
        #Need to embed inside the github token:
        #https://<token>@github.com/Codium-ai/pr-agent-pro.git

        github_token = self.auth.token
        github_base_url = self.base_url_html
        if not all([github_token, github_base_url]):
            get_logger().error("Either missing auth token or missing base url")
            return None
        if scheme not in github_base_url:
            get_logger().error(f"Base url: {redact_credentials(github_base_url)} is missing prefix: {scheme}")
            return None
        github_com = github_base_url.split(scheme)[1]  # e.g. 'github.com' or github.<org>.com
        if not github_com:
            get_logger().error(f"Base url: {redact_credentials(github_base_url)} has an empty base url")
            return None
        if github_com not in repo_url_to_clone:
            get_logger().error(f"url to clone: {redact_credentials(repo_url_to_clone)} "
                               f"does not contain {redact_credentials(github_base_url)}")
            return None
        repo_full_name = repo_url_to_clone.split(github_com)[-1]
        if not repo_full_name:
            get_logger().error(f"url to clone: {redact_credentials(repo_url_to_clone)} is malformed")
            return None

        clone_url = scheme
        if self.deployment_type == 'app':
            clone_url += "git:"
        clone_url += f"{github_token}@{github_com}{repo_full_name}"
        return clone_url
