"""Tests for the /checks and /labels local slash commands (Qodo parity).

Covers the pure summarizers in ``pr_agent.algo.ci_feedback`` and
``pr_agent.algo.label_suggester`` plus the interception/dedup/fail-open
behavior of ``github_app._handle_info_command``. No network access — the
provider is a fake.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/info_commands_test.py -v
"""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo import ci_feedback, label_suggester  # noqa: E402
from pr_agent.servers import github_app  # noqa: E402

SLUG = "acme/widgets"
PR_URL = "https://api.github.com/repos/acme/widgets/pulls/7"
SHA = "0123456789abcdef0123456789abcdef01234567"


def _run(name, conclusion="failure", status="completed", url="https://ci.example/1",
         summary="boom"):
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "details_url": url,
        "output": {"title": "", "summary": summary, "text": ""},
    }


class TestSummarizeCheckRuns:
    def test_failures_pending_and_passed(self):
        runs = [
            _run("unit-tests", "failure"),
            _run("lint", "success"),
            _run("e2e", None, status="in_progress"),
            _run("build", "timed_out"),
        ]
        s = ci_feedback.summarize_check_runs(runs)
        assert s["total"] == 4
        assert s["passed"] == 1
        assert [f["name"] for f in s["failures"]] == ["unit-tests", "build"]
        assert [p["name"] for p in s["pending"]] == ["e2e"]
        assert s["failures"][0]["url"] == "https://ci.example/1"
        assert s["failures"][0]["summary"] == "boom"

    def test_neutral_and_skipped_are_not_failures(self):
        runs = [_run("a", "neutral"), _run("b", "skipped"), _run("c", "success")]
        s = ci_feedback.summarize_check_runs(runs)
        assert s["failures"] == []
        assert s["passed"] == 3

    def test_commit_status_fallback_when_no_check_runs(self):
        statuses = [
            {"context": "ci/legacy", "state": "failure",
             "target_url": "https://ci.example/old", "description": "red"},
            {"context": "ci/other", "state": "success"},
            {"context": "ci/wip", "state": "pending"},
        ]
        s = ci_feedback.summarize_check_runs([], statuses)
        assert s["total"] == 3
        assert [f["name"] for f in s["failures"]] == ["ci/legacy"]
        assert s["failures"][0]["conclusion"] == "failure"
        assert [p["name"] for p in s["pending"]] == ["ci/wip"]
        assert s["passed"] == 1

    def test_empty_input(self):
        s = ci_feedback.summarize_check_runs(None, None)
        assert s == {"failures": [], "pending": [], "passed": 0, "total": 0}

    def test_summary_clipped_and_failures_capped(self):
        runs = [_run(f"check-{i}", "failure", summary="x" * 500) for i in range(15)]
        s = ci_feedback.summarize_check_runs(runs)
        assert len(s["failures"]) == ci_feedback.MAX_CHECKS
        assert len(s["failures"][0]["summary"]) <= ci_feedback.MAX_SUMMARY_CHARS


class TestFormatChecksComment:
    def test_failure_comment_has_marker_and_lines(self):
        s = ci_feedback.summarize_check_runs([_run("unit-tests", "failure")])
        text = ci_feedback.format_checks_comment(s, SHA, "acme/widgets")
        assert ci_feedback.checks_marker(SHA) in text
        assert "unit-tests" in text
        assert "failure" in text
        assert "https://ci.example/1" in text
        assert "/checks" in text

    def test_all_green_comment(self):
        s = ci_feedback.summarize_check_runs([_run("a", "success")])
        text = ci_feedback.format_checks_comment(s, SHA)
        assert "passing" in text.lower()
        assert "failed" not in text.lower()

    def test_no_checks_comment(self):
        text = ci_feedback.format_checks_comment(
            ci_feedback.summarize_check_runs([], []), SHA)
        assert "No check runs" in text


