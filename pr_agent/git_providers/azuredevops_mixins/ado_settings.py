from __future__ import annotations

from urllib.parse import urlparse

from pr_agent.config_loader import get_settings, get_verbosity_level
from pr_agent.log import get_logger

from .ado_shared import _is_not_found_error

try:
    # noinspection PyUnresolvedReferences
    from azure.devops.released.git import GitVersionDescriptor
except ImportError:
    pass


class SettingsMixin:
    def get_repo_settings(self):
        settings_files = []
        global_settings = self._get_global_repo_settings()
        if global_settings:
            settings_files.append(("global", global_settings))
        try:
            contents = self.azure_devops_client.get_item_content(
                repository_id=self.repo_slug,
                project=self.workspace_slug,
                download=False,
                include_content_metadata=False,
                include_content=True,
                path=".pr_agent.toml",
            )
            settings_files.append(("local", b"".join(list(contents))))
        except Exception as e:
            # GitItemNotFoundException is the normal case here, a repository with no
            # .pr_agent.toml, so it is not reported as a failure. It is not proof the file
            # is absent though: Azure raises the same exception when the token lacks read
            # permission for the path, which would silently drop the repository settings.
            # The cause cannot be told apart from the exception, so leave a trace at a
            # level that costs nothing per run and surfaces when someone goes looking.
            if _is_not_found_error(e):
                get_logger().debug(
                    f"No repository .pr_agent.toml was read for {self.repo_slug}; it is absent or "
                    f"not readable by this token, error: {e}")
            else:
                get_logger().error(
                    f"Failed to get the repository's .pr_agent.toml; it will not be applied for this "
                    f"run, error: {e}")
        return settings_files or ""

    def get_owning_namespace(self) -> str | None:
        # In Azure DevOps the owning namespace is the organization, not the project
        # (the org contains projects which contain repos). It is configured via
        # azure_devops.org, which may be a bare org name or a full collection URL.
        org = get_settings().azure_devops.get("org", None)
        if not org:
            return None
        parsed = urlparse(org)
        if parsed.scheme and parsed.netloc:
            path_first = parsed.path.strip("/").split("/")[0]
            return path_first or parsed.netloc.split(".")[0]
        return str(org)

    def _get_global_settings_cache_key(self, org: str) -> str:
        return f"azure-devops:{org}:{self.workspace_slug}"

    def _fetch_global_repo_settings(self, org, settings_repo):
        # The org-wide settings repository lives in the same project as the current repository
        # (Azure DevOps orgs contain projects, not repos directly, so there is no repo
        # addressable purely from the org name).
        try:
            contents = self.azure_devops_client.get_item_content(
                repository_id=settings_repo,
                project=self.workspace_slug,
                download=False,
                include_content_metadata=False,
                include_content=True,
                path=".pr_agent.toml",
            )
            return b"".join(list(contents))
        except Exception as e:
            if _is_not_found_error(e):
                return ""
            raise

    def get_repo_file_content(self, file_path: str, from_default_branch: bool = False):
        try:
            # Read from the PR target (base) commit, matching the other providers. When
            # from_default_branch is requested, omit the version so the default branch is used.
            if from_default_branch:
                version = None
            else:
                version = GitVersionDescriptor(
                    version=self.pr.last_merge_target_commit.commit_id, version_type="commit"
                )
            item = self.azure_devops_client.get_item(
                repository_id=self.repo_slug,
                path=file_path,
                project=self.workspace_slug,
                version_descriptor=version,
                download=False,
                include_content=True,
            )
            return item.content or ""
        except Exception as e:
            if get_verbosity_level() >= 2:
                get_logger().warning(f"Failed to load repo file: {file_path}, error: {e}")
            if _is_not_found_error(e):
                return ""
            raise

    def get_repo_context_ref(self, from_default_branch: bool = False) -> str | None:
        # The PR target (base) commit is the cached revision; the default branch is selected by
        # omitting the version, so it carries no explicit ref, mirroring get_repo_file_content.
        if from_default_branch:
            return None
        return self.pr.last_merge_target_commit.commit_id
