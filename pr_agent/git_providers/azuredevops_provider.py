from __future__ import annotations

from collections import Counter
from urllib.parse import quote, unquote, urlparse

from ..agent.request_policy import policy_metadata, policy_value
from ..algo.comment_identity import (
    PRCodeSuggestionsIdentity,
    get_pr_review_comment_identifiers,
)
from ..algo.language_handler import build_language_file_matcher
from ..config_loader import get_settings, get_verbosity_level
from ..log import get_logger
from .azuredevops_mixins import (  # noqa: F401  (mixin classes are part of this module's public surface)
    DiffMixin,
    IdentityMixin,
    IncrementalMixin,
    PublishMixin,
    SettingsMixin,
    ThreadsMixin,
)
from .azuredevops_mixins.ado_shared import (  # noqa: F401  (kept importable from this legacy path)
    ADO_APP_CLIENT_DEFAULT_ID,
    AZURE_AGENT_PROGRESS_MARKER,
    AZURE_AGENT_RESPONSE_MARKER,
    AZURE_DEVOPS_AVAILABLE,
    MAX_PR_DESCRIPTION_AZURE_LENGTH,
    _FALLBACK_SUGGESTIONS_HEADER,
    _SUGGESTIONS_HEADER_PREFIX,
)
from .git_provider import GitProvider, cache_languages

try:
    # noinspection PyUnresolvedReferences
    from azure.devops.connection import Connection
    from azure.devops.released.git import GitClient, GitVersionDescriptor
    from azure.devops.released.work_item_tracking import WorkItemTrackingClient
    from azure.identity import DefaultAzureCredential
    from msrest.authentication import BasicAuthentication
except ImportError:
    pass


