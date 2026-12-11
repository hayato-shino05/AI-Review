import posixpath
import re
import urllib.parse

from gitlab import GitlabError
from requests.exceptions import RequestException

from pr_agent.algo.setting_utils import _as_bool_setting
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger


class SubmodulesMixin:
    # --- submodule expansion helpers (opt-in) ---
    def _get_gitmodules_map(self, diff_refs: dict | None = None) -> dict[str, str]:
        """
        Return {submodule_path -> repo_url} from '.gitmodules' (best effort).
        Reads the MR head commit first (it carries the submodule URLs the MR introduces, e.g. after a
        submodule was moved), then falls back to the source branch, the MR base commit and the target
        branch. Always returns text.
        """
        try:
            proj = self.gl.projects.get(self.id_project)
        except (GitlabError, RequestException):
            return {}

        if diff_refs is None:
            diff_refs = getattr(self.mr, "diff_refs", None)
        diff_refs = diff_refs if isinstance(diff_refs, dict) else {}

        def _source_project():
            # For fork MRs the source branch lives in the source project, not the target project. If that
            # project cannot be fetched, skip the source read rather than looking the fork's branch name up
            # in the target project, where a same-named branch would yield unrelated '.gitmodules' content.
            source_project_id = getattr(self.mr, "source_project_id", None)
            if not source_project_id or str(source_project_id) == str(getattr(proj, "id", None)):
                return proj
            try:
                return self.gl.projects.get(source_project_id)
            except (GitlabError, RequestException) as e:
                get_logger().warning(f"[submodule] cannot fetch source project '{source_project_id}': {e}")
                return None

        import base64

        def _read_text(project, ref: str | None) -> str | None:
            if project is None or not ref:
                return None
            try:
                f = project.files.get(file_path=".gitmodules", ref=ref)
            except (GitlabError, RequestException):
                return None

            # 1) python-gitlab File.decode() – usually returns BYTES
            try:
                raw = f.decode()
                if isinstance(raw, (bytes, bytearray)):
                    return raw.decode("utf-8", "ignore")
                if isinstance(raw, str):
                    return raw
            except (AttributeError, TypeError, ValueError):
                # Fall through to the base64 route below; this object simply does not decode that way.
                pass

            # 2) fallback: base64 decode f.content
            try:
                c = getattr(f, "content", None)
                if c:
                    return base64.b64decode(c).decode("utf-8", "ignore")
            except (AttributeError, TypeError, ValueError):
                # Both decode routes failed, so report no .gitmodules content and let the caller skip it.
                pass

            return None

        # The MR head SHA is immutable (unlike the branch, which may be force-pushed meanwhile) and is
        # reachable in the target project also for fork MRs (refs/merge-requests/<iid>/head).
        content = (
            _read_text(proj, diff_refs.get("head_sha"))
            or _read_text(_source_project(), getattr(self.mr, "source_branch", None))
            or _read_text(proj, diff_refs.get("base_sha"))
            or _read_text(proj, getattr(self.mr, "target_branch", None))
        )
        if not content:
            return {}

        import configparser

        parser = configparser.ConfigParser(
            delimiters=("=",),
            interpolation=None,
            inline_comment_prefixes=("#", ";"),
            strict=False,
        )
        try:
            parser.read_string(content)
        except configparser.Error:
            return {}

        out: dict[str, str] = {}
        for section in parser.sections():
            if not section.lower().startswith("submodule"):
                continue
            path = parser.get(section, "path", fallback=None)
            url = parser.get(section, "url", fallback=None)
            if path and url:
                path = path.strip().strip('"').strip("'")
                url = url.strip().strip('"').strip("'")
                out[path] = url
        return out

    def _superproject_path(self) -> str | None:
        """
        Return the MR project's 'group/subgroup/.../repo' path, used as the base for relative submodule URLs.
        """
        id_project = str(self.id_project or "")
        if "/" in id_project:
            return id_project
        try:
            return getattr(self.gl.projects.get(self.id_project), "path_with_namespace", None) or None
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"[submodule] cannot look up project path for project '{id_project}': {e}")
            return None

    def _url_to_project_path(self, url: str, base_project_path: str | None = None) -> str | None:
        """
        Convert ssh/https GitLab URL to a 'group/subgroup/.../repo' project path (any nesting depth).

        Relative URLs ('../group/repo.git', './repo.git') are resolved the way git does: against the
        superproject's own URL, so '../' first steps out of the superproject repository itself.
        """
        try:
            if url.startswith(("./", "../")):
                if not base_project_path:
                    return None
                rel_path = urllib.parse.urlparse(url).path
                path = posixpath.normpath(posixpath.join(base_project_path.strip("/"), rel_path))
                if path in (".", "..") or path.startswith("../"):
                    return None
            elif url.startswith("git@") and ":" in url:
                path = url.split(":", 1)[1]
            else:
                path = urllib.parse.urlparse(url).path.lstrip("/")
            path = path.removesuffix(".git")
            return path or None
        except (AttributeError, ValueError, IndexError):
            return None

    def _project_by_path(self, proj_path: str, *, context: str = "submodule"):
        """
        Resolve a project by path, with an exact-path search fallback.
        Let python-gitlab encode path_with_namespace for the request.
        Returns a project object or None.
        """
        if not proj_path:
            return None

        # Each attempt may legitimately fail, so they are collected and reported together:
        # on the way out the caller needs to know why both routes came up empty.
        failures = []

        # 1) Raw: python-gitlab handles URL encoding.
        try:
            return self.gl.projects.get(proj_path)
        except (GitlabError, RequestException) as e:
            failures.append(f"raw path: {e}")

        # 2) Search fallback
        try:
            name = proj_path.split("/")[-1]
            # membership=True so we don't leak other people's repos
            matches = self.gl.projects.list(search=name, simple=True, membership=True, per_page=100)
            # prefer exact path_with_namespace match (case-insensitive)
            for p in matches:
                pwn = getattr(p, "path_with_namespace", "")
                if pwn.lower() == proj_path.lower():
                    return self.gl.projects.get(p.id)
            if matches:
                failures.append(f"search matched {len(matches)} project(s), none with this exact path")
            else:
                failures.append("search returned no projects")
        except (GitlabError, RequestException) as e:
            failures.append(f"search: {e}")

        get_logger().warning(f"[{context}] could not resolve project '{proj_path}': " + "; ".join(failures))
        return None

    def _submodule_target_allowed(self, project) -> bool:
        """Apply the sibling-repository checks to a resolved cross-project target."""
        path = getattr(project, "path_with_namespace", None) or ""
        return (self.is_sibling_repo_allowed(path) and path.split("/")[0] == self.get_owning_namespace(resolved=True)
                and self._requester_can_read_sibling_project(project))

    def get_sibling_repo(self, repo_id: str):
        """Resolve a host-approved same-namespace sibling project the requester can read."""
        repo_id = (repo_id or "").strip().strip("/")
        if not repo_id:
            return None
        if not self.is_sibling_repo_allowed(repo_id, case_sensitive=False):
            get_logger().warning(f"Ignoring sibling repo absent from the host allowlist: {repo_id}")
            return None
        project = self._project_by_path(repo_id, context="sibling")
        if project is None:
            return None
        if not self._submodule_target_allowed(project):
            get_logger().warning(f"Ignoring referenced project that is not an authorized sibling: {repo_id}")
            return None
        return project

    def _compare_submodule(self, proj_path: str, old_sha: str, new_sha: str) -> list[dict]:
        """
        Call repository_compare on submodule project; return list of diffs.
        """
        key = (proj_path, old_sha, new_sha)
        if key in self._submodule_cache:
            return self._submodule_cache[key]
        try:
            proj = self._project_by_path(proj_path)
            if proj is None:
                get_logger().warning(f"[submodule] resolve failed for {proj_path}")
                self._submodule_cache[key] = []
                return []
            if not self._submodule_target_allowed(proj):
                get_logger().warning(f"[submodule] skipping {proj_path}: not an authorized sibling repository")
                self._submodule_cache[key] = []
                return []
            cmp = proj.repository_compare(old_sha, new_sha)
            if isinstance(cmp, dict):
                diffs = cmp.get("diffs", []) or []
                incomplete_reason = None
                if cmp.get("compare_timeout") is True:
                    incomplete_reason = "compare timed out"
                elif any(isinstance(diff, dict) and diff.get("collapsed") is True for diff in diffs):
                    incomplete_reason = "a child diff is collapsed"
                elif any(isinstance(diff, dict) and diff.get("too_large") is True for diff in diffs):
                    incomplete_reason = "a child diff is too large"
                if incomplete_reason:
                    get_logger().warning(
                        f"[submodule] compare incomplete for {proj_path} {old_sha}..{new_sha}: "
                        f"{incomplete_reason}; child expansion skipped and parent submodule change remains"
                    )
                    self._submodule_cache[key] = []
                    return []
            else:
                diffs = []
            self._submodule_cache[key] = diffs
            return diffs
        except (GitlabError, RequestException, AttributeError, KeyError, TypeError) as e:
            get_logger().warning(f"[submodule] compare failed for {proj_path} {old_sha}..{new_sha}: {e}")
            self._submodule_cache[key] = []
            return []

    def _expand_submodule_changes(self, changes: list[dict], diff_refs: dict | None = None) -> list[dict]:
        """
        If enabled, expand 'Subproject commit' bumps into real file diffs from the submodule.
        Soft-fail on any issue.
        """
        try:
            if not _as_bool_setting(get_settings().get("GITLAB.EXPAND_SUBMODULE_DIFFS", False)):
                return changes
        except (AttributeError, KeyError, TypeError):
            return changes

        gitmodules = None

        out = list(changes)
        base_project_path = None
        for ch in changes:
            patch = ch.get("diff") or ""
            if "Subproject commit" not in patch:
                continue

            # Extract old/new SHAs from the hunk
            old_m = re.search(r"^-Subproject commit ([0-9a-f]{7,40})", patch, re.MULTILINE)
            new_m = re.search(r"^\+Subproject commit ([0-9a-f]{7,40})", patch, re.MULTILINE)
            if not (old_m and new_m):
                continue
            old_sha, new_sha = old_m.group(1), new_m.group(1)

            if gitmodules is None:
                gitmodules = self._get_gitmodules_map(diff_refs)
                if not gitmodules:
                    return changes

            sub_path = ch.get("new_path") or ch.get("old_path") or ""
            repo_url = gitmodules.get(sub_path)
            if not repo_url:
                get_logger().warning(f"[submodule] no url for '{sub_path}' in .gitmodules (skip)")
                continue

            if repo_url.startswith(("./", "../")) and base_project_path is None:
                base_project_path = self._superproject_path() or ""
                if not base_project_path:
                    get_logger().warning("[submodule] superproject path unknown; relative submodule urls are skipped")
            proj_path = self._url_to_project_path(repo_url, base_project_path)
            if not proj_path:
                get_logger().warning(f"[submodule] cannot parse project path from url '{repo_url}' (skip)")
                continue

            get_logger().info(f"[submodule] {sub_path} url={repo_url} -> proj_path={proj_path}")
            sub_diffs = self._compare_submodule(proj_path, old_sha, new_sha)
            for sd in sub_diffs:
                sd_diff = sd.get("diff") or ""
                sd_old = sd.get("old_path") or sd.get("a_path") or ""
                sd_new = sd.get("new_path") or sd.get("b_path") or sd_old
                out.append({
                    "old_path": f"{sub_path}/{sd_old}" if sd_old else sub_path,
                    "new_path": f"{sub_path}/{sd_new}" if sd_new else sub_path,
                    "diff": sd_diff,
                    "new_file": sd.get("new_file", False),
                    "deleted_file": sd.get("deleted_file", False),
                    "renamed_file": sd.get("renamed_file", False),
                })
        return out
