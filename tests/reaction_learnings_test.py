"""Unit tests for pr_agent.algo.reaction_learnings (reaction polling -> learnings).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/reaction_learnings_test.py -v

Uses a fake provider and a throwaway AI_REVIEW_REPO_MEMORY dir — no network.
"""
import json
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import reaction_learnings as rx  # noqa: E402
from pr_agent.algo import repo_learnings as rl  # noqa: E402

SLUG = "acme/widgets"
API_URL = "https://api.github.com/repos/acme/widgets/pulls/7"


def _agent_body(fp: str = "cafe0001beef") -> str:
    return (
        "**Possible Issue**\n\nNullable deref here.\n\n"
        f"<!-- pr-agent-dedup: {fp} -->\n"
        "<!-- pr-agent-key-issue-location: 999999999999 -->"
    )


def _comment(cid: int, body: str | None = None) -> dict:
    return {
        "id": cid,
        "body": body if body is not None else _agent_body(),
        "path": "src/a.py",
        "html_url": f"https://github.com/acme/widgets/pull/7#discussion_r{cid}",
        "in_reply_to_id": None,
        "pr_number": 7,
    }


def _reactions(*contents: str) -> list[dict]:
    return [{"content": c} for c in contents]


class _FakeProvider:
    def __init__(self, comments, reactions=None, fail_comments=False,
                 fail_reactions=False):
        self._comments = comments
        self._reactions = reactions or {}
        self._fail_comments = fail_comments
        self._fail_reactions = fail_reactions
        self.reaction_calls = []

    def list_agent_review_comments(self, limit=30):
        if self._fail_comments:
            raise RuntimeError("boom")
        return list(self._comments)[:limit]

    def list_review_comment_reactions(self, comment_id):
        self.reaction_calls.append(comment_id)
        if self._fail_reactions:
            raise RuntimeError("boom")
        return self._reactions.get(comment_id, [])


@pytest.fixture()
def memory_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo_memory"
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


@pytest.fixture()
def state_path(tmp_path: Path) -> Path:
    return tmp_path / "reaction_state.json"


def _records() -> list[dict]:
    return rl.load_learnings(SLUG)


class TestCollect:
    def test_thumbs_down_appends_reaction_record(self, memory_root, state_path):
        provider = _FakeProvider(
            [_comment(11)],
            reactions={11: _reactions("-1", "-1")})
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 1
        recs = _records()
        assert len(recs) == 1
        rec = recs[0]
        assert rec["kind"] == "reaction"
        assert rec["sentiment"] == "negative"
        assert rec["reactions"] == {"up": 0, "down": 2}
        assert rec["pr"] == 7
        assert rec["pr_url"] == API_URL
        assert rec["path"] == "src/a.py"
        assert rec["fingerprint"] == "cafe0001beef"
        assert "Nullable deref" in rec["reply_text"] or "Possible Issue" in rec["reply_text"]

    def test_unchanged_signature_is_deduped(self, memory_root, state_path):
        provider = _FakeProvider([_comment(11)],
                                 reactions={11: _reactions("-1")})
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 1
        # Second poll, same reactions -> nothing new.
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 0
        # Third poll after another 👎 arrives -> signature changed -> new record.
        provider._reactions[11] = _reactions("-1", "-1")
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 1
        assert len(_records()) == 2

    def test_positive_signal_classified(self, memory_root, state_path):
        provider = _FakeProvider([_comment(12)],
                                 reactions={12: _reactions("+1", "+1", "+1")})
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 1
        rec = _records()[0]
        assert rec["sentiment"] == "positive"
        assert rec["reactions"] == {"up": 3, "down": 0}

    def test_balanced_reactions_are_neutral(self, memory_root, state_path):
        provider = _FakeProvider([_comment(13)],
                                 reactions={13: _reactions("+1", "-1")})
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 0
        assert _records() == []
        # ...and a later real signal on the same comment still records once.
        provider._reactions[13] = _reactions("-1", "-1", "-1")
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 1

    def test_no_reactions_records_nothing(self, memory_root, state_path):
        provider = _FakeProvider([_comment(14)], reactions={})
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 0
        assert _records() == []

    def test_provider_failures_fail_open(self, memory_root, state_path):
        for provider in (
            _FakeProvider([_comment(1)], fail_comments=True),
            _FakeProvider([_comment(2)], fail_reactions=True),
            object(),          # no provider methods at all
            None,
        ):
            assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                               state_path=state_path) == 0
        assert _records() == []

    def test_reaction_lookup_cap(self, memory_root, state_path, monkeypatch):
        monkeypatch.setattr(rx, "MAX_COMMENT_LOOKUPS", 3)
        comments = [_comment(i) for i in range(10)]
        provider = _FakeProvider(
            comments,
            reactions={i: _reactions("-1") for i in range(10)})
        appended = rx.collect_reaction_signals(provider, API_URL, SLUG,
                                                state_path=state_path)
        assert appended == 3
        assert len(provider.reaction_calls) == 3
        assert len(_records()) == 3

    def test_comment_scan_cap(self, memory_root, state_path):
        comments = [_comment(i) for i in range(rx.DEFAULT_MAX_COMMENTS + 10)]
        provider = _FakeProvider(comments)
        assert rx.collect_reaction_signals(provider, API_URL, SLUG,
                                           state_path=state_path) == 0
        # The provider itself enforces the scan limit.
        assert len(provider.reaction_calls) <= rx.MAX_COMMENT_LOOKUPS

    def test_default_state_file_under_memory_root(self, memory_root):
        provider = _FakeProvider([_comment(21)],
                                 reactions={21: _reactions("-1")})
        assert rx.collect_reaction_signals(provider, API_URL, SLUG) == 1
        state_files = list((memory_root / "learnings").glob("reaction_state_*.json"))
        assert len(state_files) == 1
        data = json.loads(state_files[0].read_text())
        assert data["21"]["sig"] == "0:1"
        # Second run dedupes via the default state file too.
        assert rx.collect_reaction_signals(provider, API_URL, SLUG) == 0


class TestFeedbackBlock:
    def test_reaction_records_render_distinctly(self, memory_root, state_path):
        provider = _FakeProvider([_comment(31)],
                                 reactions={31: _reactions("-1", "-1")})
        rx.collect_reaction_signals(provider, API_URL, SLUG,
                                    state_path=state_path)
        block = rl.build_feedback_block(SLUG, 1500)
        assert "[reaction]" in block
        assert "team disliked this finding" in block
        assert "👎2" in block

    def test_reaction_negative_counts_toward_rejected_themes(self,
                                                             memory_root,
                                                             state_path):
        # Two 👎 signals on the same fingerprint should surface as a
        # recurring rejected pattern, same as negative replies.
        provider = _FakeProvider(
            [_comment(41), _comment(42, body=_agent_body(fp="cafe0002beef"))],
            reactions={41: _reactions("-1"), 42: _reactions("-1")})
        # Same fingerprint on both comments so they aggregate.
        provider._comments[1]["body"] = _agent_body(fp="cafe0001beef")
        rx.collect_reaction_signals(provider, API_URL, SLUG,
                                    state_path=state_path)
        block = rl.build_feedback_block(SLUG, 1500)
        assert "rejected 2x" in block