class TestSuggestLabels:
    def test_title_keywords(self):
        labels = label_suggester.suggest_labels(title="Fix login regression")
        assert "bug" in labels

    def test_feature_keyword(self):
        labels = label_suggester.suggest_labels(title="feat: add export endpoint")
        assert "feature" in labels

    def test_path_rules(self):
        labels = label_suggester.suggest_labels(
            file_paths=["docs/guide.md", "src/api/users.py", "web/App.tsx",
                        "tests/test_users.py", "package.json"])
        for expected in ("documentation", "backend", "frontend", "tests",
                         "dependencies"):
            assert expected in labels

    def test_migrations_and_infra(self):
        labels = label_suggester.suggest_labels(
            file_paths=["migrations/001_init.sql", "deploy/k8s/app.yaml"])
        assert "database" in labels
        assert "infrastructure" in labels

    def test_no_match_returns_empty(self):
        # "chore" maps to dependencies via keyword rule; use a truly neutral input
        assert label_suggester.suggest_labels(title="", body="", file_paths=[]) == []
        assert label_suggester.suggest_labels(
            title="tidy up", file_paths=["src/lib/utils.xyz"]) == []
        # a lone .py file does map to backend via the extension rule
        assert label_suggester.suggest_labels(
            file_paths=["src/lib/utils.py"]) == ["backend"]

    def test_cap_at_max_labels(self):
        labels = label_suggester.suggest_labels(
            title="fix bug add feature security performance refactor",
            file_paths=[f"src/api/f{i}.py" for i in range(10)])
        assert len(labels) <= label_suggester.MAX_LABELS

    def test_dedup_preserves_order(self):
        labels = label_suggester.suggest_labels(
            title="fix bug", file_paths=["docs/a.md", "README.md"])
        assert labels.count("bug") == 1
        assert labels.count("documentation") == 1

    def test_format_comment(self):
        text = label_suggester.format_labels_comment(["bug", "tests"])
        assert "`bug`" in text and "`tests`" in text
        assert "does not modify" in text
        empty = label_suggester.format_labels_comment([])
        assert "No confident" in empty


def _cmd_body(text: str, *, user_type: str = "User", login: str = "alice",
              title: str = "Fix the thing") -> dict:
    return {
        "action": "created",
        "comment": {
            "id": 99,
            "body": text,
            "user": {"login": login, "type": user_type},
            "author_association": "NONE",
            "pull_request_url": PR_URL,
        },
        "issue": {"number": 7, "title": title,
                  "pull_request": {"url": PR_URL}},
        "pull_request": {"url": PR_URL, "number": 7},
        "repository": {"full_name": SLUG},
        "sender": {"login": login, "type": user_type},
    }


class _FakeProvider:
    def __init__(self, *, sha=SHA, check_runs=None, statuses=None,
                 check_exc=None, comments=None, files=None, title="",
                 body="", commits="", diff_exc=None):
        self.sha = sha
        self.check_runs = check_runs if check_runs is not None else []
        self.statuses = statuses or []
        self.check_exc = check_exc
        self.comments = comments or []
        self.files = files or []
        self.title = title
        self.body = body
        self.commits = commits
        self.diff_exc = diff_exc
        self.published = []
        self.pr = SimpleNamespace(title=title, body=body, head=SimpleNamespace(sha=sha))

    def get_pr_head_sha(self):
        return self.sha

    def get_issue_comments(self):
        return self.comments

    def get_pr_check_runs(self):
        if self.check_exc:
            raise self.check_exc
        return {"check_runs": self.check_runs, "statuses": self.statuses}

    def publish_comment(self, text, **kwargs):
        self.published.append(text)

    def get_diff_files(self):
        if self.diff_exc:
            raise self.diff_exc
        return self.files

    def get_pr_file_paths(self):
        return []

    def get_commit_messages(self):
        return self.commits


