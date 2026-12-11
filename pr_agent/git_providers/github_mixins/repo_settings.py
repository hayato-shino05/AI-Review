import binascii

from github import GithubException
from requests.exceptions import RequestException

from pr_agent.config_loader import get_settings
from pr_agent.git_providers.git_provider import cache_languages, get_config_branch
from pr_agent.log import get_logger

from ._cache import (
    _REPO_FETCH_CACHE_TTL_SECONDS,
    _repo_file_content_cache,
    _repo_languages_cache,
    _repo_settings_cache,
    _shared_cache_get,
    _shared_cache_put,
)


class RepoSettingsMixin:
    @cache_languages
    def get_languages(self):
        repo = getattr(self, "repo", None)
        cache_key = (repo, getattr(self, "base_url", "")) if repo else None
        if cache_key is not None:
            cached = _shared_cache_get(_repo_languages_cache, cache_key)
            if cached is not None:
                return cached
        languages = self._get_repo().get_languages()
        if cache_key is not None:
            _shared_cache_put(_repo_languages_cache, cache_key, languages,
                              _REPO_FETCH_CACHE_TTL_SECONDS)
        return languages

    def _resolve_settings_snapshot(self, ref: str) -> tuple[str, str]:
        commit = self.repo_obj.get_commit(ref)
        # PyGithub initially derives sha from the URL, which can still name a branch.
        commit.complete()
        return commit.sha, commit.commit.tree.sha

    def _repo_settings_cache_key(self):
        """Process-cache key for the repo `.pr_agent.toml` fetch, or None to bypass."""
        repo = getattr(self, "repo", None)
        if not repo:
            return None
        try:
            config_branch = get_config_branch()
            global_scope = (
                bool(get_settings().config.use_global_settings_file),
                get_settings().config.global_settings_repo,
            )
        except Exception:
            config_branch, global_scope = "", None
        return (repo, getattr(self, "base_url", ""), config_branch, global_scope)

    def get_repo_settings(self):
        self._repo_settings_snapshot = None
        self._repo_settings_acquired = True
        cache_key = self._repo_settings_cache_key()
        if cache_key is not None:
            cached = _shared_cache_get(_repo_settings_cache, cache_key)
            if cached is not None:
                result, snapshot = cached
                self._repo_settings_snapshot = snapshot
                return result
        result = self._load_repo_settings()
        if cache_key is not None:
            _shared_cache_put(_repo_settings_cache, cache_key,
                              (result, self._repo_settings_snapshot),
                              _REPO_FETCH_CACHE_TTL_SECONDS)
        return result

    def _load_repo_settings(self):
        settings_files = []
        global_settings = self._get_global_repo_settings()
        if global_settings:
            settings_files.append(("global", global_settings))

        config_branch = get_config_branch()
        config_snapshot = None
        default_snapshot = None
        if config_branch:
            # Only treat a missing branch/file (GithubException) as an expected
            # reason to fall back to the default branch. Unexpected errors are
            # left to propagate so they aren't masked by a silent fallback.
            try:
                config_snapshot = self._resolve_settings_snapshot(config_branch)
                contents = self.repo_obj.get_contents(".pr_agent.toml", ref=config_snapshot[0]).decoded_content
                self._repo_settings_snapshot = config_snapshot
                if settings_files:
                    settings_files.append(("local", contents))
                    return settings_files
                return contents
            except GithubException as e:
                # Only a missing branch/file (404) is an expected reason to fall back to the default
                # branch. Other errors (e.g. 403/5xx) are surfaced rather than silently masked by a
                # fallback that could apply unintended settings.
                if e.status != 404:
                    raise
                get_logger().debug(
                    f"No .pr_agent.toml on branch '{config_branch}', falling back to default branch")
        try:
            default_branch = self.repo_obj.default_branch
            if config_branch == default_branch:
                # The same root was already absent at this snapshot; do not resolve it again.
                self._repo_settings_snapshot = config_snapshot
                return settings_files or ""
            default_snapshot = self._resolve_settings_snapshot(default_branch)
            contents = self.repo_obj.get_contents(".pr_agent.toml", ref=default_snapshot[0]).decoded_content
            self._repo_settings_snapshot = default_snapshot
            if config_branch and not settings_files:
                return contents
            settings_files.append(("local", contents))
        except GithubException as e:
            # A missing local .pr_agent.toml (404) is expected for most repos; log it quietly to
            # avoid warning noise, and surface only unexpected errors as warnings.
            if e.status == 404:
                # Preserve configured nested-only preference when neither root exists.
                self._repo_settings_snapshot = config_snapshot or default_snapshot
                get_logger().debug("No local .pr_agent.toml found; using existing settings")
            else:
                get_logger().warning(f"Failed to load .pr_agent.toml file, error: {e}")
        except (RequestException, AttributeError, binascii.Error, AssertionError) as e:
            get_logger().warning(f"Failed to load .pr_agent.toml file, error: {e}")

        return settings_files or ""

    def get_repo_settings_tree(self, ref: str = "") -> tuple[list[str], str]:
        """List settings at the root acquisition's tree, returning its commit for content reads."""
        repo = getattr(self, "repo_obj", None)
        if repo is None:
            return [], ""
        if getattr(self, "_repo_settings_acquired", False):
            snapshot = self._repo_settings_snapshot
            if snapshot is None:
                # Root acquisition failed; a new branch lookup could mix settings.
                return [], ""
            commit_sha, tree_sha = snapshot
            try:
                return self._list_config_tree_paths(repo, tree_sha), commit_sha
            except GithubException as e:
                if e.status != 404:
                    raise
                get_logger().debug("Selected settings tree is unavailable; skipping per-directory settings")
                return [], commit_sha

        # Standalone tree callers have no root payload to preserve.
        selected_ref = ref or repo.default_branch
        try:
            commit_sha, tree_sha = self._resolve_settings_snapshot(selected_ref)
            return self._list_config_tree_paths(repo, tree_sha), commit_sha
        except GithubException as e:
            if e.status != 404 or selected_ref == repo.default_branch:
                raise
            commit_sha, tree_sha = self._resolve_settings_snapshot(repo.default_branch)
            return self._list_config_tree_paths(repo, tree_sha), commit_sha

    def _list_config_tree_paths(self, repo, ref: str) -> list[str]:
        """Reuse the latest immutable tree's `.pr_agent.toml` blob paths within this provider.

        A truncated tree (GitHub caps recursive trees at 100k entries / 7 MB and sets
        ``truncated``) cannot be trusted to name every config, so it degrades to no
        per-directory settings with a warning rather than applying an incomplete, silent
        subset. The root config is unaffected.
        """
        cached = getattr(self, "_repo_settings_tree_cache", None)
        if cached is not None and cached[0] is repo and cached[1] == ref:
            return list(cached[2])
        tree = repo.get_git_tree(ref, recursive=True)
        if getattr(tree, "truncated", False):
            get_logger().warning(
                f"Git tree '{ref}' is truncated by GitHub's recursive-tree "
                "limit; skipping per-directory settings for this repository"
            )
            return []
        paths = self._extract_config_tree_paths(tree)
        # Retain only filtered paths from one tree, not the full API response.
        self._repo_settings_tree_cache = (repo, ref, tuple(paths))
        return paths

    @staticmethod
    def _extract_config_tree_paths(tree) -> list[str]:
        """Return repository-relative paths of every `.pr_agent.toml` blob in a
        PyGithub GitTree object."""
        return [
            item.path
            for item in getattr(tree, "tree", [])
            if getattr(item, "type", None) == "blob"
            and getattr(item, "path", "").endswith(".pr_agent.toml")
        ]

    def get_repo_settings_contents(self, paths: list[str], ref: str) -> dict[str, bytes]:
        """Fetch raw content of per-directory settings files at *ref*."""
        repo = getattr(self, "repo_obj", None)
        if repo is None:
            return {}
        result: dict[str, bytes] = {}
        for path in paths:
            try:
                result[path] = repo.get_contents(path, ref=ref).decoded_content
            except GithubException as e:
                if e.status == 404:
                    get_logger().warning(
                        f"Per-directory settings file '{path}' not found at ref '{ref}'; skipping"
                    )
                else:
                    raise
        return result

    def _get_global_settings_cache_key(self, repo_owner: str) -> str:
        # Cache per org AND host: the same org name on two different hosts (github.com vs a
        # self-hosted GitHub Enterprise instance) must not share a settings entry.
        return f"github:{getattr(self, 'base_url', '')}:{repo_owner}"

    def _fetch_global_repo_settings(self, repo_owner, settings_repo):
        try:
            global_settings_repo = self.github_client.get_repo(f"{repo_owner}/{settings_repo}")
            return global_settings_repo.get_contents(".pr_agent.toml").decoded_content
        except GithubException as e:
            # A missing settings repo/file (404) or lack of access (403) is an expected,
            # stable fallback (skip global settings, continue with local) — return "" so it's cached.
            if e.status in (403, 404):
                get_logger().debug(
                    "No accessible organization global .pr_agent.toml; using local settings only",
                    artifact={"status": e.status})
                return ""
            # Transient/unexpected errors propagate so the caller does not cache the failure.
            raise

    def list_repo_directory(self, dir_path: str, from_default_branch: bool = False) -> list[str] | None:
        try:
            if from_default_branch:
                ref = None
            else:
                base = getattr(getattr(self, "pr", None), "base", None)
                ref = getattr(base, "sha", None) or getattr(base, "ref", None)
            if ref:
                entries = self.repo_obj.get_contents(dir_path, ref=ref)
            else:
                entries = self.repo_obj.get_contents(dir_path)
            if not isinstance(entries, list):
                return []
            return [entry.path for entry in entries if getattr(entry, "type", None) == "file"]
        except GithubException as e:
            if e.status == 404:
                return []
            raise

    def _repo_file_content_cache_key(self, file_path: str, from_default_branch: bool):
        """Process-cache key for a repo file read, or None to bypass.

        The key pins the same revision the fetch resolves: the PR base sha when
        available (content-addressed), else the base/default branch name — a
        moved branch is bounded by the 300s TTL.
        """
        repo = getattr(self, "repo", None)
        if not repo:
            return None
        if from_default_branch:
            ref_key = ""
        else:
            base = getattr(getattr(self, "pr", None), "base", None)
            ref_key = getattr(base, "sha", None) or getattr(base, "ref", None) or ""
        return (repo, getattr(self, "base_url", ""), file_path, ref_key,
                bool(from_default_branch))

    def get_repo_file_content(self, file_path: str, from_default_branch: bool = False):
        cache_key = self._repo_file_content_cache_key(file_path, from_default_branch)
        if cache_key is not None:
            cached = _shared_cache_get(_repo_file_content_cache, cache_key)
            if cached is not None:
                return cached
        try:
            # Prefer the PR target (base) ref so repo-context instruction files match the branch
            # the PR is merging into. Fall back to the repo default branch when no PR base is
            # available, or always when from_default_branch is requested.
            if from_default_branch:
                ref = None
            else:
                base = getattr(getattr(self, "pr", None), "base", None)
                ref = getattr(base, "sha", None) or getattr(base, "ref", None)
            if ref:
                contents = self.repo_obj.get_contents(file_path, ref=ref).decoded_content
            else:
                contents = self.repo_obj.get_contents(file_path).decoded_content
            if isinstance(contents, bytes):
                result = contents.decode("utf-8", errors="replace")
            else:
                result = contents
        except GithubException as e:
            # A missing file is an expected "no context" outcome. Let transient/unexpected
            # errors propagate so build_repo_context() treats them as a fetch error and does
            # not cache an empty result until the TTL expires.
            if e.status == 404:
                result = ""
            else:
                raise
        if cache_key is not None:
            _shared_cache_put(_repo_file_content_cache, cache_key, result,
                              _REPO_FETCH_CACHE_TTL_SECONDS)
        return result

    def get_issue_content(self, repo_obj, issue_number: int):
        """Fetch an authorized issue and reject transferred content before prompt use."""
        issue = repo_obj.get_issue(issue_number)
        # Reject transferred issues after PyGithub follows same-host redirects.
        if str(issue.repository_url).casefold() != str(repo_obj.url).casefold():
            raise ValueError("GitHub ticket response does not match the authorized repository")
        return issue

    def get_sibling_repo(self, repo_id: str):
        repo_id = (repo_id or "").strip().strip("/")
        if not repo_id or not self.is_sibling_repo_allowed(repo_id, case_sensitive=False):
            get_logger().warning(f"Ignoring sibling repo absent from the host allowlist: {repo_id}")
            return None
        sibling_repo = self.github_client.get_repo(repo_id)
        resolved_name = sibling_repo.full_name
        current_owner = self.get_owning_namespace(resolved=True)
        # Reject redirects/transfers unless the canonical same-owner repository was selected.
        if (not isinstance(resolved_name, str) or resolved_name.casefold() != repo_id.casefold()
                or not current_owner or resolved_name.split("/")[0].casefold() != current_owner.casefold()):
            get_logger().warning(f"Ignoring out-of-owner sibling repo in repo context: {repo_id}")
            return None
        if not self._requester_can_read_sibling_repo(sibling_repo):
            get_logger().warning(f"Ignoring sibling repository the review requester cannot read: {repo_id}")
            return None
        return sibling_repo

    def get_sibling_repo_file_content(self, repo_id: str, file_path: str, from_default_branch: bool = False):
        try:
            repo_id = (repo_id or "").strip().strip("/")
            file_path = (file_path or "").strip().lstrip("/")
            if not repo_id or not file_path:
                return ""
            sibling_repo = self.get_sibling_repo(repo_id)
            if sibling_repo is None:
                return ""
            # The sibling has no PR-target ref in this repo, so its default branch is the only
            # well-defined revision to read the file from.
            contents = sibling_repo.get_contents(file_path).decoded_content
            if isinstance(contents, bytes):
                return contents.decode("utf-8", errors="replace")
            return contents
        except GithubException as e:
            # A missing optional file is an expected "no context" outcome; transient errors
            # propagate so repo context treats them as a fetch error and does not cache empties.
            if e.status == 404:
                return ""
            raise

    def _requester_can_read_sibling_repo(self, sibling_repo) -> bool:
        # Only repositories any review requester can read are granted unconditionally: a repo
        # that reports no visibility and is not flagged private (i.e. public). Internal repos
        # (GitHub Enterprise) are not ``private`` but are restricted to org members (and the
        # outside collaborators they add), so they must be verified instead of treated as public.
        visibility = getattr(sibling_repo, "visibility", None)
        is_private = bool(getattr(sibling_repo, "private", False))
        if visibility == "internal":
            is_private = True
        if not is_private:
            return True
        # Private or internal: the requester must have read access. Prefer the authenticated
        # command actor when one is known; otherwise (CLI runs) fall back to the PR author as
        # the operator proxy, and fail closed when neither is available.
        requester_login = getattr(self, "_command_actor", None)
        if not requester_login:
            pr = getattr(self, "pr", None)
            user = getattr(pr, "user", None) if pr is not None else None
            requester_login = user.get("login") if isinstance(user, dict) else getattr(user, "login", None)
        if not requester_login:
            return False
        if getattr(getattr(sibling_repo, "owner", None), "login", None) == requester_login:
            return True
        if visibility == "internal":
            # Every member of the owning organization can read an internal repository without a
            # per-repo grant. A definitive "not a member" is *not* denial here: outside
            # collaborators can be granted access to internal repositories, so fall through to
            # the collaborator check on a False answer.
            organization = getattr(sibling_repo, "organization", None)
            if organization is not None:
                try:
                    if bool(organization.has_in_members(self.github_client.get_user(requester_login))):
                        return True
                except GithubException as e:
                    # A 404 means the organization itself cannot be resolved, so it is not a
                    # verdict about the requester; keep the fall-through. Auth/platform failures
                    # are not denials either and must surface as a fetch error, not a silent skip.
                    if e.status != 404:
                        raise
        # has_in_collaborators() answers False for a definitive non-collaborator and raises for
        # auth/platform failures; both are authoritative here, so transient errors propagate and
        # repo context records a fetch error instead of silently dropping the sibling file.
        return bool(sibling_repo.has_in_collaborators(requester_login))

    def get_repo_context_ref(self, from_default_branch: bool = False) -> str | None:
        # Match get_repo_file_content: the PR target (base) commit is the cached revision.
        # When the default branch is read (explicitly, or because no PR base exists) resolve
        # its head commit so a push to the default branch invalidates cached content within
        # the TTL instead of serving it from a moved commit.
        if not from_default_branch:
            base = getattr(getattr(self, "pr", None), "base", None)
            ref = getattr(base, "sha", None) or getattr(base, "ref", None)
            if ref:
                return ref
        repo_obj = getattr(self, "repo_obj", None)
        if repo_obj is None:
            return None
        try:
            return repo_obj.get_branch(repo_obj.default_branch).commit.sha
        except (GithubException, RequestException, AttributeError) as e:
            get_logger().debug(f"Could not resolve the default branch revision for repo context: {e}")
            return None
