"""Tests for eval alert dedup (evals/alert.py) and the infra-failure guard
in evals/runner.py that suppresses quality alerts when no judge score was
produced."""

import json
from pathlib import Path

import pytest
import requests

from evals import alert, runner


# --- _has_judge_signal -------------------------------------------------------

class TestHasJudgeSignal:
    def test_error_only_scores_have_no_signal(self):
        results = [
            {"case_id": "A", "verdict": "FAIL",
             "scores": {"error": "judge down"}, "judge_usage": None},
            {"case_id": "B", "verdict": "FAIL",
             "scores": {"error": "cli exit 1", "stderr_tail": "..."}},
        ]
        assert runner._has_judge_signal(results) is False

    def test_real_judge_score_is_signal(self):
        results = [
            {"case_id": "A", "verdict": "FAIL",
             "scores": {"overall": 0.0, "verdict": "FAIL", "accuracy": 0.0},
             "judge_usage": {"total_tokens": 10}},
        ]
        assert runner._has_judge_signal(results) is True

    def test_clean_skipped_cases_are_neutral(self):
        results = [
            {"case_id": "C", "verdict": "PASS",
             "scores": {"judge": "skipped_clean", "overall": 5.0}},
        ]
        assert runner._has_judge_signal(results) is False

    def test_mixed_error_and_scored(self):
        results = [
            {"case_id": "A", "verdict": "FAIL", "scores": {"error": "boom"}},
            {"case_id": "B", "verdict": "PASS",
             "scores": {"overall": 4.5, "verdict": "PASS"}},
        ]
        assert runner._has_judge_signal(results) is True

    def test_empty_and_malformed(self):
        assert runner._has_judge_signal([]) is False
        assert runner._has_judge_signal([{}, {"scores": None}, "junk"]) is False


# --- run_all alert gating ----------------------------------------------------

def _write_corpus(path: Path) -> Path:
    path.write_text(
        json.dumps({"cases": [{
            "id": "BUG-1",
            "severity": "P1",
            "bug_class": "sqli",
            "ground_truth": "P1 SQL injection; expected finding",
            "diff": "diff --git a/x.py b/x.py\n",
        }]}),
        encoding="utf-8",
    )
    return path


def _pipeline_ok():
    return {
        "review_output": "review text",
        "structured": {"review": {"key_issues_to_review": []}},
        "stdout_markdown": "",
        "stderr_tail": "",
        "duration": 0.1,
        "error": None,
        "model": "m/x",
        "cost_usd": None,
    }


@pytest.fixture
def alert_spy(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        runner, "comment_or_create_issue",
        lambda title, body, dry_run=False: calls.append((title, body)) or "ok",
    )
    monkeypatch.setattr(runner, "HISTORY_DIR", tmp_path / "history")
    return calls


class TestRunAllInfraGuard:
    def test_infra_failure_skips_alert_and_flags_summary(
            self, alert_spy, monkeypatch, tmp_path):
        corpus = _write_corpus(tmp_path / "infra_corpus.json")

        def broken_pipeline(case, work_dir, model=None):
            return {
                "review_output": "", "structured": None,
                "stdout_markdown": "", "stderr_tail": "llm unreachable",
                "duration": 0.2, "error": "cli exit 1",
                "model": None, "cost_usd": None,
            }

        monkeypatch.setattr(runner, "_run_pipeline_review", broken_pipeline)
        summary = runner.run_all(corpus_path=corpus)

        assert summary["violations"]  # thresholds still violated
        assert summary["infra_failure"] is True
        assert alert_spy == []  # no quality alert created

        # history file records the flag
        hist = list((tmp_path / "history").glob("eval-*.json"))
        assert len(hist) == 1
        saved = json.loads(hist[0].read_text(encoding="utf-8"))
        assert saved["infra_failure"] is True

    def test_judge_failure_also_counts_as_infra(
            self, alert_spy, monkeypatch, tmp_path):
        corpus = _write_corpus(tmp_path / "judgefail_corpus.json")
        monkeypatch.setattr(runner, "_run_pipeline_review",
                            lambda case, work_dir, model=None: _pipeline_ok())

        def boom(gt, ro):
            raise RuntimeError("judge LLM unreachable")

        monkeypatch.setattr(runner, "_judge_with_cache", boom)
        summary = runner.run_all(corpus_path=corpus)

        assert summary["infra_failure"] is True
        assert alert_spy == []

    def test_real_scores_trigger_dedup_alert(
            self, alert_spy, monkeypatch, tmp_path):
        corpus = _write_corpus(tmp_path / "real_corpus.json")
        monkeypatch.setattr(runner, "_run_pipeline_review",
                            lambda case, work_dir, model=None: _pipeline_ok())
        monkeypatch.setattr(
            runner, "_judge_with_cache",
            lambda gt, ro: {"verdict": "FAIL", "overall": 0.5,
                            "accuracy": 0.0, "actionability": 0.0,
                            "hallucination_penalty": 5.0},
        )
        summary = runner.run_all(corpus_path=corpus)

        assert summary["infra_failure"] is False
        assert summary["violations"]
        assert len(alert_spy) == 1
        assert alert_spy[0][0].startswith("[AI-Review Eval]")

    def test_no_violations_no_alert_no_flag(
            self, alert_spy, monkeypatch, tmp_path):
        corpus = _write_corpus(tmp_path / "clean_corpus.json")
        monkeypatch.setattr(runner, "_run_pipeline_review",
                            lambda case, work_dir, model=None: _pipeline_ok())
        monkeypatch.setattr(
            runner, "_judge_with_cache",
            lambda gt, ro: {"verdict": "PASS", "overall": 5.0,
                            "accuracy": 5.0, "actionability": 5.0,
                            "hallucination_penalty": 5.0},
        )
        summary = runner.run_all(corpus_path=corpus)
        assert summary["violations"] == []
        assert summary["infra_failure"] is False
        assert alert_spy == []


