"""Tests for the process-wide TTL caches in GithubProvider (P1.2 dedup).

Each review command builds a fresh provider instance, so per-instance caches
cannot dedup repeated GitHub API fetches across reviews. These tests prove the
shared caches dedup GET/list paths per (repo, pr) / (repo, path, ref), expire
by TTL, separate entries by repo/PR, bypass when unkeyed, and are invalidated
by comment mutations.
"""

import pytest

import pr_agent.git_providers.github_provider as gp
from pr_agent.git_providers.github_provider import GithubProvider


@pytest.fixture(autouse=True)
def _clean_shared_caches():
    gp._reset_shared_api_caches()
    yield
    gp._reset_shared_api_caches()


class _FakeComment:
    def __init__(self, body="c"):
        self.body = body
        self.edited = []

    def edit(self, body):
        self.edited.append(body)
        self.body = body


class _FakePR:
    """Minimal PyGithub PullRequest stand-in with call counters."""

    def __init__(self, repo="owner/repo", pr_num=7, base_sha="basesha"):
        self.repo = repo
        self.pr_num = pr_num
        self.issue_comment_calls = 0
        self.review_comment_calls = 0
        self.base = type("Base", (), {"sha": base_sha, "ref": "main"})()
        self.comments_list = []

    def get_issue_comments(self):
        self.issue_comment_calls += 1
        return iter([_FakeComment(f"issue-{self.issue_comment_calls}")])

    def get_comments(self):
        self.review_comment_calls += 1
        return iter([_FakeComment(f"review-{self.review_comment_calls}")])


def _provider(repo="owner/repo", pr_num=7, pr=None, base_url="https://api.github.com"):
    provider = object.__new__(GithubProvider)
    provider.repo = repo
    provider.pr_num = pr_num
    provider.base_url = base_url
    provider.pr = pr if pr is not None else _FakePR(repo, pr_num)
    provider.repo_obj = None
    provider.max_comment_chars = 65000
    return provider


def _expire(store, key):
    "Forcetably expire one cache entry so the next read refetches."
    with gp._shared_api_cache_lock:
        store[key] = (0.0, store[key][1])


# --- issue comments ---


def test_issue_comments_deduped_across_provider_instances():
    pr = _FakePR()
    pr2 = _FakePR()  # different PR object, same repo/pr cache key
    first = _provider(pr=pr)
    second = _provider(pr=pr2)

    assert [c.body for c in first.get_issue_comments()] == ["issue-1"]
    assert [c.body for c in second.get_issue_comments()] == ["issue-1"]
    assert pr.issue_comment_calls == 1
    assert pr2.issue_comment_calls == 0  # served from the shared cache


def test_issue_comments_ttl_expiry_refetches():
    pr = _FakePR()
    provider = _provider(pr=pr)
    provider.get_issue_comments()
    _expire(gp._issue_comments_cache, provider._pr_comment_cache_key())
    provider.get_issue_comments()
    assert pr.issue_comment_calls == 2


def test_issue_comments_separate_per_repo_and_pr():
    pr_a = _FakePR(repo="owner/a", pr_num=1)
    pr_b = _FakePR(repo="owner/b", pr_num=1)
    pr_c = _FakePR(repo="owner/a", pr_num=2)
    _provider(repo="owner/a", pr_num=1, pr=pr_a).get_issue_comments()
    _provider(repo="owner/b", pr_num=1, pr=pr_b).get_issue_comments()
    _provider(repo="owner/a", pr_num=2, pr=pr_c).get_issue_comments()
    assert pr_a.issue_comment_calls == pr_b.issue_comment_calls == pr_c.issue_comment_calls == 1


def test_issue_comments_bypass_without_repo_key():
    provider = _provider()
    provider.repo = None
    provider.pr = _FakePR()
    provider.get_issue_comments()
    provider.get_issue_comments()
    assert provider.pr.issue_comment_calls == 2


def test_comment_mutation_invalidates_shared_cache():
    pr = _FakePR()
    provider = _provider(pr=pr)
    provider.get_issue_comments()
    provider.get_issue_comments()
    assert pr.issue_comment_calls == 1

    provider.edit_comment(_FakeComment(), "updated")
    provider.get_issue_comments()
    assert pr.issue_comment_calls == 2


# --- review (inline) comments ---


def test_review_comments_deduped_across_provider_instances():
    pr = _FakePR()
    pr2 = _FakePR()
    first = _provider(pr=pr)
    second = _provider(pr=pr2)

    assert [c.body for c in first._get_pr_review_comments()] == ["review-1"]
    assert [c.body for c in second._get_pr_review_comments()] == ["review-1"]
    assert pr.review_comment_calls == 1
    assert pr2.review_comment_calls == 0