class AzureDevopsProvider(ThreadsMixin, IdentityMixin, DiffMixin, IncrementalMixin, PublishMixin, SettingsMixin, GitProvider):
    def get_request_policy_metadata(self, required_fields: set[str]) -> dict:
        source = self.pr.source_ref_name
        target = self.pr.target_ref_name
        return policy_metadata(title=self.pr.title, sender=policy_value(self.pr, "created_by", "unique_name"),
                               repo_full_name=f"{self.workspace_slug}/{self.repo_slug}",
                               source_branch=source.removeprefix("refs/heads/") if source else None,
                               target_branch=target.removeprefix("refs/heads/") if target else None,
                               labels=self.get_pr_labels() if "labels" in required_fields else ())

    _INCREMENTAL_ANCHOR_PREFIXES = {
        "review": get_pr_review_comment_identifiers(full=True, incremental=True),
        "suggestions": (
            PRCodeSuggestionsIdentity.SUMMARY.value,
            PRCodeSuggestionsIdentity.NO_SUGGESTIONS.value,
            PRCodeSuggestionsIdentity.UNANCHORED.value,
            _SUGGESTIONS_HEADER_PREFIX,
            _FALLBACK_SUGGESTIONS_HEADER,
            "**Suggestion:**",
        ),
    }

    _AGENT_COMMENT_IDENTIFIERS = get_pr_review_comment_identifiers(full=True, incremental=True) + (
        PRCodeSuggestionsIdentity.SUMMARY.value,
        PRCodeSuggestionsIdentity.NO_SUGGESTIONS.value,
        PRCodeSuggestionsIdentity.UNANCHORED.value,
        _SUGGESTIONS_HEADER_PREFIX,
        _FALLBACK_SUGGESTIONS_HEADER,
    )

    def __init__(
            self, pr_url: str | None = None, incremental: bool | None = False
    ):
        if not AZURE_DEVOPS_AVAILABLE:
            raise ImportError(
                "Azure DevOps provider is not available. Install it with `pip install 'pr-agent[azure]'`."
            )

        self.azure_devops_client, self.azure_devops_board_client = self._get_azure_devops_client()
        self.diff_files = None
        self._diff_path_map = None
        self._pr_iteration_changes_cache = None
        self.workspace_slug = None
        self.repo_slug = None
        self.repo = None
        self.pr_num = None
        self.pr = None
        self.temp_comments = []
        self.incremental = incremental
        self.unreviewed_files_map = {}
        self.pr_commits = None
        self.previous_review = None
        self._published_inline_comment_bodies = []
        self._inline_comment_store = None
        self._threads_cache = None
        if pr_url:
            self.set_pr(pr_url)

    def is_supported(self, capability: str) -> bool:
        return True

    def supports_incremental_kind(self, kind: str) -> bool:
        return kind in self._INCREMENTAL_ANCHOR_PREFIXES

    def supports_code_suggestion_state(self) -> bool:
        return True

    def supports_threaded_pr_questions(self) -> bool:
        return True

    def supports_line_question_history(self) -> bool:
        return True

    def supports_thread_resolution(self) -> bool:
        return True

    def supports_linked_work_item_tickets(self) -> bool:
        return True

    def set_pr(self, pr_url: str):
        self.diff_files = None
        self._diff_path_map = None
        self._pr_iteration_changes_cache = None
        self._languages = None
        self.pr_commits = None
        self.previous_review = None
        self.unreviewed_files_map = {}
        self.temp_comments = []
        self._published_inline_comment_bodies = []
        self._inline_comment_store = None
        self._threads_cache = None
        self.pr_url = pr_url
        self.workspace_slug, self.repo_slug, self.pr_num = self._parse_pr_url(pr_url)
        self.pr = self._get_pr()

    @staticmethod
    def _parse_pr_url(pr_url: str) -> tuple[str, str, int]:
        parsed_url = urlparse(pr_url)
        path_parts = parsed_url.path.strip("/").split("/")
        num_parts = len(path_parts)
        if num_parts < 5:
            raise ValueError("The provided URL has insufficient path components for an Azure DevOps PR URL")

        # Verify that the second-to-last path component is "pullrequest"
        if path_parts[num_parts - 2] != "pullrequest":
            raise ValueError("The provided URL does not follow the expected Azure DevOps PR URL format")

        # Decode percent-encoding (e.g. %20) so project/repo names with spaces
        # match what the Azure DevOps REST client expects (e.g. "Dev Project")
        workspace_slug = unquote(path_parts[num_parts - 5])
        repo_slug = unquote(path_parts[num_parts - 3])
        try:
            pr_number = int(path_parts[num_parts - 1])
        except ValueError as e:
            raise ValueError("Cannot parse PR number in the provided URL") from e

        return workspace_slug, repo_slug, pr_number

    @staticmethod
    def _get_azure_devops_client() -> tuple[GitClient, WorkItemTrackingClient]:
        org = get_settings().azure_devops.get("org", None)
        pat = get_settings().azure_devops.get("pat", None)

        if not org:
            raise ValueError("Azure DevOps organization is required")

        if pat:
            auth_token = pat
        else:
            try:
                # try to use azure default credentials
                # see https://learn.microsoft.com/en-us/python/api/overview/azure/identity-readme?view=azure-python
                # for usage and env var configuration of user-assigned managed identity, local machine auth etc.
                get_logger().info("No PAT found in settings, trying to use Azure Default Credentials.")
                credentials = DefaultAzureCredential()
                accessToken = credentials.get_token(ADO_APP_CLIENT_DEFAULT_ID)
                auth_token = accessToken.token
            except Exception as e:
                get_logger().error(f"No PAT found in settings, and Azure Default Authentication failed, error: {e}")
                raise

        credentials = BasicAuthentication("", auth_token)
        azure_devops_connection = Connection(base_url=org, creds=credentials)
        azure_devops_client = azure_devops_connection.clients.get_git_client()
        azure_devops_board_client = azure_devops_connection.clients.get_work_item_tracking_client()

        return azure_devops_client, azure_devops_board_client

    def _get_repo(self):
        if self.repo is None:
            self.repo = self.azure_devops_client.get_repository(
                project=self.workspace_slug, repository_id=self.repo_slug
            )
        return self.repo

    def _get_pr(self):
        self.pr = self.azure_devops_client.get_pull_request_by_id(
            pull_request_id=self.pr_num, project=self.workspace_slug
        )
        return self.pr

    def get_commit_messages(self) -> str:
        return ""  # not implemented yet

    def get_pr_id(self):
        try:
            pr_id = f"{self.workspace_slug}/{self.repo_slug}/{self.pr_num}"
            return pr_id
        except Exception as e:
            if get_verbosity_level() >= 2:
                get_logger().info(f"Failed to get PR id, error: {e}")
            return ""

    def get_line_link(self, relevant_file: str, relevant_line_start: int, relevant_line_end: int = None) -> str:
        return f"{self.pr_url}?_a=files&path={quote(relevant_file, safe='')}"

    def get_comment_url(self, comment) -> str:
        return self.pr_url + "?discussionId=" + str(comment.thread_id)

    def get_pr_head_sha(self) -> str:
        # Read the source revision from the same field `reconcile_code_suggestion_threads`
        # already treats as head. `last_commit_id` is not always populated, so without
        # this override the base hook returns "" and an Azure review cannot resolve
        # absent findings after a head change, which is the defect #3431 was filed against.
        head = getattr(getattr(self.pr, "last_merge_commit", None), "commit_id", None)
        return head if isinstance(head, str) else ""

    def get_latest_commit_url(self) -> str:
        commits = self.azure_devops_client.get_pull_request_commits(self.repo_slug, self.pr_num, self.workspace_slug)
        if not commits:
            # a PR force-pushed back onto its base has zero commits; fall back to the base-class contract
            return ""
        last = commits[0]
        # workspace/repo slugs are stored decoded (e.g. "Dev Project") for the REST API,
        # so re-encode them when building a web URL to avoid raw spaces in markdown output
        workspace = quote(self.workspace_slug, safe='')
        repo = quote(self.repo_slug, safe='')
        url = self.azure_devops_client.normalized_url + "/" + workspace + "/_git/" + repo + "/commit/" + last.commit_id
        return url

    def get_linked_work_items(self) -> list:
        """
        Get linked work items from the PR.
        """
        work_item_refs = list(
            self.azure_devops_client.get_pull_request_work_item_refs(
                project=self.workspace_slug,
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
            )
        )
        if not work_item_refs:
            return []

        ids = []
        seen_ids = set()
        for work_item_ref in work_item_refs:
            raw_id = work_item_ref.id
            if not isinstance(raw_id, str):
                raise TypeError("Azure linked work item ID must be a string")
            if not raw_id.strip():
                raise ValueError("Azure linked work item ID must not be blank")
            work_item_id = int(raw_id, 10)
            if work_item_id not in seen_ids:
                seen_ids.add(work_item_id)
                ids.append(work_item_id)

        if len(ids) > 200:
            raise ValueError("Azure linked work item acquisition exceeds the 200-ID request limit")
        return self.get_work_items(ids)

    def get_work_items(self, work_item_ids: list) -> list:
        """
        Get work items by their IDs.
        """
        raw_work_items = list(
            self.azure_devops_board_client.get_work_items(
                project=self.workspace_slug,
                ids=work_item_ids,
                error_policy="Fail",
            )
        )
        returned_ids = []
        for item in raw_work_items:
            if type(item.id) is not int:
                raise TypeError("Azure work item response ID must be an integer")
            returned_ids.append(item.id)

        if (
            len(returned_ids) != len(work_item_ids)
            or len(set(returned_ids)) != len(returned_ids)
            or set(returned_ids) != set(work_item_ids)
        ):
            raise ValueError("Azure work item response is incomplete")

        work_items = []
        for item in raw_work_items:
            work_items.append(
                {
                    "id": item.id,
                    "title": item.fields.get("System.Title", ""),
                    "url": item.url,
                    "body": item.fields.get("System.Description", ""),
                    "acceptance_criteria": item.fields.get(
                        "Microsoft.VSTS.Common.AcceptanceCriteria", ""
                    ),
                    "tags": item.fields.get("System.Tags", "").split("; ")
                    if item.fields.get("System.Tags")
                    else [],
                }
            )
        return work_items

    def get_title(self):
        return self.pr.title

    @cache_languages
    def get_languages(self):
        # Return {language name: percentage}, like the other providers. Keys are
        # language NAMES (e.g. "Python"), not raw extensions: the consumer
        # sort_files_by_main_languages() maps each name back to its extensions, so
        # returning extensions ("py") silently drops every file into the "Other"
        # bucket and defeats the prioritisation. Use the shared configured
        # filename matcher so all providers apply the same rules. Percentages are
        # computed over the repository's blob inventory (not the PR change set),
        # so transient files or untouched files in the PR cannot skew the ranking.
        lang_map = get_settings().get("language_extension_map_org", {}) or {}
        get_language = build_language_file_matcher(lang_map)

        # Azure may omit merge metadata for a PR; without a target commit there is no
        # reliable revision to enumerate, so mirror the empty-map fallback used by the
        # other providers for unrecognized repositories.
        target_commit = getattr(self.pr, "last_merge_target_commit", None)
        if target_commit is None or not getattr(target_commit, "commit_id", None):
            return {}

        files = self.azure_devops_client.get_items(
            project=self.workspace_slug,
            repository_id=self.repo_slug,
            recursion_level="Full",
            include_content_metadata=True,
            include_links=False,
            download=False,
            version_descriptor=GitVersionDescriptor(
                version=target_commit.commit_id, version_type="commit"
            ),
        )

        lang_count = Counter()
        for f in files:
            if f.git_object_type != "blob" or not f.path:
                continue
            language = get_language(f.path)
            if language:
                lang_count[language] += 1

        total = sum(lang_count.values()) or 1
        return {lang: count / total * 100 for lang, count in lang_count.items()}

    def get_pr_branch(self):
        pr_info = self.azure_devops_client.get_pull_request_by_id(
            project=self.workspace_slug, pull_request_id=self.pr_num
        )
        source_branch = pr_info.source_ref_name.removeprefix("refs/heads/")
        return source_branch

    def get_user_id(self):
        return 0

    def get_pr_description_full(self) -> str:
        return self.pr.description
