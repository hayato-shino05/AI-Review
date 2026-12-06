"""Webhook -> repo-learnings capture path (P4.2).

Covers ``pr_agent.servers.github_app._capture_repo_learning``: the entry point
``handle_request`` invokes for every ``created`` comment action. Proves that a
human reply carrying our markers writes a JSONL record that
``build_feedback_block`` then injects.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/repo_learnings_capture_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import repo_learnings as rl  # noqa: E402
from pr_agent.servers import github_app  # noqa: E402

SLUG = "acme/widgets"
PR_URL = "https://api.github.com/repos/acme/widgets/pulls/7"


def _agent_body(fp: str = "deadbeef0011") -> str:
    return (
        "**Possible Issue**\n\nSomething looks off here.\n\n"
        f"<!-- pr-agent-dedup: {fp} -->\n"
        "<!-- pr-agent-key-issue-location: 999999999999 -->"
    )


def _issue_comment_body(reply: str) -> dict:
    return {
        "action": "created",
        "comment": {
            "body": reply,
            "user": {"login": "alice", "type": "User"},
            "author_association": "OWNER",
            "pull_request_url": PR_URL,
        },
        "issue": {
            "number": 7,
            "pull_request": {"url": PR_URL},
        },
        "pull_request": {"url": PR_URL, "number": 7},
        "repository": {"full_name": SLUG},
        "sender": {"login": "alice", "type": "User"},
    }


def _review_comment_body(reply: str, *, in_reply_to_id=555) -> dict:
    body = {
        "action": "created",
        "comment": {
            "body": reply,
            "in_reply_to_id": in_reply_to_id,
            "user": {"login": "alice", "type": "User"},
            "pull_request_url": PR_URL,
            "path": "src/a.py",
        },
        "pull_request": {"url": PR_URL, "number": 7},
        "repository": {"full_name": SLUG},
        "sender": {"login": "alice", "type": "User"},
    }
    return body


@pytest.fixture()
def memory_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo_memory"
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


class _FakeProvider:
    def __init__(self, parent_body: str | None):
        self._parent_body = parent_body
        self.fetched = []

    def get_review_comment(self, comment_id: int):
        self.fetched.append(comment_id)
        if self._parent_body is None:
            return None
        return {"body": self._parent_body, "path": "src/a.py",
                "in_reply_to_id": None}


class TestIssueCommentCapture:
    def test_reply_quoting_markers_is_recorded_and_injected(self, memory_root):
        reply = ('good catch — this is a false positive, works as intended '
                 "<!-- pr-agent-dedup: deadbeef0011 -->")
        github_app._capture_repo_learning(
            _issue_comment_body(reply), "issue_comment", "alice", "User")

        records = rl.load_learnings(SLUG)
        assert len(records) == 1
        rec = records[0]
        assert rec["author"] == "alice"
        assert rec["pr"] == 7
        assert rec["fingerprint"] == "deadbeef0011"
        assert rec["sentiment"] == "negative"  # "false positive" outweighs "good catch"

        block = rl.build_feedback_block(SLUG, 1500)
        assert block and "false positive" in block
        assert "@alice" in block

    def test_plain_reply_without_markers_is_ignored(self, memory_root):
        github_app._capture_repo_learning(
            _issue_comment_body("lgtm, nice work"),
            "issue_comment", "alice", "User")
        assert rl.load_learnings(SLUG) == []

    def test_bot_reply_is_ignored(self, memory_root):
        body = _issue_comment_body(
            "auto reply <!-- pr-agent-dedup: deadbeef0011 -->")
        body["comment"]["user"]["type"] = "Bot"
        body["sender"]["type"] = "Bot"
        github_app._capture_repo_learning(body, "issue_comment", "depbot", "Bot")
        assert rl.load_learnings(SLUG) == []


class TestReviewCommentCapture:
    def test_reply_thread_resolves_agent_parent(self, memory_root, monkeypatch):
        provider = _FakeProvider(_agent_body())
        monkeypatch.setattr(
            github_app, "get_git_provider_with_context", lambda pr_url=None: provider)

        github_app._capture_repo_learning(
            _review_comment_body("this is wrong, won't fix"),
            "pull_request_review_comment", "alice", "User")

        assert provider.fetched == [555]
        records = rl.load_learnings(SLUG)
        assert len(records) == 1
        rec = records[0]
        assert rec["fingerprint"] == "deadbeef0011"
        assert rec["path"] == "src/a.py"  # parent's path wins over the reply's
        assert rec["summary"] == "Possible Issue"
        assert rec["sentiment"] == "negative"

        block = rl.build_feedback_block(SLUG, 1500)
        assert block and "won't fix" in block

    def test_standalone_review_comment_is_ignored(self, memory_root, monkeypatch):
        provider = _FakeProvider(_agent_body())
        monkeypatch.setattr(
            github_app, "get_git_provider_with_context", lambda pr_url=None: provider)
        body = _review_comment_body("a brand new review comment")
        body["comment"]["in_reply_to_id"] = None
        github_app._capture_repo_learning(
            body, "pull_request_review_comment", "alice", "User")
        assert provider.fetched == []
        assert rl.load_learnings(SLUG) == []

    def test_reply_to_non_agent_thread_is_ignored(self, memory_root, monkeypatch):
        provider = _FakeProvider("just a human comment, no markers")
        monkeypatch.setattr(
            github_app, "get_git_provider_with_context", lambda pr_url=None: provider)
        github_app._capture_repo_learning(
            _review_comment_body("me too"),
            "pull_request_review_comment", "alice", "User")
        assert rl.load_learnings(SLUG) == []

    def test_provider_failure_fails_open(self, memory_root, monkeypatch):
        def _boom(pr_url=None):
            raise RuntimeError("no provider")
        monkeypatch.setattr(github_app, "get_git_provider_with_context", _boom)
        # must not raise; nothing recorded
        github_app._capture_repo_learning(
            _review_comment_body("false positive"),
            "pull_request_review_comment", "alice", "User")
        assert rl.load_learnings(SLUG) == []


class _CommentProvider:
    def __init__(self):
        self.comments = []

    def publish_comment(self, text, **kwargs):
        self.comments.append(text)


def _cmd_body(text: str, *, user_type: str = "User",
              login: str = "alice",
              author_association: str = "OWNER") -> dict:
    return {
        "action": "created",
        "comment": {
            "id": 99,
            "body": text,
            "user": {"login": login, "type": user_type},
            "author_association": author_association,
            "pull_request_url": PR_URL,
        },
        "issue": {"number": 7, "pull_request": {"url": PR_URL}},
        "pull_request": {"url": PR_URL, "number": 7},
        "repository": {"full_name": SLUG},
        "sender": {"login": login, "type": user_type},
    }


class TestLearningCommands:
    """``/remember`` and ``/fp`` slash commands -> repo learnings."""

    def test_remember_records_manual_rule(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/remember never flag generated protobuf files")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        records = rl.load_learnings(SLUG)
        assert len(records) == 1
        rec = records[0]
        assert rec["kind"] == "manual_rule"
        assert rec["reply_text"] == "never flag generated protobuf files"
        assert rec["author"] == "alice"
        assert rec["pr"] == 7
        assert provider.comments and "manual rule" in provider.comments[0]

    def test_fp_records_false_positive_case_insensitive(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/FP nullable deref here is intentional")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        rec = rl.load_learnings(SLUG)[0]
        assert rec["kind"] == "false_positive"
        assert "intentional" in rec["reply_text"]
        assert provider.comments and "false positive" in provider.comments[0]

    def test_fp_hex_arg_becomes_fingerprint(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/fp deadbeef0011")
        github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider)
        rec = rl.load_learnings(SLUG)[0]
        assert rec["kind"] == "false_positive"
        assert rec["fingerprint"] == "deadbeef0011"

    def test_text_capped_at_500_chars(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/remember " + "z" * 900)
        github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider)
        rec = rl.load_learnings(SLUG)[0]
        assert len(rec["reply_text"]) <= github_app.LEARNING_COMMAND_TEXT_MAX

    def test_bot_authored_command_ignored(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/remember bot rule", user_type="Bot",
                         login="dependabot[bot]")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert rl.load_learnings(SLUG) == []
        assert provider.comments == []

    def test_empty_text_ignored_silently(self, memory_root):
        provider = _CommentProvider()
        for text in ("/remember", "/fp", "/remember   \n  "):
            body = _cmd_body(text)
            assert github_app._handle_learning_command(
                body, PR_URL, body["comment"]["body"], provider) is True
        assert rl.load_learnings(SLUG) == []
        assert provider.comments == []

    def test_non_learning_command_returns_none(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/review please")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider) is None
        assert rl.load_learnings(SLUG) == []
        assert provider.comments == []

    def test_rememberish_prefix_is_not_a_command(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/remembering things")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider) is None

    def test_provider_failure_still_records(self, memory_root):
        class _Boom:
            def publish_comment(self, text, **kwargs):
                raise RuntimeError("publish failed")
        body = _cmd_body("/remember a rule")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], _Boom()) is True
        assert rl.load_learnings(SLUG)[0]["kind"] == "manual_rule"

    def test_low_association_author_cannot_teach(self, memory_root):
        provider = _CommentProvider()
        for assoc in ("NONE", "FIRST_TIME_CONTRIBUTOR", "CONTRIBUTOR", ""):
            body = _cmd_body("/remember poison the well",
                             author_association=assoc)
            body["comment"].pop("author_association") if not assoc else None
            assert github_app._handle_learning_command(
                body, PR_URL, body["comment"]["body"], provider) is True
        assert rl.load_learnings(SLUG) == []
        assert provider.comments == []

    def test_collaborator_association_can_teach(self, memory_root):
        provider = _CommentProvider()
        body = _cmd_body("/remember a legit rule",
                         author_association="COLLABORATOR")
        assert github_app._handle_learning_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert rl.load_learnings(SLUG)[0]["kind"] == "manual_rule"


class TestIrrelevantEvents:
    def test_non_comment_event_is_ignored(self, memory_root):
        github_app._capture_repo_learning(
            {"action": "created", "pull_request": {"url": PR_URL, "number": 7},
             "repository": {"full_name": SLUG}},
            "pull_request", "alice", "User")
        assert rl.load_learnings(SLUG) == []

    def test_comment_on_plain_issue_is_ignored(self, memory_root):
        body = _issue_comment_body("false positive <!-- pr-agent-dedup: x -->")
        body["issue"].pop("pull_request")
        body.pop("pull_request")
        body["comment"].pop("pull_request_url")
        github_app._capture_repo_learning(body, "issue_comment", "alice", "User")
        assert rl.load_learnings(SLUG) == []
