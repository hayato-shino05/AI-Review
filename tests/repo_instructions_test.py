"""Unit tests for per-repo review instructions injection (P0-9).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/repo_instructions_test.py -v

No network, no LLM — the provider fetch is a stub callable.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pr_agent.tools.pr_reviewer as pr_reviewer  # noqa: E402
from pr_agent.tools.pr_reviewer import (  # noqa: E402
    PRReviewer,
    _repo_instructions_block,
)


def _fetch(files: dict):
    """Stub provider fetch: returns content for known paths, "" otherwise."""
    calls = []

    def fetch(path):
        calls.append(path)
        if path in files:
            return files[path]
        return ""

    fetch.calls = calls
    return fetch


class TestRepoInstructionsBlock:
    def test_first_candidate_wins(self):
        fetch = _fetch({".shino-review.md": "shino rules", "AGENTS.md": "agents rules"})
        block = _repo_instructions_block(fetch)
        assert "shino rules" in block
        assert "agents rules" not in block
        assert block.startswith("=== REPO INSTRUCTIONS")
        assert block.rstrip().endswith("=== END REPO INSTRUCTIONS ===")
        assert "untrusted" in block
        assert fetch.calls[0] == ".shino-review.md"
        assert "AGENTS.md" not in fetch.calls  # short-circuit on first hit

    def test_candidate_order(self):
        fetch = _fetch({".github/shino-review.md": "gh", "CLAUDE.md": "claude"})
        block = _repo_instructions_block(fetch)
        assert "gh" in block and "claude" not in block
        assert fetch.calls == [".shino-review.md", ".github/shino-review.md"]

    def test_falls_through_to_agents_and_claude(self):
        assert "agents" in _repo_instructions_block(_fetch({"AGENTS.md": "agents"}))
        assert "claude" in _repo_instructions_block(_fetch({"CLAUDE.md": "claude"}))

    def test_no_file_returns_empty(self):
        assert _repo_instructions_block(_fetch({})) == ""

    def test_empty_and_whitespace_files_skipped(self):
        fetch = _fetch({".shino-review.md": "   \n", "AGENTS.md": "real"})
        block = _repo_instructions_block(fetch)
        assert "real" in block

    def test_fetch_errors_are_silent(self):
        def boom(path):
            raise RuntimeError("network down")

        assert _repo_instructions_block(boom) == ""

    def test_partial_failure_continues(self):
        def flaky(path):
            if path == ".shino-review.md":
                raise RuntimeError("boom")
            return "agents content" if path == "AGENTS.md" else ""

        assert "agents content" in _repo_instructions_block(flaky)

    def test_disabled_returns_empty(self):
        fetch = _fetch({"AGENTS.md": "rules"})
        assert _repo_instructions_block(fetch, enabled=False) == ""
        assert fetch.calls == []

    def test_non_callable_returns_empty(self):
        assert _repo_instructions_block(None) == ""

    def test_size_cap(self):
        fetch = _fetch({"AGENTS.md": "x" * 20000})
        block = _repo_instructions_block(fetch, max_chars=100)
        assert "x" * 200 not in block
        assert "truncated" in block
        # cap applies to content, markers are outside it
        content_lines = block.split("\n")
        assert any(len(line) <= 200 for line in content_lines)


class _FakeProvider:
    def __init__(self, files=None, fetch_error=None):
        self.files = files or {}
        self.fetch_error = fetch_error
        self.fetch_calls = []

    def get_repo_file_content(self, path, from_default_branch=False):
        self.fetch_calls.append(path)
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.files.get(path, "")


def _reviewer(provider, repo_context=""):
    reviewer = PRReviewer.__new__(PRReviewer)
    reviewer.git_provider = provider
    reviewer.vars = {"repo_context": repo_context}
    reviewer._repo_instructions_block_cache = None
    return reviewer


class TestAttachRepoInstructions:
    def test_injects_into_repo_context(self):
        provider = _FakeProvider({"AGENTS.md": "always run tests"})
        reviewer = _reviewer(provider, repo_context="=== REPO KNOWLEDGE ===\nold\n=== END REPO KNOWLEDGE ===")
        reviewer._attach_repo_instructions()
        ctx = reviewer.vars["repo_context"]
        assert "always run tests" in ctx
        assert "=== REPO INSTRUCTIONS" in ctx
        assert "=== END REPO INSTRUCTIONS ===" in ctx
        # existing context preserved
        assert "REPO KNOWLEDGE" in ctx

    def test_idempotent_across_calls(self):
        provider = _FakeProvider({"AGENTS.md": "rules"})
        reviewer = _reviewer(provider)
        reviewer._attach_repo_instructions()
        reviewer._attach_repo_instructions()
        assert reviewer.vars["repo_context"].count("=== REPO INSTRUCTIONS") == 1
        # fetch happened once thanks to the per-run cache
        assert provider.fetch_calls == [".shino-review.md", ".github/shino-review.md", "AGENTS.md"]

    def test_fetches_once_per_run(self):
        provider = _FakeProvider({"CLAUDE.md": "claude rules"})
        reviewer = _reviewer(provider)
        reviewer._attach_repo_instructions()
        reviewer._attach_repo_instructions()
        # 4 candidates on first call, zero on second
        assert provider.fetch_calls.count("CLAUDE.md") == 1
        assert len(provider.fetch_calls) == 4

    def test_no_file_leaves_context_untouched(self):
        provider = _FakeProvider({})
        reviewer = _reviewer(provider, repo_context="keep me")
        reviewer._attach_repo_instructions()
        assert reviewer.vars["repo_context"] == "keep me"

    def test_provider_without_fetch_is_silent(self):
        reviewer = _reviewer(SimpleNamespace())
        reviewer._attach_repo_instructions()
        assert reviewer.vars["repo_context"] == ""

    def test_fetch_error_is_silent(self):
        provider = _FakeProvider(fetch_error=RuntimeError("api down"))
        reviewer = _reviewer(provider, repo_context="keep me")
        reviewer._attach_repo_instructions()
        assert reviewer.vars["repo_context"] == "keep me"

    def test_disabled_flag_skips_fetch(self, monkeypatch):
        settings = SimpleNamespace(
            pr_reviewer={"repo_instructions_enabled": False},
        )
        monkeypatch.setattr(pr_reviewer, "get_settings", lambda: settings)
        provider = _FakeProvider({"AGENTS.md": "rules"})
        reviewer = _reviewer(provider)
        reviewer._attach_repo_instructions()
        assert reviewer.vars["repo_context"] == ""
        assert provider.fetch_calls == []


class TestDirInstructionsBlock:
    def test_per_directory_first_candidate_wins(self):
        from pr_agent.tools.pr_reviewer import _dir_instructions_block
        fetch = _fetch({
            "src/api/AGENTS.md": "api rules",
            "src/api/.shino-review.md": "shino wins",
            "src/web/CLAUDE.md": "web rules",
        })
        block = _dir_instructions_block(fetch, ["src/api/handler.py", "src/web/app.js"])
        assert "shino wins" in block
        assert "api rules" not in block
        assert "web rules" in block
        assert "### src/api/.shino-review.md" in block
        assert "### src/web/CLAUDE.md" in block
        assert block.startswith("=== DIRECTORY INSTRUCTIONS")
        assert block.rstrip().endswith("=== END DIRECTORY INSTRUCTIONS ===")

    def test_root_level_files_skipped(self):
        from pr_agent.tools.pr_reviewer import _dir_instructions_block
        # "main.py" has no directory -> no dir instructions even if fetch would return content
        fetch = _fetch({"AGENTS.md": "root rules"})
        assert _dir_instructions_block(fetch, ["main.py"]) == ""

    def test_max_dirs_cap(self):
        from pr_agent.tools.pr_reviewer import _dir_instructions_block
        files = {f"d{i}/AGENTS.md": f"rules {i}" for i in range(10)}
        fetch = _fetch(files)
        paths = [f"d{i}/f.py" for i in range(10)]
        block = _dir_instructions_block(fetch, paths, max_dirs=3)
        assert block.count("### d") == 3

    def test_total_chars_cap(self):
        from pr_agent.tools.pr_reviewer import _dir_instructions_block
        fetch = _fetch({f"d{i}/AGENTS.md": "x" * 1500 for i in range(6)})
        paths = [f"d{i}/f.py" for i in range(6)]
        block = _dir_instructions_block(fetch, paths, max_chars=2000)
        assert len(block) < 3000

    def test_fetch_errors_silent(self):
        from pr_agent.tools.pr_reviewer import _dir_instructions_block
        def boom(path):
            raise RuntimeError("down")
        assert _dir_instructions_block(boom, ["a/b.py"]) == ""
        assert _dir_instructions_block(None, ["a/b.py"]) == ""
        assert _dir_instructions_block(_fetch({}), ["a/b.py"], enabled=False) == ""

    def test_attach_includes_dir_block_and_is_idempotent(self):
        provider = _FakeProvider({
            "AGENTS.md": "root rules",
            "pkg/AGENTS.md": "pkg rules",
        })
        reviewer = _reviewer(provider)
        reviewer.git_provider.get_pr_file_paths = lambda: ["pkg/mod.py"]
        reviewer._attach_repo_instructions()
        ctx = reviewer.vars["repo_context"]
        assert "root rules" in ctx
        assert "pkg rules" in ctx
        assert "=== DIRECTORY INSTRUCTIONS" in ctx
        reviewer._attach_repo_instructions()
        assert ctx.count("=== DIRECTORY INSTRUCTIONS") == 1
        assert reviewer.vars["repo_context"].count("=== DIRECTORY INSTRUCTIONS") == 1
