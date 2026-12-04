"""Unit tests for pr_agent.algo.review_run_store (P0-1 structured run store
and P0-6 failure-alert state).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/review_run_store_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import review_run_store as rrs  # noqa: E402


@pytest.fixture()
def memory_dir(tmp_path, monkeypatch):
    """Point repo_memory_root at a temp dir so runs/alerts stay isolated."""
    root = tmp_path / "repo_memory"
    root.mkdir()
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(root))
    return root


def _records(root):
    return list(rrs.iter_runs(root / rrs.RUNS_FILENAME))


def test_record_appends_json_line_with_required_fields(memory_dir):
    record = rrs.record_review_run(
        "owner/repo", 42,
        command="review", level="balanced", trigger="command",
        outcome="success",
        findings={"findings_count": 3, "p1_count": 1, "p2_count": 2},
        duration_s=12.3456, model="gpt-4o", error=None,
    )
    assert record is not None
    runs = _records(memory_dir)
    assert len(runs) == 1
    run = runs[0]
    for key in ("ts", "repo", "pr", "level", "trigger", "outcome",
                "findings_count", "p1_count", "p2_count", "p3_count",
                "duration_s", "model", "error"):
        assert key in run
    assert run["repo"] == "owner/repo"
    assert run["pr"] == 42
    assert run["outcome"] == "success"
    assert run["findings_count"] == 3
    assert run["p1_count"] == 1
    assert run["p2_count"] == 2
    assert run["p3_count"] == 0
    assert run["p0_count"] == 0
    assert run["duration_s"] == 12.346
    assert run["error"] is None
    assert run["ts"].endswith("+00:00")


def test_failure_record_keeps_error(memory_dir):
    rrs.record_review_run(
        "o/r", 7, command="review", outcome="failure",
        error="RuntimeError: model timeout", duration_s=1.0,
    )
    run = _records(memory_dir)[0]
    assert run["outcome"] == "failure"
    assert "model timeout" in run["error"]


def test_iter_runs_tolerates_malformed_lines(memory_dir):
    path = memory_dir / rrs.RUNS_FILENAME
    path.write_text(
        '{"repo": "a/b", "pr": 1}\n'
        "not json at all\n"
        "\n"
        '[1, 2, 3]\n'
        '{"repo": "c/d", "pr": 2, "broken\n'
        '{"repo": "e/f", "pr": 3}\n',
        encoding="utf-8",
    )
    runs = list(rrs.iter_runs(path))
    assert [r["repo"] for r in runs] == ["a/b", "e/f"]


def test_cap_truncates_oldest_half(memory_dir, monkeypatch):
    monkeypatch.setattr(rrs, "MAX_RUN_LINES", 10)
    monkeypatch.setattr(rrs, "_TRUNCATE_KEEP_LINES", 5)
    for i in range(12):
        rrs.record_review_run("o/r", i, command="review", outcome="success")
    runs = _records(memory_dir)
    # The cap fires once the file exceeds MAX_RUN_LINES and keeps the newest
    # half; afterwards appends grow it again, so the final size is bounded by
    # MAX_RUN_LINES and always holds the most recent records.
    assert len(runs) <= 10
    assert [r["pr"] for r in runs] == list(range(12 - len(runs), 12))


def test_store_failure_never_raises(tmp_path):
    # An unwritable path (a directory where the file should be) must not raise.
    blocker = tmp_path / "blocked"
    blocker.mkdir()
    result = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success", path=blocker,
    )
    assert result is None or isinstance(result, dict)


def test_parse_repo_pr():
    assert rrs.parse_repo_pr(
        "https://api.github.com/repos/owner/repo/pulls/123"
    ) == ("owner/repo", 123)
    assert rrs.parse_repo_pr("https://github.com/o/r/pull/5") == ("", None)
    assert rrs.parse_repo_pr("") == ("", None)


def test_summarize_findings_counts_severity(memory_dir):
    issues = [
        {"issue_header": "[P0] data loss on truncate", "issue_content": "drops table"},
        {"issue_header": "[P1] race condition in cache", "issue_content": "overflow risk"},
        {"issue_header": "style nit", "issue_content": "typo in comment"},
        {"issue_header": "[P2] null deref", "issue_content": "crash possible"},
        "not-a-dict",
        {"unrelated": "no severity content at all here ok"},
    ]
    counts = rrs.summarize_findings(issues)
    # "not-a-dict" and the dict with no header/content keys are skipped.
    assert counts["findings_count"] == 4
    assert counts["p0_count"] == 1
    assert counts["p1_count"] == 1
    assert counts["p2_count"] == 1
    assert counts["p3_count"] == 1


# --- P0-6 alert state -------------------------------------------------------


def _fail(root, repo="o/r", pr=9, n=1, command="review", error="boom"):
    for _ in range(n):
        rrs.record_review_run(repo, pr, command=command, outcome="failure",
                              error=error)


def test_alert_status_below_threshold(memory_dir):
    _fail(memory_dir, n=2)
    status = rrs.alert_status("o/r", 9)
    assert status["consecutive_failures"] == 2
    assert status["alert_due"] is False


def test_alert_due_at_threshold_and_throttled_after_post(memory_dir):
    _fail(memory_dir, n=3, error="RuntimeError: quota")
    status = rrs.alert_status("o/r", 9)
    assert status["consecutive_failures"] == 3
    assert status["alert_due"] is True
    assert status["last_error"] == "boom" or "quota" in (status["last_error"] or "")
    rrs.mark_alert_posted("o/r", 9)
    status = rrs.alert_status("o/r", 9)
    assert status["alert_due"] is False
    # A further failure keeps the streak but stays throttled.
    _fail(memory_dir, n=1)
    status = rrs.alert_status("o/r", 9)
    assert status["consecutive_failures"] == 4
    assert status["alert_due"] is False


def test_success_resets_failure_streak(memory_dir):
    _fail(memory_dir, n=3)
    rrs.record_review_run("o/r", 9, command="review", outcome="success")
    status = rrs.alert_status("o/r", 9)
    assert status["consecutive_failures"] == 0
    assert status["alert_due"] is False


def test_non_review_commands_do_not_count(memory_dir):
    for _ in range(5):
        rrs.record_review_run("o/r", 9, command="ask", outcome="failure",
                              error="boom")
    status = rrs.alert_status("o/r", 9)
    assert status["consecutive_failures"] == 0


def test_alert_scoped_per_repo_pr(memory_dir):
    _fail(memory_dir, repo="o/r", pr=1, n=3)
    assert rrs.alert_status("o/r", 2)["consecutive_failures"] == 0
    assert rrs.alert_status("other/repo", 1)["consecutive_failures"] == 0
