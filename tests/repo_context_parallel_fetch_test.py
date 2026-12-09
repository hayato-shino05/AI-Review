"""Unit tests for bounded parallel repo-context file fetches (A5).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/repo_context_parallel_fetch_test.py -v

No network, no LLM — the provider is a stub whose fetches coordinate through
threading primitives to prove overlap, ordering, and error isolation.
"""
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import repo_context as rc  # noqa: E402


class _ParallelProvider:
    """Provider stub with instrumented local + sibling fetches."""

    def __init__(self, files=None, fail_paths=(), barrier=None, stagger=0.0):
        self.files = files or {}
        self.fail_paths = set(fail_paths)
        self.barrier = barrier
        self.stagger = stagger
        self.fetch_calls = []
        self.sibling_calls = []
        self._lock = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0
        self.pr_url = "https://example.test/o/r/pull/1"

    def get_pr_url(self):
        return self.pr_url

    def get_repo_file_content(self, path, from_default_branch=False):
        with self._lock:
            self.fetch_calls.append(path)
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.barrier is not None:
                # Releases only when every expected fetch is concurrently in
                # flight; a sequential loader would hit the timeout instead.
                self.barrier.wait(timeout=10)
            if self.stagger:
                # Later-listed files finish first, so completion order differs
                # from submission order.
                time.sleep(self.stagger * (len(self.files) - self.fetch_calls.index(path)))
            if path in self.fail_paths:
                raise RuntimeError(f"boom:{path}")
            return self.files.get(path, "")
        finally:
            with self._lock:
                self.in_flight -= 1

    def get_repo_context_ref(self, from_default_branch=False):
        return "main"

    def get_sibling_repo_file_content(self, repo_id, file_path):
        with self._lock:
            self.sibling_calls.append((repo_id, file_path))
        if self.barrier is not None:
            # Sibling fetches share the same worker window, so they must be
            # able to satisfy the barrier alongside local fetches.
            self.barrier.wait(timeout=10)
        return f"sibling:{repo_id}:{file_path}"

    def list_repo_directory(self, dir_path, from_default_branch=False):
        return None


@pytest.fixture(autouse=True)
def _clean_caches():
    rc._repo_context_process_cache._entries.clear()
    rc._repo_file_content_process_cache._entries.clear()
    yield
    rc._repo_context_process_cache._entries.clear()
    rc._repo_file_content_process_cache._entries.clear()


def _settings():
    return SimpleNamespace(
        config={
            "repo_context_files": [],
            "repo_context_max_lines": 500,
            "repo_context_from_default_branch": True,
            "repo_context_max_sibling_files": 5,
        },
        pr_reviewer={},
    )


@pytest.fixture(autouse=True)
def _settings_stub(monkeypatch):
    monkeypatch.setattr(rc, "get_settings", lambda: _settings())


def test_parallel_fetch_preserves_order_and_overlaps(monkeypatch):
    files = {f"docs/f{i}.md": f"content-{i}" for i in range(1, 5)}
    barrier = threading.Barrier(len(files))
    provider = _ParallelProvider(files=files, barrier=barrier, stagger=0.01)
    entries = [f"docs/f{i}.md" for i in range(1, 5)]

    loaded, had_error = rc._load_repo_context_files(
        provider, entries, from_default_branch=True)

    assert had_error is False
    # Submission order is preserved even though staggered sleeps make later
    # files finish first; the barrier proves the fetches actually overlap
    # (a sequential loader would time out inside the barrier).
    assert loaded == [(path, files[path].rstrip()) for path in entries]
    assert provider.max_in_flight >= 2


def test_fetch_error_isolated_and_flags_state(monkeypatch):
    files = {"a.md": "aaa", "b.md": "bbb", "c.md": "ccc"}
    provider = _ParallelProvider(files=files, fail_paths={"b.md"})

    loaded, had_error = rc._load_repo_context_files(
        provider, ["a.md", "b.md", "c.md"], from_default_branch=True)

    # The failing file is skipped; its neighbors still load in order.
    assert loaded == [("a.md", "aaa"), ("c.md", "ccc")]
    assert had_error is True
    assert sorted(provider.fetch_calls) == ["a.md", "b.md", "c.md"]


def test_mixed_local_and_sibling_fetch_parallel(monkeypatch):
    files = {"a.md": "aaa", "b.md": "bbb"}
    barrier = threading.Barrier(3)
    provider = _ParallelProvider(files=files, barrier=barrier)
    entries = ["a.md", {"repo_id": "o/sib", "file_path": "s.md"}, "b.md"]

    state = rc._RepoContextLoadState()
    loaded = list(rc._iter_repo_context_files(
        provider, entries, from_default_branch=True, state=state))

    # The sibling fetch joins the same worker window: all three overlap.
    assert provider.sibling_calls == [("o/sib", "s.md")]
    assert [label for label, _ in loaded] == [
        "a.md", "o/sib/s.md", "b.md"]
    assert state.had_content is True
    assert state.had_fetch_error is False


def test_inflight_window_bounds_concurrency(monkeypatch):
    # More files than the window: peak concurrency must stay <= the cap and
    # every file still loads exactly once, in order.
    count = rc._REPO_FILE_FETCH_MAX_INFLIGHT + 4
    files = {f"f{i}.md": f"c{i}" for i in range(count)}
    provider = _ParallelProvider(files=files, stagger=0.005)
    entries = list(files)

    loaded, had_error = rc._load_repo_context_files(
        provider, entries, from_default_branch=True)

    assert had_error is False
    assert [label for label, _ in loaded] == entries
    assert provider.max_in_flight <= rc._REPO_FILE_FETCH_MAX_INFLIGHT
    assert provider.max_in_flight >= 2
