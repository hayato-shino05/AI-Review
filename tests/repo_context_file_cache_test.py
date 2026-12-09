"""Unit tests for the per-file repo-context content cache in repo_context.py.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/repo_context_file_cache_test.py -v

No network, no LLM — the provider is a stub.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import repo_context as rc  # noqa: E402


class _FakeProvider:
    """Minimal provider: file contents + a fixed context ref, call-counted."""

    def __init__(self, files=None, ref="main", pr_url="https://example.test/o/r/pull/1"):
        self.files = files or {}
        self.ref = ref
        self.pr_url = pr_url
        self.fetch_calls = []
        self.sibling_calls = []
        self.ref_calls = 0

    def get_pr_url(self):
        return self.pr_url

    def get_repo_file_content(self, path, from_default_branch=False):
        self.fetch_calls.append((path, from_default_branch))
        return self.files.get(path, "")

    def get_repo_context_ref(self, from_default_branch=False):
        self.ref_calls += 1
        return self.ref

    def get_sibling_repo_file_content(self, repo_id, file_path):
        self.sibling_calls.append((repo_id, file_path))
        return "sibling content"

    def list_repo_directory(self, dir_path, from_default_branch=False):
        return None


def _settings(files):
    return SimpleNamespace(
        config={
            "repo_context_files": files,
            "repo_context_max_lines": 500,
            "repo_context_from_default_branch": True,
            "repo_context_max_sibling_files": 5,
        },
        pr_reviewer={},
    )


@pytest.fixture(autouse=True)
def _clean_caches(monkeypatch):
    rc._repo_context_process_cache._entries.clear()
    rc._repo_file_content_process_cache._entries.clear()
    yield
    rc._repo_context_process_cache._entries.clear()
    rc._repo_file_content_process_cache._entries.clear()


def _build(monkeypatch, provider, files):
    monkeypatch.setattr(rc, "get_settings", lambda: _settings(files))
    return rc.build_repo_context(provider)


SIBLING_FILES = ["AGENTS.md", {"repo_id": "o/sib", "file_path": "notes.md"}]


def test_file_cache_hit_across_provider_instances(monkeypatch):
    # Sibling entries bypass the rendered-output cache on every build, so without
    # the per-file cache each build re-fetches the local file.
    p1 = _FakeProvider({"AGENTS.md": "rules v1"})
    out1 = _build(monkeypatch, p1, SIBLING_FILES)
    assert "rules v1" in out1 and "sibling content" in out1
    assert p1.fetch_calls == [("AGENTS.md", True)]

    p2 = _FakeProvider({"AGENTS.md": "rules v1"})
    out2 = _build(monkeypatch, p2, SIBLING_FILES)
    assert out2 == out1
    # Local file served from the per-file cache; the sibling fetch is never cached
    # (per-requester authorization).
    assert p2.fetch_calls == []
    assert p2.sibling_calls == [("o/sib", "notes.md")]


def test_file_cache_miss_on_ref_change(monkeypatch):
    p1 = _FakeProvider({"AGENTS.md": "rules"}, ref="main")
    _build(monkeypatch, p1, SIBLING_FILES)
    p2 = _FakeProvider({"AGENTS.md": "rules"}, ref="other-branch")
    _build(monkeypatch, p2, SIBLING_FILES)
    assert p2.fetch_calls == [("AGENTS.md", True)]


def test_file_cache_miss_on_repo_change(monkeypatch):
    p1 = _FakeProvider({"AGENTS.md": "rules"}, pr_url="https://example.test/o/r/pull/1")
    _build(monkeypatch, p1, SIBLING_FILES)
    p2 = _FakeProvider({"AGENTS.md": "rules"}, pr_url="https://example.test/o/other/pull/2")
    _build(monkeypatch, p2, SIBLING_FILES)
    assert p2.fetch_calls == [("AGENTS.md", True)]


def test_file_cache_ttl_expiry_refetches(monkeypatch):
    p1 = _FakeProvider({"AGENTS.md": "rules"})
    _build(monkeypatch, p1, SIBLING_FILES)
    monkeypatch.setattr(
        rc, "_repo_file_content_process_cache",
        rc._RepoContextCache(ttl_seconds=0))
    p2 = _FakeProvider({"AGENTS.md": "rules"})
    _build(monkeypatch, p2, SIBLING_FILES)
    assert p2.fetch_calls == [("AGENTS.md", True)]


def test_rendered_cache_still_short_circuits_local_only_build(monkeypatch):
    files = ["AGENTS.md"]
    p1 = _FakeProvider({"AGENTS.md": "rules"})
    out1 = _build(monkeypatch, p1, files)
    assert "rules" in out1
    # Same provider instance, same ref: the rendered cache answers; no fetches.
    out2 = _build(monkeypatch, p1, files)
    assert out2 == out1
    assert p1.fetch_calls == [("AGENTS.md", True)]
    # A fresh provider instance with a branch-name ref misses the process cache
    # (SHA-only) but still hits the provider-instance cache path only when it is
    # the same instance — a new instance re-renders, yet the file cache keeps the
    # fetch count at one across instances within the TTL.
    p2 = _FakeProvider({"AGENTS.md": "rules"})
    out3 = _build(monkeypatch, p2, files)
    assert out3 == out1
    assert p2.fetch_calls == []


def test_fetch_error_is_not_cached(monkeypatch):
    class _FlakyProvider(_FakeProvider):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.fail = True

        def get_repo_file_content(self, path, from_default_branch=False):
            self.fetch_calls.append((path, from_default_branch))
            if self.fail:
                raise RuntimeError("api down")
            return self.files.get(path, "")

    p = _FlakyProvider({"AGENTS.md": "rules"})
    out = _build(monkeypatch, p, SIBLING_FILES)
    # Fetch error → no rendered cache, but the sibling file still rendered.
    assert "sibling content" in out
    assert "rules" not in out
    p.fail = False
    out2 = _build(monkeypatch, p, SIBLING_FILES)
    assert "rules" in out2
    # The failed local fetch was not cached; the retry really fetched.
    assert p.fetch_calls.count(("AGENTS.md", True)) == 2
