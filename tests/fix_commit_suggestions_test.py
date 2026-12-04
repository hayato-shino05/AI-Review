"""Tests for pr_reviewer.fix_commit_enabled (P1-8).

When enabled on a provider that renders ```suggestion fences as one-click
commits (GitHub), closed suggestion blocks inside a finding's issue_content
must survive into the inline review comment body instead of being downgraded
to ```text. Stray/unclosed openers are still neutralized, and the default
(flag off, or a provider without the capability) keeps the old stripping.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/fix_commit_suggestions_test.py -v
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.config_loader import get_settings
from pr_agent.tools.pr_reviewer import (
    PRReviewer,
    _fix_commit_suggestions_enabled,
    _preserve_commit_suggestion_fences,
)


def _reviewer(provider=None):
    r = PRReviewer.__new__(PRReviewer)
    r.git_provider = provider if provider is not None else types.SimpleNamespace()
    return r


def _set_flag(value: bool):
    get_settings().set("pr_reviewer.fix_commit_enabled", value)


def _issue(content: str) -> dict:
    return {
        "relevant_file": "src/app.py",
        "issue_header": "Possible Bug",
        "issue_content": content,
        "start_line": 3,
        "end_line": 5,
    }


def _diff_files():
    head = "\n".join(f"line{i}" for i in range(1, 11))
    return {"src/app.py": types.SimpleNamespace(filename="src/app.py", head_file=head)}


class _GithubLikeProvider:
    def supports_commit_suggestion_fences(self):
        return True


# --- _preserve_commit_suggestion_fences ------------------------------------

def test_preserve_keeps_closed_block_verbatim():
    content = "Bug here.\n\n```suggestion\nfixed_line()\n```\n\nMore text."
    out = _preserve_commit_suggestion_fences(content)
    assert "```suggestion\nfixed_line()\n```" in out
    assert "More text." in out


def test_preserve_downgrades_stray_opener():
    content = "intro\n\n```suggestion\nunclosed fence"
    out = _preserve_commit_suggestion_fences(content)
    assert "```suggestion" not in out
    assert "```text" in out


def test_preserve_mixed_closed_and_stray():
    content = (
        "```suggestion stray opener text\n"
        "middle\n"
        "```suggestion\nreal_fix()\n```\n"
        "tail"
    )
    out = _preserve_commit_suggestion_fences(content)
    # the well-formed block survives with its fence
    assert "```suggestion\nreal_fix()\n```" in out
    # no stray ```suggestion opener remains outside a closed block
    assert out.count("```suggestion") == 1


def test_preserve_no_fences_unchanged():
    content = "plain prose\n\n```python\nx = 1\n```"
    assert _preserve_commit_suggestion_fences(content) == content


# --- _fix_commit_suggestions_enabled gating --------------------------------

def test_disabled_by_default_flag_off():
    _set_flag(False)
    try:
        assert _fix_commit_suggestions_enabled(_GithubLikeProvider()) is False
    finally:
        _set_flag(False)


def test_enabled_requires_provider_capability():
    _set_flag(True)
    try:
        assert _fix_commit_suggestions_enabled(types.SimpleNamespace()) is False
        assert _fix_commit_suggestions_enabled(_GithubLikeProvider()) is True
        assert _fix_commit_suggestions_enabled(None) is False
    finally:
        _set_flag(False)


def test_enabled_swallows_provider_errors():
    _set_flag(True)

    class _Boom:
        def supports_commit_suggestion_fences(self):
            raise RuntimeError("provider blew up")

    try:
        assert _fix_commit_suggestions_enabled(_Boom()) is False
    finally:
        _set_flag(False)


# --- _build_key_issue_comment integration ----------------------------------

def test_comment_strips_fence_when_flag_off():
    _set_flag(False)
    try:
        comment = _reviewer(_GithubLikeProvider())._build_key_issue_comment(
            _issue("Bug.\n\n```suggestion\nfixed()\n```"), _diff_files())
        assert comment is not None
        assert "```suggestion" not in comment["body"]
        assert "```text" in comment["body"]
    finally:
        _set_flag(False)


def test_comment_preserves_fence_when_enabled_on_github():
    _set_flag(True)
    try:
        comment = _reviewer(_GithubLikeProvider())._build_key_issue_comment(
            _issue("Bug.\n\n```suggestion\nfixed()\n```"), _diff_files())
        assert comment is not None
        assert "```suggestion\nfixed()\n```" in comment["body"]
    finally:
        _set_flag(False)


def test_comment_still_strips_fence_on_unsupported_provider():
    _set_flag(True)
    try:
        comment = _reviewer(types.SimpleNamespace())._build_key_issue_comment(
            _issue("Bug.\n\n```suggestion\nfixed()\n```"), _diff_files())
        assert comment is not None
        assert "```suggestion" not in comment["body"]
    finally:
        _set_flag(False)


def test_github_provider_reports_capability():
    from pr_agent.git_providers.github_provider import GithubProvider
    assert GithubProvider.supports_commit_suggestion_fences(object.__new__(GithubProvider)) is True
