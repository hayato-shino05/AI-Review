"""Tests for GithubProvider._get_complete_files retry semantics.

The file-count check exists to refuse reviewing a moving target, but a bare
count mismatch is usually GitHub API inconsistency — it must earn one fresh
attempt before failing the review (observed live: "returned 62 files but
reported 58" aborted a codegrove review with zero retries).
"""

import pytest

from pr_agent.git_providers.github_provider import GithubProvider
from pr_agent.git_providers.git_provider import IncompletePullRequestFilesError


class _FakeHead:
    def __init__(self, sha="headsha"):
        self.sha = sha


class _FakeBase:
    def __init__(self, sha="basesha", ref="main"):
        self.sha = sha
        self.ref = ref


class _FakePR:
    """Minimal stand-in for a PyGithub PullRequest."""

    def __init__(self, file_batches, changed_files, head_sha="headsha", base_sha="basesha"):
        # file_batches: list of file-lists returned by successive get_files() calls
        self._file_batches = list(file_batches)
        self.changed_files = changed_files
        self.head = _FakeHead(head_sha)
        self.base = _FakeBase(base_sha)
        self.get_files_calls = 0

    def get_files(self):
        batch = self._file_batches[min(self.get_files_calls, len(self._file_batches) - 1)]
        self.get_files_calls += 1
        return iter(batch)


def _provider_with(pr, refreshed_pr=None):
    provider = object.__new__(GithubProvider)
    provider.pr = pr
    provider.git_files = None
    provider._get_pr = lambda: refreshed_pr if refreshed_pr is not None else pr
    return provider


def test_count_mismatch_retries_once_then_succeeds():
    # Metadata always reports 2 files; first collection transiently returns 3,
    # the retry returns the consistent 2.
    pr = _FakePR([[object()] * 3, [object()] * 2], changed_files=2)
    provider = _provider_with(pr)
    files = provider._get_complete_files()
    assert pr.get_files_calls == 2
    assert len(files) == 2


def test_count_mismatch_twice_still_raises():
    pr = _FakePR([[object()] * 3], changed_files=2)
    provider = _provider_with(pr)
    with pytest.raises(IncompletePullRequestFilesError, match="reported 2"):
        provider._get_complete_files()
    assert pr.get_files_calls == 2


def test_revision_change_never_retries():
    pr = _FakePR([[object()] * 3], changed_files=3)
    moved = _FakePR([[object()] * 3], changed_files=3, head_sha="movedsha")
    provider = _provider_with(pr, refreshed_pr=moved)
    with pytest.raises(IncompletePullRequestFilesError, match="revision changed"):
        provider._get_complete_files()
    assert pr.get_files_calls == 1