class TestInfoCommandInterception:
    def test_non_command_returns_none(self):
        provider = _FakeProvider()
        body = _cmd_body("/review")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is None
        assert provider.published == []

    def test_similar_prefix_is_not_a_command(self):
        provider = _FakeProvider()
        for text in ("/checkboxes", "/labelsfoo", "/checklist"):
            body = _cmd_body(text)
            assert github_app._handle_info_command(
                body, PR_URL, body["comment"]["body"], provider) is None

    def test_checks_posts_failure_summary(self):
        provider = _FakeProvider(
            check_runs=[_run("unit-tests", "failure"),
                        _run("lint", "success")])
        body = _cmd_body("/checks")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert len(provider.published) == 1
        text = provider.published[0]
        assert ci_feedback.checks_marker(SHA) in text
        assert "unit-tests" in text
        assert "passing" in text  # one green check reported alongside

    def test_checks_all_green(self):
        provider = _FakeProvider(check_runs=[_run("a", "success")])
        body = _cmd_body("/CHECKS")  # case-insensitive
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert "passing" in provider.published[0].lower()

    def test_checks_dedup_same_sha(self):
        existing = f"old summary\n{ci_feedback.checks_marker(SHA)}"
        provider = _FakeProvider(
            comments=[{"body": existing}],
            check_runs=[_run("x", "failure")])
        body = _cmd_body("/checks")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert provider.published == []

    def test_checks_dedup_error_marker(self):
        existing = ci_feedback.format_checks_error_comment(SHA)
        provider = _FakeProvider(comments=[{"body": existing}])
        body = _cmd_body("/checks")
        github_app._handle_info_command(body, PR_URL, body["comment"]["body"], provider)
        assert provider.published == []

    def test_checks_fetch_failure_posts_error_comment(self):
        provider = _FakeProvider(check_exc=RuntimeError("403 forbidden"))
        body = _cmd_body("/checks")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert len(provider.published) == 1
        assert ci_feedback.checks_error_marker(SHA) in provider.published[0]
        assert "Could not fetch" in provider.published[0]

    def test_checks_no_sha_is_silent(self):
        provider = _FakeProvider(sha="")
        provider.pr.head.sha = ""
        body = _cmd_body("/checks")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert provider.published == []

    def test_checks_bot_authored_ignored(self):
        provider = _FakeProvider(check_runs=[_run("x", "failure")])
        body = _cmd_body("/checks", user_type="Bot", login="depbot[bot]")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert provider.published == []

    def test_labels_posts_suggestions(self):
        provider = _FakeProvider(
            files=[SimpleNamespace(filename="src/api/users.py"),
                   SimpleNamespace(filename="web/App.tsx")],
            title="Fix login bug")
        body = _cmd_body("/labels")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert len(provider.published) == 1
        text = provider.published[0]
        assert "Suggested labels" in text
        assert "`bug`" in text
        assert "`backend`" in text or "`frontend`" in text

    def test_labels_empty_result_still_comments(self):
        provider = _FakeProvider(files=[], title="")
        body = _cmd_body("/labels")
        body["issue"]["title"] = ""
        github_app._handle_info_command(body, PR_URL, body["comment"]["body"], provider)
        assert len(provider.published) == 1
        assert "No confident" in provider.published[0]

    def test_labels_diff_failure_falls_back_to_paths(self):
        provider = _FakeProvider(
            diff_exc=RuntimeError("boom"), files=[])
        # get_pr_file_paths returns [] too; title keyword still yields a label
        body = _cmd_body("/labels", title="fix crash on startup")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert "`bug`" in provider.published[0]

    def test_labels_bot_authored_ignored(self):
        provider = _FakeProvider()
        body = _cmd_body("/labels", user_type="Bot", login="bot")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
        assert provider.published == []

    def test_provider_publish_failure_is_fail_open(self):
        class _Boom(_FakeProvider):
            def publish_comment(self, text, **kwargs):
                raise RuntimeError("publish failed")
        provider = _Boom(check_runs=[_run("x", "failure")])
        body = _cmd_body("/checks")
        assert github_app._handle_info_command(
            body, PR_URL, body["comment"]["body"], provider) is True
