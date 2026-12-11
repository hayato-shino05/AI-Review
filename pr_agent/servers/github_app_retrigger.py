import json
import os
import re
from pathlib import Path

from pr_agent.algo.repo_memory import repo_memory_root

_INSTALLATIONS_FILENAME = "installations.json"
_REPO_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _installations_path() -> Path:
    return repo_memory_root() / _INSTALLATIONS_FILENAME


def _load_installations() -> dict:
    """repo -> installation_id map learned from webhook payloads (cached)."""
    import pr_agent.servers.github_app as _ga
    if _ga._installations_cache is not None:
        return _ga._installations_cache
    data: dict = {}
    try:
        raw = json.loads(_installations_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data = {str(k): int(v) for k, v in raw.items()
                    if isinstance(v, int) or str(v).isdigit()}
    except Exception:
        data = {}
    _ga._installations_cache = data
    return data


def _record_installation(repo: str, installation_id) -> None:
    """Persist the repo -> installation_id pair carried by each webhook."""
    import pr_agent.servers.github_app as _ga
    try:
        iid = int(installation_id)
    except (TypeError, ValueError):
        return
    if not repo or "/" not in repo or iid <= 0:
        return
    data = _load_installations()
    if data.get(repo) == iid:
        return
    data[repo] = iid
    _ga._installations_cache = data
    try:
        path = _installations_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        _ga.get_logger().warning(f"Could not persist installation map: {e}")


def _resolve_retrigger_installation_id(repo: str) -> int | None:
    """Repo -> GitHub App installation id for /retrigger.

    Order: webhook-learned map, then a GitHub API lookup, then None — fail
    closed rather than retrigger under a guessed installation (confused-
    deputy risk under multi-install deployments).
    """
    import pr_agent.servers.github_app as _ga
    known = _load_installations().get(repo)
    if known:
        return known
    owner, _, name = repo.partition("/")
    if not owner or not name:
        return None
    try:
        from github import Auth, GithubIntegration
        integration = GithubIntegration(auth=Auth.AppAuth(
            app_id=str(_ga.get_settings().github.app_id),
            private_key=_ga.get_settings().github.private_key))
        iid = int(getattr(integration.get_repo_installation(owner, name), "id", 0) or 0)
    except Exception as e:
        _ga.get_logger().warning(f"Installation lookup failed for {repo}: {e}")
        return None
    if iid > 0:
        _record_installation(repo, iid)
        return iid
    return None


def _retrigger_token() -> str | None:
    """Token required on /retrigger, only when RETRIGGER_TOKEN is set explicitly.

    The webhook secret is deliberately NOT a fallback: published review links
    cannot carry a secret, so falling back to it made every retrigger link
    return 403. Operators who want the endpoint locked down set RETRIGGER_TOKEN
    and append ``&token=`` to links themselves.
    """
    token = os.environ.get("RETRIGGER_TOKEN", "").strip()
    return token or None


def _retrigger_repo_allowed(repo: str) -> bool:
    if not _REPO_SLUG_RE.match(repo):
        return False
    allowed = [s.strip() for s in os.environ.get("AI_REVIEW_ALLOWED_REPOS", "").split(",") if s.strip()]
    return not allowed or repo in allowed
