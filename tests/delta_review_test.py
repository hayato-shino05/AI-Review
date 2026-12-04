"""Unit tests for delta/incremental review (P0-4).

Covers the repo_memory/delta_state.json watermark, the request-scoped delta
file scoping in pr_processing, the GithubProvider compare helper, and the
github_app flag/wiring helpers. No network, no LLM.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/delta_review_test.py -v
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import pr_processing as pp  # noqa: E402
from pr_agent.algo.types import EDIT_TYPE, FilePatchInfo  # noqa: E402
from pr_agent.servers import github_app as ga  # noqa: E402

API_URL = "https://api.github.com/repos/o/r/pulls/9"


@pytest.fixture()
def memory_root(tmp_path, monkeypatch):
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


@pytest.fixture(autouse=True)
def clear_delta_ctx():
    yield
    pp.set_delta_review_since(None)


def _file(name, old=None):
    return FilePatchInfo("", "", "@@ patch", name, edit_type=EDIT_TYPE.MODIFIED,
                         old_filename=old)


class FakeDeltaProvider:
    """Minimal provider for scope_diff_files_for_delta."""

    def __init__(self, head="head2", names=None, error=None):
        self._head = head
        self._names = names
        self._error = error
        self.compare_calls = []

    def get_pr_head_sha(self):
        return self._head

    def get_files_changed_since(self, since_sha):
        self.compare_calls.append(since_sha)
        if self._error is not None:
            raise self._error
        return self._names


def _provider_without_compare(head="head2"):
    class NoCompare:
        def get_pr_head_sha(self):
            return head
    return NoCompare()


class TestDeltaStateStore:
    def test_record_and_read_roundtrip(self, memory_root):
        assert pp.record_reviewed_head("o/r", 9, "sha1", root=memory_root)
        assert pp.get_last_reviewed_head("o/r", 9, root=memory_root) == "sha1"
        # File shape matches the documented {"repo#pr": {head_sha, ts}} contract.
        data = json.loads((memory_root / "delta_state.json").read_text())
        assert data["o/r#9"]["head_sha"] == "sha1"
        assert data["o/r#9"]["ts"]

    def test_missing_entry_returns_empty(self, memory_root):
        assert pp.get_last_reviewed_head("o/r", 9, root=memory_root) == ""
        assert pp.get_last_reviewed_head("o/r", 10, root=memory_root) == ""

    def test_corrupt_state_file_is_safe(self, memory_root):
        (memory_root / "delta_state.json").write_text("{not json")
        assert pp.get_last_reviewed_head("o/r", 9, root=memory_root) == ""
        # Recording still works after a corrupt read.
        assert pp.record_reviewed_head("o/r", 9, "sha9", root=memory_root)
        assert pp.get_last_reviewed_head("o/r", 9, root=memory_root) == "sha9"

    def test_invalid_arguments_rejected(self, memory_root):
        assert not pp.record_reviewed_head("", 9, "sha", root=memory_root)
        assert not pp.record_reviewed_head("o/r", 0, "sha", root=memory_root)
        assert not pp.record_reviewed_head("o/r", 9, "", root=memory_root)

    def test_record_uses_env_root_by_default(self, memory_root):
        # No explicit root: resolution goes through AI_REVIEW_REPO_MEMORY.
        assert pp.record_reviewed_head("o/r", 9, "sha-env")
        assert pp.get_last_reviewed_head("o/r", 9) == "sha-env"


class TestScopeDiffFilesForDelta:
    def test_no_delta_request_passes_through(self):
        files = [_file("a.py"), _file("b.py")]
        provider = FakeDeltaProvider(names={"a.py"})
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert out is files and scope is None
        assert provider.compare_calls == []

    def test_scopes_to_changed_files(self):
        pp.set_delta_review_since("oldsha")
        files = [_file("a.py"), _file("b.py"), _file("c.py")]
        provider = FakeDeltaProvider(names={"b.py"})
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert [f.filename for f in out] == ["b.py"]
        assert scope is not None and scope.since_sha == "oldsha"
        assert provider.compare_calls == ["oldsha"]

    def test_rename_matches_previous_filename(self):
        pp.set_delta_review_since("oldsha")
        renamed = _file("new_name.py", old="old_name.py")
        provider = FakeDeltaProvider(names={"old_name.py"})
        out, _ = pp.scope_diff_files_for_delta([renamed, _file("other.py")], provider)
        assert [f.filename for f in out] == ["new_name.py"]

    def test_compare_failure_falls_back_to_full(self):
        pp.set_delta_review_since("oldsha")
        files = [_file("a.py"), _file("b.py")]
        provider = FakeDeltaProvider(error=RuntimeError("api down"))
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert out is files and scope is None

    def test_missing_provider_capability_falls_back(self):
        pp.set_delta_review_since("oldsha")
        files = [_file("a.py")]
        provider = _provider_without_compare()
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert out is files and scope is None

    def test_empty_compare_result_falls_back(self):
        pp.set_delta_review_since("oldsha")
        files = [_file("a.py")]
        provider = FakeDeltaProvider(names=set())
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert out is files and scope is None

    def test_no_matching_diff_files_falls_back(self):
        pp.set_delta_review_since("oldsha")
        files = [_file("a.py"), _file("b.py")]
        provider = FakeDeltaProvider(names={"unrelated.py"})
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert out is files and scope is None
        # The fallback is sticky: header lookups must not advertise a delta.
        assert pp._resolve_delta_scope(provider) is None

    def test_same_head_sha_skips_compare(self):
        pp.set_delta_review_since("head2")
        files = [_file("a.py")]
        provider = FakeDeltaProvider(head="head2", names={"a.py"})
        out, scope = pp.scope_diff_files_for_delta(files, provider)
        assert out is files and scope is None
        assert provider.compare_calls == []

    def test_scope_resolved_once_per_request(self):
        pp.set_delta_review_since("oldsha")
        provider = FakeDeltaProvider(names={"a.py"})
        pp.scope_diff_files_for_delta([_file("a.py")], provider)
        pp.scope_diff_files_for_delta([_file("a.py")], provider)
        assert provider.compare_calls == ["oldsha"]


class TestDeltaPreamble:
    def test_preamble_contains_since_sha(self):
        pp.set_delta_review_since("deadbeef")
        provider = FakeDeltaProvider(names={"a.py"})
        _, scope = pp.scope_diff_files_for_delta([_file("a.py")], provider)
        header = pp._delta_preamble(scope)
        assert "Delta review" in header and "deadbeef" in header
        assert "incremental" in header

    def test_no_scope_no_header(self):
        assert pp._delta_preamble(None) == ""
        assert pp._with_delta_header("diff", "") == "diff"
        assert pp._with_delta_header("", "hdr") == ""


class TestProviderCompareHelper:
    """GithubProvider.get_files_changed_since against a fake compare API."""

    def _provider(self, head_sha="head2", compare_result=None, compare_error=None):
        from pr_agent.git_providers.github_provider import GithubProvider
        provider = object.__new__(GithubProvider)
        provider.pr = SimpleNamespace(head=SimpleNamespace(sha=head_sha))

        def _compare(base, head):
            if compare_error is not None:
                raise compare_error
            assert (base, head) == ("oldsha", head_sha)
            return SimpleNamespace(files=compare_result or [])

        provider._get_repo = lambda: SimpleNamespace(compare=_compare)
        return provider

    def test_collects_filenames_and_previous_filenames(self):
        provider = self._provider(compare_result=[
            SimpleNamespace(filename="a.py", previous_filename=None),
            SimpleNamespace(filename="new.py", previous_filename="old.py"),
        ])
        assert provider.get_files_changed_since("oldsha") == {"a.py", "new.py", "old.py"}

    def test_missing_sha_raises(self):
        provider = self._provider()
        with pytest.raises(ValueError):
            provider.get_files_changed_since("")

    def test_api_error_propagates_for_caller_fallback(self):
        provider = self._provider(compare_error=RuntimeError("api down"))
        with pytest.raises(RuntimeError):
            provider.get_files_changed_since("oldsha")

    def test_compare_at_300_file_cap_is_inconclusive(self):
        # GitHub's compare API truncates the files array at 300 entries with
        # no pagination; a full page must raise so the caller falls back to
        # a full review instead of silently scoping to a subset.
        provider = self._provider(compare_result=[
            SimpleNamespace(filename=f"f{i}.py", previous_filename=None)
            for i in range(300)
        ])
        with pytest.raises(RuntimeError, match="300"):
            provider.get_files_changed_since("oldsha")

    def test_compare_just_below_cap_still_scopes(self):
        provider = self._provider(compare_result=[
            SimpleNamespace(filename=f"f{i}.py", previous_filename=None)
            for i in range(299)
        ])
        names = provider.get_files_changed_since("oldsha")
        assert len(names) == 299


class TestGithubAppHelpers:
    def _settings(self, enabled):
        return SimpleNamespace(get=lambda key, default=None: (
            enabled if key == "github_app.delta_review_enabled" else default))

    def test_flag_disabled_returns_empty(self, memory_root, monkeypatch):
        pp.record_reviewed_head("o/r", 9, "oldsha", root=memory_root)
        monkeypatch.setattr(ga, "get_settings", lambda: self._settings(False))
        provider = FakeDeltaProvider(head="newsha")
        assert ga._delta_review_base_sha(API_URL, provider) == ""

    def test_flag_enabled_returns_stored_sha(self, memory_root, monkeypatch):
        pp.record_reviewed_head("o/r", 9, "oldsha", root=memory_root)
        monkeypatch.setattr(ga, "get_settings", lambda: self._settings(True))
        provider = FakeDeltaProvider(head="newsha")
        assert ga._delta_review_base_sha(API_URL, provider) == "oldsha"

    def test_missing_state_returns_empty(self, memory_root, monkeypatch):
        monkeypatch.setattr(ga, "get_settings", lambda: self._settings(True))
        provider = FakeDeltaProvider(head="newsha")
        assert ga._delta_review_base_sha(API_URL, provider) == ""

    def test_same_head_returns_empty(self, memory_root, monkeypatch):
        pp.record_reviewed_head("o/r", 9, "same", root=memory_root)
        monkeypatch.setattr(ga, "get_settings", lambda: self._settings(True))
        provider = FakeDeltaProvider(head="same")
        assert ga._delta_review_base_sha(API_URL, provider) == ""

    def test_record_reviewed_head_sha_writes_state(self, memory_root):
        provider = FakeDeltaProvider(head="published-sha")
        ga._record_reviewed_head_sha(API_URL, provider)
        assert pp.get_last_reviewed_head("o/r", 9, root=memory_root) == "published-sha"

    def test_record_swallows_provider_failure(self, memory_root):
        class BadProvider:
            def get_pr_head_sha(self):
                raise RuntimeError("boom")
        # Must not raise.
        ga._record_reviewed_head_sha(API_URL, BadProvider())
        assert pp.get_last_reviewed_head("o/r", 9, root=memory_root) == ""

    @pytest.mark.parametrize("command,expected", [
        ("/review", True),
        ("/review -i", True),
        (["/review"], True),
        ("review_pr", True),
        ("/auto_review", True),
        ("/describe", False),
        ("/improve", False),
        ("/answer", False),
        ("", False),
    ])
    def test_is_review_publish_command(self, command, expected):
        assert ga._is_review_publish_command(command) is expected