# --- comment_or_create_issue dedup ------------------------------------------

class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else []

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


@pytest.fixture
def gh_mock(monkeypatch):
    """Fake GitHub REST: records (method, url, json) calls; `get_payload` and
    `get_exc` control the issues-search response."""
    state = {"calls": [], "get_payload": [], "get_exc": None}

    def fake_get(url, headers=None, params=None, timeout=None):
        state["calls"].append(("GET", url, params))
        if state["get_exc"] is not None:
            raise state["get_exc"]
        return _Resp(200, state["get_payload"])

    def fake_post(url, headers=None, json=None, timeout=None):
        state["calls"].append(("POST", url, json))
        if url.endswith("/comments"):
            return _Resp(201, {"id": 1})
        return _Resp(201, {"number": 99, "html_url": "https://example/99"})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(alert, "_load_token", lambda: "fake-token")
    return state


def _posts(state):
    return [c for c in state["calls"] if c[0] == "POST"]


class TestCommentOrCreateIssue:
    def test_existing_alert_issue_gets_comment(self, gh_mock):
        gh_mock["get_payload"] = [
            {"number": 21, "title": "[AI-Review Eval] old alert",
             "pull_request": {}},  # PRs must be ignored
            {"number": 24, "title": "[AI-Review Eval] newest alert"},
            {"number": 30, "title": "unrelated issue"},
        ]
        result = alert.comment_or_create_issue("[AI-Review Eval] new", "body")

        posts = _posts(gh_mock)
        assert len(posts) == 1
        assert posts[0][1].endswith("/issues/24/comments")
        assert posts[0][2]["body"].startswith("Re-alert:")
        assert "body" in posts[0][2]["body"]
        assert "24" in result

    def test_no_existing_issue_creates_new(self, gh_mock):
        gh_mock["get_payload"] = [{"number": 5, "title": "other"}]
        result = alert.comment_or_create_issue("[AI-Review Eval] x", "body")

        posts = _posts(gh_mock)
        assert len(posts) == 1
        assert posts[0][1].endswith("/issues")
        assert posts[0][2]["title"] == "[AI-Review Eval] x"
        assert "99" in result

    def test_search_failure_falls_back_to_create(self, gh_mock):
        gh_mock["get_exc"] = requests.ConnectionError("api down")
        result = alert.comment_or_create_issue("[AI-Review Eval] x", "body")

        posts = _posts(gh_mock)
        assert len(posts) == 1
        assert posts[0][1].endswith("/issues")
        assert "99" in result

    def test_no_token_skips_search_and_creates(self, gh_mock, monkeypatch):
        monkeypatch.setattr(alert, "_load_token", lambda: None)
        created = []
        monkeypatch.setattr(
            alert, "create_github_issue",
            lambda title, body, labels=None, dry_run=False:
                created.append(title) or "created",
        )
        result = alert.comment_or_create_issue("[AI-Review Eval] x", "body")
        assert gh_mock["calls"] == []  # no REST search without token
        assert created == ["[AI-Review Eval] x"]
        assert result == "created"

    def test_dry_run_makes_no_api_calls(self, gh_mock):
        result = alert.comment_or_create_issue("[AI-Review Eval] x", "body",
                                               dry_run=True)
        assert gh_mock["calls"] == []
        assert "DRY-RUN" in result