def test_review_comments_ttl_expiry_refetches():
    pr = _FakePR()
    provider = _provider(pr=pr)
    provider._get_pr_review_comments()
    _expire(gp._pr_review_comments_cache, provider._pr_comment_cache_key())
    provider._get_pr_review_comments()
    assert pr.review_comment_calls == 2


# --- repo file contents ---


class _FakeContent:
    def __init__(self, text):
        self.decoded_content = text.encode()


class _FakeRepoObj:
    def __init__(self):
        self.calls = []

    def get_contents(self, path, ref=None):
        self.calls.append((path, ref))
        return _FakeContent(f"content-of-{path}@{ref}")


def _provider_with_repo(repo="owner/repo", pr_num=7, base_sha="basesha"):
    provider = _provider(repo=repo, pr_num=pr_num)
    provider.repo_obj = _FakeRepoObj()
    provider.pr.base.sha = base_sha
    return provider


def test_repo_file_content_deduped_across_provider_instances():
    first = _provider_with_repo()
    second = _provider_with_repo()
    assert first.get_repo_file_content("AGENTS.md") == "content-of-AGENTS.md@basesha"
    assert second.get_repo_file_content("AGENTS.md") == "content-of-AGENTS.md@basesha"
    total_calls = len(first.repo_obj.calls) + len(second.repo_obj.calls)
    assert total_calls == 1
    assert (first.repo_obj.calls or second.repo_obj.calls)[0] == ("AGENTS.md", "basesha")


def test_repo_file_content_keyed_by_path_and_ref():
    provider = _provider_with_repo()
    provider.get_repo_file_content("a.md")
    provider.get_repo_file_content("b.md")
    provider.get_repo_file_content("a.md", from_default_branch=True)
    assert len(provider.repo_obj.calls) == 3


def test_repo_file_content_different_base_sha_separate_entries():
    first = _provider_with_repo(base_sha="sha1")
    second = _provider_with_repo(base_sha="sha2")
    first.get_repo_file_content("a.md")
    second.get_repo_file_content("a.md")
    assert len(first.repo_obj.calls) + len(second.repo_obj.calls) == 2


def test_repo_file_content_ttl_expiry_refetches():
    provider = _provider_with_repo()
    provider.get_repo_file_content("a.md")
    key = provider._repo_file_content_cache_key("a.md", False)
    _expire(gp._repo_file_content_cache, key)
    provider.get_repo_file_content("a.md")
    assert len(provider.repo_obj.calls) == 2


def test_repo_file_content_404_cached_as_empty():
    from github import GithubException

    class _MissingRepo(_FakeRepoObj):
        def get_contents(self, path, ref=None):
            self.calls.append((path, ref))
            raise GithubException(404, {"message": "Not Found"}, {})

    provider = _provider_with_repo()
    provider.repo_obj = _MissingRepo()
    assert provider.get_repo_file_content("missing.md") == ""
    assert provider.get_repo_file_content("missing.md") == ""
    # Negative results are cached too (missing config files are the common case).
    assert len(provider.repo_obj.calls) == 1


# --- repo settings ---


def test_repo_settings_deduped_and_snapshot_restored():
    loads = []

    def make_provider():
        provider = _provider()
        provider._repo_settings_snapshot = None

        def fake_load(self=provider):
            loads.append(1)
            self._repo_settings_snapshot = ("commitsha", "treesha")
            return [("local", "toml-content")]

        provider._load_repo_settings = fake_load
        return provider

    first, second = make_provider(), make_provider()
    assert first.get_repo_settings() == [("local", "toml-content")]
    assert second.get_repo_settings() == [("local", "toml-content")]
    assert len(loads) == 1
    # The cached acquisition restores the tree snapshot for per-directory settings.
    assert second._repo_settings_snapshot == ("commitsha", "treesha")
    assert second._repo_settings_acquired is True


def test_repo_settings_ttl_expiry_refetches():
    provider = _provider()
    provider._repo_settings_snapshot = None
    calls = []

    def fake_load():
        calls.append(1)
        return ""

    provider._load_repo_settings = fake_load
    provider.get_repo_settings()
    key = provider._repo_settings_cache_key()
    _expire(gp._repo_settings_cache, key)
    provider.get_repo_settings()
    assert len(calls) == 2


# --- languages ---


def test_languages_deduped_across_provider_instances():
    class _FakeLangRepo:
        def __init__(self):
            self.calls = 0

        def get_languages(self):
            self.calls += 1
            return {"Python": 100}

    repo_obj = _FakeLangRepo()

    def make_provider():
        provider = _provider()
        provider._get_repo = lambda: repo_obj
        provider._languages = None
        return provider

    assert make_provider().get_languages() == {"Python": 100}
    assert make_provider().get_languages() == {"Python": 100}
    assert repo_obj.calls == 1
