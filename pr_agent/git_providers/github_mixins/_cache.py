import os
import re
import threading
import time

from github import GithubException, RateLimitExceededException

# Marketplace hardening (P0-5): when SHINO_REQUIRE_APP_DEPLOYMENT is truthy,
# only deployment_type='app' is allowed — a 'user' deployment would review
# every tenant's repos under one PAT. Default OFF so self-hosted user
# deployments keep working; github_app logs a startup warning when the env is
# set but the deployment is not 'app'.
REQUIRE_APP_DEPLOYMENT_ENV = "SHINO_REQUIRE_APP_DEPLOYMENT"
_ENV_TRUTHY_VALUES = {"1", "true", "yes", "on"}


def env_flag_enabled(name: str) -> bool:
    """Truthy check for boolean-style environment flags ("1"/"true"/"yes"/"on")."""
    return os.environ.get(name, "").strip().lower() in _ENV_TRUTHY_VALUES


def _next_page_url(headers: dict) -> str:
    link = next((value for key, value in headers.items() if key.lower() == "link"), "")
    if not link:
        return ""
    for part in link.split(","):
        match = re.search(r'<([^>]+)>\s*;\s*rel="next"', part.strip())
        if match:
            return match.group(1)
    return ""


def _is_github_rate_limit_error(error: GithubException) -> bool:
    """Recognize rate-limited 403 responses without retrying ordinary permission failures."""
    if isinstance(error, RateLimitExceededException) or error.status == 429:
        return True
    if error.status != 403:
        return False
    message = error.data.get("message", "") if isinstance(error.data, dict) else ""
    headers = error.headers or {}
    remaining = headers.get("X-RateLimit-Remaining", headers.get("x-ratelimit-remaining", ""))
    retry_after = headers.get("Retry-After", headers.get("retry-after"))
    return (
        "rate limit" in str(message).lower()
        or "abuse detection" in str(message).lower()
        or str(remaining) == "0"
        or retry_after not in (None, "")
    )


def _is_permanent_github_error(error: GithubException) -> bool:
    # Keep potentially transient client errors eligible for the existing retry policy.
    return error.status in (400, 401, 403, 404, 410, 422) and not _is_github_rate_limit_error(error)


# Process-wide TTL cache for repeated read-only GitHub fetches. Each review
# command builds its own provider instance, so per-instance caches
# (self.git_files, self._revision_file_contents, self._languages, ...) cannot
# dedup the same API call across reviews on the same PR/repo. Only GET/list
# paths read through these stores; every publish/edit/delete path invalidates
# the affected key so mutation-adjacent reads never serve pre-mutation data.
# Entries expire by TTL (no explicit invalidation needed for remote changes),
# each store is capped, and every helper fails open so a cache error can never
# break a review. A single lock guards the dicts — contention is negligible
# next to the network calls they replace.
_SHARED_API_CACHE_MAX_ENTRIES = 256
_PR_COMMENTS_CACHE_TTL_SECONDS = 60.0
_REPO_FETCH_CACHE_TTL_SECONDS = 300.0
_shared_api_cache_lock = threading.Lock()
_issue_comments_cache: dict = {}
_pr_review_comments_cache: dict = {}
_repo_file_content_cache: dict = {}
_repo_settings_cache: dict = {}
_repo_languages_cache: dict = {}


def _reset_shared_api_caches() -> None:
    """Drop all process-wide provider caches (tests and explicit invalidation)."""
    with _shared_api_cache_lock:
        for store in (_issue_comments_cache, _pr_review_comments_cache,
                      _repo_file_content_cache, _repo_settings_cache,
                      _repo_languages_cache):
            store.clear()


def _shared_cache_get(store: dict, key):
    try:
        with _shared_api_cache_lock:
            entry = store.get(key)
            if entry is None:
                return None
            if entry[0] <= time.monotonic():
                store.pop(key, None)
                return None
            return entry[1]
    except Exception:
        return None


def _shared_cache_put(store: dict, key, value, ttl_seconds: float) -> None:
    try:
        with _shared_api_cache_lock:
            store[key] = (time.monotonic() + ttl_seconds, value)
            if len(store) > _SHARED_API_CACHE_MAX_ENTRIES:
                now = time.monotonic()
                for stale_key in [k for k, e in store.items() if e[0] <= now]:
                    store.pop(stale_key, None)
                while len(store) > _SHARED_API_CACHE_MAX_ENTRIES:
                    oldest_key = min(store, key=lambda k: store[k][0])
                    store.pop(oldest_key, None)
    except Exception:
        pass


def _shared_cache_invalidate(store: dict, key) -> None:
    try:
        with _shared_api_cache_lock:
            store.pop(key, None)
    except Exception:
        pass


class CacheMixin:
    pass
