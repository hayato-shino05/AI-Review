import hashlib
import json

from gitlab import (
    GitlabAuthenticationError,
    GitlabCreateError,
    GitlabError,
    GitlabGetError,
    GitlabUpdateError,
)
from requests.exceptions import RequestException

from pr_agent.algo.git_patch_processing import decode_if_bytes
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from ..git_provider import (
    ConcurrentFileUpdateError,
    FileContentSnapshot,
    get_cached_global_settings,
    get_config_branch,
)

from ._shared import _GITLAB_ACCESS_LEVEL_REPORTER, _is_stale_file_update_error


class FilesMixin:
    def get_pr_file_content(self, file_path: str, branch: str, propagate_errors: bool = False,
                            missing_is_error: bool = False) -> str:
        try:
            file_obj = self.gl.projects.get(self.id_project, lazy=True).files.get(file_path, branch)
            content = file_obj.decode()
            return decode_if_bytes(content)
        except GitlabGetError as e:
            if propagate_errors and (missing_is_error or getattr(e, "response_code", None) != 404):
                raise
            return ''
        except (GitlabError, RequestException, ValueError, AttributeError) as e:
            if propagate_errors:
                raise
            get_logger().warning(f"Error retrieving file {file_path} from branch {branch}: {e}")
            return ''

    def get_pr_file_content_snapshot(self, file_path: str, branch: str) -> FileContentSnapshot:
        try:
            file_obj = self.gl.projects.get(self.id_project, lazy=True).files.get(file_path, branch)
        except GitlabGetError as e:
            if getattr(e, "response_code", None) != 404:
                raise
            return FileContentSnapshot("", False, None)
        contents = decode_if_bytes(file_obj.decode())
        if not isinstance(contents, str):
            raise TypeError("GitLab file snapshot must contain text")
        if not isinstance(file_obj.last_commit_id, str) or not file_obj.last_commit_id:
            raise ValueError("GitLab file snapshot is missing its last commit ID")
        return FileContentSnapshot(contents, True, file_obj.last_commit_id)

    def create_or_update_pr_file(
        self, file_path: str, branch: str, contents="", message="", *, expected_snapshot: FileContentSnapshot
    ) -> None:
        """Create or replace a file only against the captured file state."""
        if int(self.mr.source_project_id) != int(self.mr.target_project_id):
            raise ValueError("Cannot write to a fork merge request")
        try:
            if expected_snapshot.exists and (
                not isinstance(expected_snapshot.revision, str) or not expected_snapshot.revision
            ):
                raise ValueError("GitLab file update requires the captured last commit ID")
            project = self.gl.projects.get(self.id_project)

            if not message:
                action = "Update" if contents else "Create"
                message = f"{action} {file_path}"

            try:
                existing_file = project.files.get(file_path, branch)
            except GitlabGetError as e:
                if getattr(e, "response_code", None) != 404:
                    raise
                if expected_snapshot.exists:
                    raise ConcurrentFileUpdateError("The file disappeared after the changelog snapshot") from e
                try:
                    project.files.create({
                        'file_path': file_path,
                        'branch': branch,
                        'content': contents,
                        'commit_message': message
                    })
                except GitlabCreateError as create_error:
                    error_message = str(getattr(create_error, "error_message", create_error)).strip().lower()
                    if (getattr(create_error, "response_code", None) == 400
                            and error_message == "a file with this name already exists"):
                        get_logger().warning(
                            f"Concurrent changelog creation rejected for file {file_path} in branch {branch}"
                        )
                        raise ConcurrentFileUpdateError(
                            "The file appeared after the changelog snapshot"
                        ) from create_error
                    raise
                get_logger().debug(f"Created file {file_path} in branch {branch}")
            else:
                if not expected_snapshot.exists:
                    raise ConcurrentFileUpdateError("The file appeared after the changelog snapshot")
                existing_file.content = contents
                existing_file.last_commit_id = expected_snapshot.revision
                try:
                    existing_file.save(branch=branch, commit_message=message)
                except GitlabUpdateError as e:
                    if _is_stale_file_update_error(e):
                        get_logger().warning(
                            f"Concurrent changelog edit rejected for file {file_path} in branch {branch}: {e}"
                        )
                        raise ConcurrentFileUpdateError(
                            "The file changed after the changelog snapshot"
                        ) from e
                    raise
                get_logger().debug(f"Updated file {file_path} in branch {branch}")
        except GitlabAuthenticationError as e:
            get_logger().error(f"Authentication failed while creating/updating file {file_path} "
                               f"in branch {branch}: {e}")
            raise
        except (GitlabCreateError, GitlabUpdateError) as e:
            get_logger().error(f"Permission denied or validation error for file {file_path} in branch {branch}: {e}")
            raise
        except (GitlabError, RequestException) as e:
            get_logger().exception(f"Unexpected error creating/updating file {file_path} in branch {branch}: {e}")
            raise

    def get_languages(self):
        if not hasattr(self, "_languages"):
            self._languages = self.gl.projects.get(self.id_project, lazy=True).languages()
        return self._languages

    def get_repo_settings(self):
        # A real acquisition starts before global work, which can itself fail.
        self._resolved_config_branch = ""
        self._repo_settings_failed = True
        settings_files = []
        global_settings = self._get_global_repo_settings()
        if global_settings:
            settings_files.append(("global", global_settings))
        group_settings = self._get_group_repo_settings()
        if group_settings:
            settings_files.append(("group", group_settings))
        try:
            project = self.gl.projects.get(self.id_project, lazy=True)
            contents = None
            config_branch = get_config_branch()
            if config_branch:
                try:
                    root_file = project.files.get(file_path='.pr_agent.toml', ref=config_branch)
                    contents = root_file.decode()
                    self._resolved_config_branch = self._settings_commit_id(root_file.commit_id)
                except GitlabGetError as e:
                    # Fall back to the default branch only for a missing branch/file (404); let
                    # other errors propagate so a fallback cannot mask them and apply unintended
                    # settings.
                    if getattr(e, "response_code", None) != 404:
                        raise
                    get_logger().debug(
                        f"No .pr_agent.toml on branch '{config_branch}', falling back to default branch")
            if contents is None:
                main_branch = self._project_default_branch()
                root_file = project.files.get(file_path='.pr_agent.toml', ref=main_branch)
                contents = root_file.decode()
                self._resolved_config_branch = self._settings_commit_id(root_file.commit_id)
            self._repo_settings_failed = False
            if contents:
                settings_files.append(("local", contents))
        except GitlabGetError as e:
            if getattr(e, "response_code", None) == 404:
                self._repo_settings_failed = False
                get_logger().debug("No local .pr_agent.toml found; using existing settings")
            else:
                get_logger().warning(f"Failed to load local .pr_agent.toml file, error: {e}")
        except (GitlabError, RequestException, AttributeError, ValueError) as e:
            get_logger().warning(f"Failed to load local .pr_agent.toml file, error: {e}")
        return settings_files or ""

    @staticmethod
    def _settings_commit_id(value: str) -> str:
        """Require an immutable GitLab commit ID before retaining a settings snapshot."""
        if not isinstance(value, str) or not value:
            raise ValueError("Missing or invalid GitLab settings commit ID")
        return value

    def get_repo_settings_tree(self, ref: str = "") -> tuple[list[str], str]:
        """List nested configs at the commit that supplied the root or its absence.

        A successful root response supplies its commit without an extra lookup.
        A missing root has no identity: resolve the requested/default ref, then
        confirm the root is still absent at that immutable commit before listing.
        If a root appeared, skip nested settings for this acquisition because the
        caller has already applied the original root result.
        """
        if (not getattr(self, "gl", None) or not getattr(self, "id_project", None)
                or getattr(self, "_repo_settings_failed", False)):
            return [], ""
        project = self.gl.projects.get(self.id_project, lazy=True)
        root_commit = getattr(self, "_resolved_config_branch", "")
        if root_commit:
            try:
                return self._get_config_tree_paths(project, root_commit), root_commit
            except GitlabGetError as e:
                if getattr(e, "response_code", None) != 404:
                    raise
                get_logger().debug("The root settings commit has no tree; skipping nested settings")
                return [], ""

        self._repo_settings_failed = True
        default_ref = self._project_default_branch()
        refs = [ref] if ref else []
        if default_ref not in refs:
            refs.append(default_ref)
        for candidate_ref in refs:
            try:
                commit = self._settings_commit_id(project.commits.get(candidate_ref).id)
                try:
                    project.files.get(file_path=".pr_agent.toml", ref=commit)
                except GitlabGetError as e:
                    if getattr(e, "response_code", None) != 404:
                        raise
                else:
                    get_logger().debug("Root settings appeared during acquisition; skipping nested settings")
                    return [], ""
                paths = self._get_config_tree_paths(project, commit)
            except GitlabGetError as e:
                if getattr(e, "response_code", None) != 404:
                    raise
                continue
            self._resolved_config_branch = commit
            self._repo_settings_failed = False
            return paths, commit
        get_logger().debug("No repository tree found for per-directory settings; skipping")
        return [], ""

    def _get_config_tree_paths(self, project, ref: str) -> list[str]:
        """Reuse complete settings-tree paths at a pinned revision within this provider."""
        max_pages = get_settings().config.per_directory_settings_max_tree_pages
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            return self._list_config_tree_paths(project, ref)
        key = (self.id_project, ref, max_pages)
        cached = getattr(self, "_config_tree_paths_cache", None)
        if cached is not None and cached[0] == key:
            return list(cached[1])
        paths = self._list_config_tree_paths(project, ref)
        # Retain only nonempty, complete results; incomplete discovery also returns [].
        if paths:
            self._config_tree_paths_cache = (key, tuple(paths))
        return paths

    @staticmethod
    def _list_config_tree_paths(project, ref: str) -> list[str]:
        """Return the `.pr_agent.toml` blob paths of the recursive tree at *ref*, paginated.

        Give up with a warning (and no paths) when the tree needs more pages than
        ``per_directory_settings_max_tree_pages`` allows, rather than applying an
        incomplete subset of nested configs.
        """
        max_pages = get_settings().config.per_directory_settings_max_tree_pages
        if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
            get_logger().warning("Invalid per-directory tree page limit; skipping nested settings")
            return []
        paths = []
        for page in range(1, max_pages + 1):
            tree = project.repository_tree(ref=ref, recursive=True, page=page, per_page=100)
            paths.extend(
                item["path"] for item in tree
                if item.get("type") == "blob"
                and (item.get("path") or "").split("/")[-1] == ".pr_agent.toml"
            )
            if len(tree) < 100:
                return paths
        get_logger().warning("Per-directory tree page limit reached; skipping incomplete nested settings discovery")
        return []

    def get_repo_settings_contents(self, paths: list[str], ref: str) -> dict[str, bytes]:
        """Fetch raw content of per-directory settings files at *ref*."""
        if not getattr(self, "gl", None) or not getattr(self, "id_project", None):
            return {}
        project = self.gl.projects.get(self.id_project, lazy=True)  # one handle for the whole loop
        result: dict[str, bytes] = {}
        for path in paths:
            try:
                content = project.files.get(file_path=path, ref=ref).decode()
                if isinstance(content, str):
                    content = content.encode("utf-8")
                result[path] = content
            except GitlabGetError as e:
                if getattr(e, "response_code", None) == 404:
                    get_logger().warning(
                        f"Per-directory settings file '{path}' not found at ref '{ref}'; skipping"
                    )
                else:
                    raise
        return result

    def _get_group_repo_settings(self) -> bytes | str:
        """Load only the closest subgroup's settings, excluding the global top-level group."""
        settings = get_settings()
        if not settings.config.use_global_settings_file or not getattr(
                settings.config, "use_group_settings_file", False):
            return ""
        settings_repo = settings.config.global_settings_repo
        if not settings_repo:
            return ""
        project_path = str(self.id_project or "")
        if project_path.isascii() and project_path.isdigit():
            try:
                project_path = self.gl.projects.get(project_path).path_with_namespace
            except (GitlabError, RequestException, AttributeError):
                get_logger().warning("Failed to resolve GitLab project path for subgroup settings")
                return ""
        if not isinstance(project_path, str):
            return ""
        namespace = project_path.split("/")[:-1]
        for depth in range(len(namespace), 1, -1):
            group = "/".join(namespace[:depth])
            contents = get_cached_global_settings(
                self._get_global_settings_cache_key(group),
                lambda group=group: self._fetch_global_repo_settings(group, settings_repo))
            # python-gitlab returns bytes for a found file, including b"". An empty
            # closest file still wins; only the absent sentinel (str "") falls back.
            if contents != "":
                return contents
        return ""

    def _get_global_settings_cache_key(self, group: str) -> str:
        """Scope both tiers to the settings project and the client's actual credentials."""
        host = getattr(self, "gitlab_url", None)
        settings_repo = get_settings().config.global_settings_repo
        credentials = []
        for auth_type in ("oauth_token", "private_token", "job_token"):
            token = getattr(self.gl, auth_type, None)
            if isinstance(token, str) and token:
                credentials.append((auth_type, token))
        if not isinstance(host, str) or not host or not isinstance(settings_repo, str) or not credentials:
            # Unknown credentials must never share another request's cached settings.
            return ""
        identity = hashlib.sha256(json.dumps(credentials).encode("utf-8")).hexdigest()
        return json.dumps(("gitlab", host.rstrip("/"), group, settings_repo, identity))

    def _fetch_global_repo_settings(self, group, settings_repo):
        try:
            project = self.gl.projects.get(f"{group}/{settings_repo}")
            return project.files.get(file_path='.pr_agent.toml', ref=project.default_branch).decode()
        except GitlabGetError as e:
            if e.response_code in (403, 404):
                # A missing/inaccessible settings project or file is an expected fallback.
                return ""
            raise

    def get_repo_file_content(self, file_path: str, from_default_branch: bool = False):
        try:
            project = self.gl.projects.get(self.id_project, lazy=True)
            # Read from the MR target branch (the branch being merged into), matching the other
            # providers; fall back to the project default branch outside of an MR context, or
            # always when from_default_branch is requested.
            if from_default_branch:
                ref = self._project_default_branch()
            else:
                ref = getattr(self.mr, "target_branch", None) or self._project_default_branch()
            contents = project.files.get(file_path=file_path, ref=ref).decode()
            return decode_if_bytes(contents)
        except GitlabGetError as e:
            # A missing optional file is expected, but transient/provider failures must reach
            # repo_context so the failed result is not cached as a successful empty context.
            if getattr(e, "response_code", None) == 404:
                return ""
            raise

    def list_repo_directory(self, dir_path: str, from_default_branch: bool = False) -> list[str] | None:
        try:
            project = self.gl.projects.get(self.id_project, lazy=True)
            if from_default_branch:
                ref = self._project_default_branch()
            else:
                ref = getattr(self.mr, "target_branch", None) or self._project_default_branch()
            paths = []
            for page in range(1, 11):
                tree = project.repository_tree(path=dir_path, ref=ref, recursive=False, page=page, per_page=100)
                paths.extend(entry["path"] for entry in tree if entry.get("type") == "blob")
                if len(tree) < 100:
                    break
            else:
                get_logger().warning(f"GitLab directory listing stopped at 1,000 entries: {dir_path}")
            return paths
        except GitlabGetError as e:
            if getattr(e, "response_code", None) == 404:
                return []
            raise

    def get_sibling_repo_file_content(self, repo_id: str, file_path: str, from_default_branch: bool = False):
        try:
            repo_id = (repo_id or "").strip().strip("/")
            file_path = (file_path or "").strip().lstrip("/")
            if not repo_id or not file_path:
                return ""
            if not self.is_sibling_repo_allowed(repo_id):
                get_logger().warning(f"Ignoring sibling repo absent from the host allowlist: {repo_id}")
                return ""
            project = self.gl.projects.get(repo_id)
            resolved_path = project.path_with_namespace
            current_namespace = self.get_owning_namespace(resolved=True)
            numeric_id = repo_id.isascii() and repo_id.isdigit()
            identity_matches = str(project.id) == repo_id if numeric_id else resolved_path == repo_id
            if (not isinstance(resolved_path, str) or "/" not in resolved_path or not identity_matches
                    or not current_namespace or resolved_path.split("/")[0] != current_namespace):
                get_logger().warning(f"Ignoring out-of-namespace sibling repo in repo context: {repo_id}")
                return ""
            if not self._requester_can_read_sibling_project(project):
                get_logger().warning(
                    f"Ignoring sibling repo context file the review requester cannot read: {repo_id}"
                )
                return ""
            contents = project.files.get(file_path=file_path, ref=project.default_branch).decode()
            return decode_if_bytes(contents)
        except GitlabGetError as e:
            # A missing optional file is expected, but transient/provider failures must reach
            # repo_context so the failed result is not cached as a successful empty context.
            if getattr(e, "response_code", None) == 404:
                return ""
            raise

    def _get_review_requester_id(self) -> int | None:
        # Prefer the authenticated command actor when one is known: comment commands can pass
        # arbitrary arguments, so sibling context must be authorized against whoever actually
        # issued the command, not the MR author. Fall back to the MR author only when no actor
        # is recorded (CLI runs), and fail closed without either identity.
        requester_id = getattr(self, "_command_actor", None)
        if requester_id:
            return requester_id
        mr = getattr(self, "mr", None)
        author = getattr(mr, "author", None) if mr is not None else None
        if isinstance(author, dict):
            return author.get("id")
        if author is not None:
            return getattr(author, "id", None)
        return None

    def _requester_can_read_sibling_project(self, project) -> bool:
        # Public projects are readable by any instance user, including external users.
        visibility = getattr(project, "visibility", None)
        if visibility == "public":
            return True
        requester_id = self._get_review_requester_id()
        if not requester_id:
            return False
        if visibility == "internal":
            # Internal projects are visible to every signed-in instance user who is not an
            # external user; membership is not required. Only a positive "external" verdict
            # rejects here; an unknown flag falls through to the membership check and fails
            # closed, since external users cannot be granted internal access as members either.
            try:
                user = self.gl.users.get(requester_id)
            except GitlabGetError as e:
                # A definitive 404 (no such user) means denial; provider/network failures are
                # not a verdict and must surface as a fetch error instead of a silent skip.
                if getattr(e, "response_code", None) == 404:
                    return False
                raise
            if getattr(user, "external", None) is False:
                return True
        try:
            member = project.members_all.get(requester_id)
        except GitlabGetError as e:
            # A definitive 404 (not a member) means denial; auth/provider failures are not a
            # verdict and must surface as a fetch error instead of silently dropping the file.
            if getattr(e, "response_code", None) == 404:
                return False
            raise
        access_level = getattr(member, "access_level", None)
        # Reading repository source code requires at least Reporter-level access; Guests,
        # minimal-access members, and unknown levels are rejected. Requiring positive membership
        # with that level also fails closed for external users, whom GitLab forbids from
        # internal projects, and for low-access members of private projects.
        return isinstance(access_level, int) and access_level >= _GITLAB_ACCESS_LEVEL_REPORTER

    def get_repo_context_ref(self, from_default_branch: bool = False) -> str | None:
        # The MR target branch (the branch being merged into) is the cached revision; the
        # project default branch is consulted when from_default_branch is requested or no MR
        # target exists, mirroring get_repo_file_content. Both are branch names, so the project
        # is fetched at most once per provider rather than on every repo-context read.
        if not from_default_branch:
            target_branch = getattr(self.mr, "target_branch", None)
            if target_branch:
                return target_branch
        return self._project_default_branch()
