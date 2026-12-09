"""Unit tests for pr_agent.algo.review_run_store (P0-1 structured run store
and P0-6 failure-alert state).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/review_run_store_test.py -v
"""
import json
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


# --- findings detail payload -------------------------------------------------


def test_finding_details_serialized_and_round_tripped(memory_dir):
    issues = [
        {"issue_header": "[P1] race condition in cache",
         "issue_content": "two writers can interleave",
         "relevant_file": "src/cache.py", "start_line": 42, "end_line": 45},
        {"issue_header": "style nit", "issue_content": "typo in comment",
         "relevant_file": "src/ui.py", "start_line": 7},
    ]
    details = rrs.summarize_finding_details(issues)
    assert len(details) == 2
    first = details[0]
    assert first["severity"] == "P1"
    assert first["file"] == "src/cache.py"
    assert first["line"] == 42
    assert first["title"] == "[P1] race condition in cache"
    assert first["finding_id"]

    rrs.record_review_run(
        "o/r", 3, command="review", outcome="success",
        findings=rrs.summarize_findings(issues),
        finding_details=details,
    )
    run = _records(memory_dir)[0]
    assert run["findings"] == details
    assert run["findings_count"] == 2


def test_finding_details_state_finding_shape(memory_dir):
    # Persisted finding-state records carry body/path/line_start/finding_id.
    issues = [{
        "finding_id": "abc123def456",
        "path": "src/auth.py",
        "body": "**[P0] data loss on truncate**\n\ndrops the users table",
        "line_start": 10, "line_end": 12,
    }]
    details = rrs.summarize_finding_details(issues)
    assert details == [{
        "severity": "P0",
        "file": "src/auth.py",
        "line": 10,
        "title": "[P0] data loss on truncate",
        "finding_id": "abc123def456",
        "content": "**[P0] data loss on truncate** drops the users table",
        "end_line": 12,
    }]


def test_finding_details_capped_and_tolerates_malformed():
    issues = [
        {"issue_header": f"[P2] issue {i}", "issue_content": "body",
         "relevant_file": f"f{i}.py"}
        for i in range(30)
    ]
    issues += ["not-a-dict", {"unrelated": "x"}, None]
    details = rrs.summarize_finding_details(issues)
    assert len(details) == rrs.MAX_FINDING_ITEMS == 20
    assert details[0]["title"] == "[P2] issue 0"
    # Titles are truncated to the documented bound.
    long_issue = [{"issue_header": "x" * 500, "issue_content": "y",
                   "relevant_file": "big.py"}]
    assert len(rrs.summarize_finding_details(long_issue)[0]["title"]) <= 140


def test_record_finding_details_coerced_and_capped(memory_dir, monkeypatch):
    monkeypatch.setattr(rrs, "MAX_FINDING_ITEMS", 3)
    details = ([{"severity": "P2", "title": "t0"}, "junk"]
               + [{"severity": "P2", "title": f"t{i}"} for i in range(1, 10)])
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success", finding_details=details,
    )
    # The cap slices before filtering, so the in-cap "junk" entry is dropped
    # and only the two well-formed dicts survive.
    assert [f["title"] for f in record["findings"]] == ["t0", "t1"]
    run = _records(memory_dir)[0]
    assert [f["title"] for f in run["findings"]] == ["t0", "t1"]


def test_finding_details_rich_fields(memory_dir):
    issues = [{
        "issue_header": "[P1] race in cache",
        "issue_content": "line one\n\n  line   two  ",
        "relevant_file": "src/cache.py",
        "start_line": 10, "end_line": 14,
        "reasoning": "two writers can interleave\nunder load",
        "confidence": 0.85,
        "suggestion": "use a lock around the swap",
    }]
    details = rrs.summarize_finding_details(issues)
    item = details[0]
    assert item["content"] == "line one line two"
    assert item["reasoning"] == "two writers can interleave under load"
    assert item["confidence"] == 0.85
    assert item["end_line"] == 14
    assert item["suggestion"] == "use a lock around the swap"

    rrs.record_review_run(
        "o/r", 4, command="review", outcome="success",
        finding_details=details,
    )
    run = _records(memory_dir)[0]
    assert run["findings"][0]["content"] == "line one line two"


def test_finding_details_field_caps_and_confidence_edges():
    issues = [{
        "issue_header": "[P2] big",
        "issue_content": "c" * 2000,
        "relevant_file": "big.py",
        "reasoning": "r" * 1000,
        "confidence": "95%",
        "improvement": "i" * 2000,
    }, {
        "issue_header": "[P2] bad conf",
        "issue_content": "body",
        "relevant_file": "x.py",
        "confidence": 1.7,
    }, {
        "issue_header": "[P2] nan conf",
        "issue_content": "body",
        "relevant_file": "y.py",
        "confidence": "not-a-number",
    }]
    details = rrs.summarize_finding_details(issues)
    first = details[0]
    assert len(first["content"]) == rrs.MAX_FINDING_CONTENT_CHARS == 600
    assert len(first["reasoning"]) == rrs.MAX_FINDING_REASONING_CHARS == 400
    assert len(first["suggestion"]) == rrs.MAX_FINDING_SUGGESTION_CHARS == 800
    assert first["confidence"] == 0.95
    # Out-of-range / unparseable confidence is omitted, never guessed.
    assert "confidence" not in details[1]
    assert "confidence" not in details[2]


def test_finding_details_max_size_run_sheds_gracefully(memory_dir):
    # Worst-case findings (all optional fields at their caps) x 20 items:
    # the 32KB line cap sheds tail findings rather than dropping the record.
    issues = [{
        "issue_header": f"[P1] issue {i} " + "h" * 120,
        "issue_content": "c" * 5000,
        "relevant_file": f"src/f{i}.py",
        "start_line": i, "end_line": i + 3,
        "reasoning": "r" * 2000,
        "confidence": 0.9,
        "suggestion": "s" * 3000,
    } for i in range(20)]
    details = rrs.summarize_finding_details(issues)
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        findings=rrs.summarize_findings(issues), finding_details=details,
    )
    assert record is not None
    assert rrs._record_line_size(record) <= rrs.MAX_RUN_LINE_BYTES
    run = _records(memory_dir)[0]
    assert isinstance(run["findings"], list)
    # The record itself survives even when findings were shed.
    assert run["findings_count"] == 20


def test_non_review_run_has_empty_findings(memory_dir):
    rrs.record_review_run("o/r", 5, command="ask", outcome="success")
    run = _records(memory_dir)[0]
    assert run["findings"] == []
    assert run["findings_count"] == 0


def test_run_line_size_bound_sheds_findings(memory_dir, monkeypatch):
    monkeypatch.setattr(rrs, "MAX_RUN_LINE_BYTES", 2048)
    big = [{"severity": "P1", "file": "f.py", "line": 1,
            "title": "t" * 500, "finding_id": "x" * 100} for _ in range(20)]
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success", finding_details=big,
    )
    assert record is not None
    assert rrs._record_line_size(record) <= 2048
    run = _records(memory_dir)[0]
    raw = (memory_dir / rrs.RUNS_FILENAME).read_text(encoding="utf-8").strip()
    assert len(raw.encode("utf-8")) <= 2048
    # Some findings may survive; the record itself is never dropped.
    assert isinstance(run["findings"], list)


def test_run_line_size_bound_with_empty_findings(memory_dir, monkeypatch):
    monkeypatch.setattr(rrs, "MAX_RUN_LINE_BYTES", 1024)
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        model="m" * 5000, head_sha="s" * 5000,
    )
    assert record is not None
    assert rrs._record_line_size(record) <= 1024
    run = _records(memory_dir)[0]
    assert len(run["model"]) <= 200
    assert len(run["head_sha"]) <= 200


# --- merge-readiness score + enrichment fields --------------------------------


def test_compute_review_score_empty_is_perfect():
    assert rrs.compute_review_score(None) == 5.0
    assert rrs.compute_review_score([]) == 5.0
    # Entries without header/content are skipped like the counters skip them.
    assert rrs.compute_review_score(["junk", {"unrelated": "x"}]) == 5.0


def test_compute_review_score_severity_and_confidence_weights():
    # One P0 at confidence 1.0: 5 - 1.5 * (0.5 + 0.5*1.0) = 3.5
    issues = [{"issue_header": "[P0] data loss", "issue_content": "drops table",
               "confidence": 1.0}]
    assert rrs.compute_review_score(issues) == 3.5
    # Same finding at confidence 0.0 halves the penalty:
    # 5 - 1.5 * 0.5 = 4.2 (4.25 rounds to 4.2 under banker's rounding)
    issues[0]["confidence"] = 0.0
    assert rrs.compute_review_score(issues) == 4.2
    # Missing confidence defaults to 0.75: 5 - 1.5 * 0.875 = 3.7
    del issues[0]["confidence"]
    assert rrs.compute_review_score(issues) == 3.7


def test_compute_review_score_clamps_at_zero():
    issues = [{"issue_header": f"[P0] critical {i}", "issue_content": "boom",
               "confidence": 1.0} for i in range(10)]
    assert rrs.compute_review_score(issues) == 0.0
    # A single low-severity finding stays near the top.
    p3 = [{"issue_header": "[P3] nit", "issue_content": "typo"}]
    assert rrs.compute_review_score(p3) == round(5 - 0.1 * 0.875, 1) == 4.9


def test_score_verdict_bands():
    assert rrs.score_verdict(None) is None
    assert rrs.score_verdict("x") is None
    assert rrs.score_verdict(6.0) is None
    assert rrs.score_verdict(0.0) == "request_changes"
    assert rrs.score_verdict(1.4) == "request_changes"
    assert rrs.score_verdict(4.9, p0_count=1) == "request_changes"
    assert rrs.score_verdict(2.9) == "changes_suggested"
    assert rrs.score_verdict(3.0) == "approve_comments"
    assert rrs.score_verdict(4.2) == "approve_comments"
    assert rrs.score_verdict(4.3) == "approve"


def test_record_stores_score_author_and_triage(memory_dir):
    triage = {"count": 2, "items": [
        {"severity": "warning", "file": "a.py", "title": "unused import"},
        {"severity": "error", "file": "b.py", "title": "syntax"},
    ]}
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        score=4.25, author="octocat", triage=triage,
    )
    assert record["score"] == 4.2 or record["score"] == 4.3  # rounded 1dp
    assert record["author"] == "octocat"
    assert record["triage"] == triage
    run = _records(memory_dir)[0]
    assert run["score"] == record["score"]
    assert run["author"] == "octocat"
    assert run["triage"]["count"] == 2


def test_record_omits_empty_enrichment(memory_dir):
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        score=None, author="  ", triage=None,
    )
    assert "score" not in record
    assert "author" not in record
    assert "triage" not in record
    run = _records(memory_dir)[0]
    assert "score" not in run and "author" not in run and "triage" not in run


def test_record_stores_outdated_metric(memory_dir):
    outdated = {"rate": 0.5, "resolved": 2, "total": 4}
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success", outdated=outdated,
    )
    assert record["outdated"] == outdated
    run = _records(memory_dir)[0]
    assert run["outdated"]["rate"] == 0.5
    assert run["outdated"]["resolved"] == 2
    assert run["outdated"]["total"] == 4


def test_record_omits_outdated_when_absent(memory_dir):
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
    )
    assert "outdated" not in record
    run = _records(memory_dir)[0]
    assert "outdated" not in run


def test_record_stores_token_usage(memory_dir):
    token_usage = {
        "prompt_tokens": 1200, "completion_tokens": 300,
        "cache_read_tokens": 800, "cache_creation_tokens": 50,
        "total_tokens": 1500, "cost_usd": 0.0123456,
    }
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        token_usage=token_usage,
    )
    assert record["prompt_tokens"] == 1200
    assert record["completion_tokens"] == 300
    assert record["cache_read_tokens"] == 800
    assert record["cache_creation_tokens"] == 50
    assert record["total_tokens"] == 1500
    assert record["cost_usd"] == 0.012346
    run = _records(memory_dir)[0]
    assert run["total_tokens"] == 1500
    assert run["cost_usd"] == 0.012346


def test_record_omits_token_usage_when_absent(memory_dir):
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
    )
    for key in rrs.TOKEN_USAGE_INT_FIELDS + ("cost_usd",):
        assert key not in record
    run = _records(memory_dir)[0]
    for key in rrs.TOKEN_USAGE_INT_FIELDS + ("cost_usd",):
        assert key not in run
    # An empty dict records nothing either.
    record = rrs.record_review_run(
        "o/r", 2, command="review", outcome="success", token_usage={},
    )
    assert "prompt_tokens" not in record


def test_record_token_usage_skips_uncoercible_values(memory_dir):
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        token_usage={"prompt_tokens": "oops", "total_tokens": "42",
                     "cache_read_tokens": True, "cost_usd": "bad"},
    )
    assert "prompt_tokens" not in record
    assert record["total_tokens"] == 42
    assert "cache_read_tokens" not in record
    assert "cost_usd" not in record


def test_record_stores_stage_tokens(memory_dir):
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success",
        token_usage={
            "prompt_tokens": 13, "completion_tokens": 7, "total_tokens": 20,
            "stage_tokens": {
                "review": {"calls": 1, "prompt_tokens": 10,
                           "completion_tokens": 5, "total_tokens": 15},
                "verify": {"calls": 2, "prompt_tokens": 3,
                           "completion_tokens": 2, "total_tokens": 5,
                           "unexpected": "dropped"},
            },
        },
    )
    assert record["stage_tokens"]["review"]["total_tokens"] == 15
    assert record["stage_tokens"]["review"]["calls"] == 1
    assert "unexpected" not in record["stage_tokens"]["verify"]
    run = _records(memory_dir)[0]
    assert run["stage_tokens"]["verify"]["prompt_tokens"] == 3
    # Old records without the key still parse and simply lack it.
    rrs.record_review_run("o/r", 2, command="review", outcome="success")
    runs = _records(memory_dir)
    assert "stage_tokens" not in runs[1]


def test_record_omits_stage_tokens_when_absent_or_malformed(memory_dir):
    for bad in (None, {}, "nope", {"s": "not-a-dict"}, {"s": {}}):
        record = rrs.record_review_run(
            "o/r", 1, command="review", outcome="success",
            token_usage={"prompt_tokens": 1, "stage_tokens": bad},
        )
        assert "stage_tokens" not in record, bad


def test_record_score_clamped_on_store(memory_dir):
    record = rrs.record_review_run(
        "o/r", 1, command="review", outcome="success", score=99.0,
    )
    assert record["score"] == 5.0
    record = rrs.record_review_run(
        "o/r", 2, command="review", outcome="success", score=-3,
    )
    assert record["score"] == 0.0


def test_summarize_static_triage_compact_shape():
    class _F:
        def __init__(self, severity, path, message):
            self.severity, self.path, self.message = severity, path, message

    class _R:
        enabled = True
        findings = [_F("warning", "a.py", "unused import " * 30),
                    _F("error", "b.py", "syntax error")]

    out = rrs.summarize_static_triage(_R())
    assert out["count"] == 2
    assert out["items"][0]["severity"] == "warning"
    assert out["items"][0]["file"] == "a.py"
    assert len(out["items"][0]["title"]) <= rrs.TRIAGE_TITLE_CHARS
    # Disabled / absent results yield None so the field is omitted.
    assert rrs.summarize_static_triage(None) is None
    _R.enabled = False
    assert rrs.summarize_static_triage(_R()) is None
    _R.enabled = True
    _R.findings = [_F("info", "c.py", "x")] * 15
    out = rrs.summarize_static_triage(_R())
    assert out["count"] == 15 and len(out["items"]) == rrs.TRIAGE_MAX_ITEMS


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


# --- PR closure records + latest_run_for_pr ----------------------------------


def test_record_pr_closure_merged_shape(memory_dir):
    record = rrs.record_pr_closure("o/r", 11, merged=True)
    assert record is not None
    assert record["command"] == rrs.PR_CLOSE_COMMAND == "__close__"
    assert record["outcome"] == "merged"
    assert record["trigger"] == "webhook"
    run = _records(memory_dir)[0]
    assert run["command"] == "__close__"
    assert run["outcome"] == "merged"
    assert run["findings"] == []
    assert run["findings_count"] == 0


def test_record_pr_closure_unmerged_and_never_raises(tmp_path):
    record = rrs.record_pr_closure("o/r", "7", merged=False,
                                   path=tmp_path / "runs.jsonl")
    assert record["outcome"] == "closed"
    # Unwritable path must not raise (record_review_run already swallows).
    blocker = tmp_path / "blocked"
    blocker.mkdir()
    assert rrs.record_pr_closure("o/r", 1, merged=True, path=blocker) is None


def test_closure_does_not_touch_failure_streak(memory_dir):
    rrs.record_pr_closure("o/r", 3, merged=True)
    status = rrs.alert_status("o/r", 3)
    assert status["consecutive_failures"] == 0


def test_latest_run_for_pr_newest_match(memory_dir):
    rrs.record_review_run("o/r", 5, command="review", outcome="failure")
    rrs.record_review_run("o/r", 5, command="review", outcome="success",
                          findings={"findings_count": 2})
    rrs.record_review_run("o/r", 6, command="review", outcome="success")
    rrs.record_review_run("other/r", 5, command="review", outcome="success")
    hit = rrs.latest_run_for_pr("o/r", 5)
    assert hit is not None
    assert hit["outcome"] == "success"
    assert hit["findings_count"] == 2
    # pr stored as int matches a str query and vice versa
    assert rrs.latest_run_for_pr("O/R", "5")["pr"] == 5


def test_latest_run_for_pr_filters(memory_dir):
    rrs.record_review_run("o/r", 5, command="review", outcome="success")
    rrs.record_review_run("o/r", 5, command="ask", outcome="success")
    rrs.record_review_run("o/r", 5, command="review", outcome="failure")
    # Newest overall is the failure; outcome=success skips it.
    hit = rrs.latest_run_for_pr("o/r", 5, outcome="success")
    assert hit["command"] == "ask"  # newest success regardless of command
    hit = rrs.latest_run_for_pr(
        "o/r", 5, outcome="success", commands=["review", "auto_review"])
    assert hit["command"] == "review"
    # Command filter excludes everything -> None
    assert rrs.latest_run_for_pr("o/r", 5, commands=["describe"]) is None


def test_latest_run_for_pr_missing_and_empty(memory_dir):
    assert rrs.latest_run_for_pr("o/r", 9) is None
    assert rrs.latest_run_for_pr("", 9) is None
    assert rrs.latest_run_for_pr("o/r", None) is None
    # Missing file entirely
    assert rrs.latest_run_for_pr(
        "o/r", 9, path=memory_dir / "absent.jsonl") is None


# --- failure_alerts.json bounds ------------------------------------------------


def test_alerts_prune_entries_older_than_max_age(memory_dir):
    alerts = memory_dir / rrs.ALERTS_FILENAME
    stale_ts = "2020-01-01T00:00:00+00:00"
    alerts.write_text(json.dumps({
        "old/repo#1": {"consecutive_failures": 5, "last_failure_ts": stale_ts},
        "new/repo#2": {"consecutive_failures": 1,
                       "last_failure_ts": rrs._now_iso()},
    }), encoding="utf-8")
    # Any save rewrites the file through the pruning path.
    rrs._save_alerts(rrs._load_alerts(alerts), alerts)
    data = json.loads(alerts.read_text(encoding="utf-8"))
    assert "old/repo#1" not in data
    assert "new/repo#2" in data


def test_alerts_cap_evicts_stalest_entries(memory_dir, monkeypatch):
    monkeypatch.setattr(rrs, "ALERTS_MAX_ENTRIES", 5)
    monkeypatch.setattr(rrs, "ALERTS_MAX_AGE_S", 100 * 365 * 24 * 3600)
    state = {}
    for i in range(8):
        # Older entries get progressively older timestamps.
        state[f"o/r#{i}"] = {
            "consecutive_failures": 1,
            "last_failure_ts": f"2026-01-0{i + 1}T00:00:00+00:00",
        }
    alerts = memory_dir / rrs.ALERTS_FILENAME
    rrs._save_alerts(state, alerts)
    data = json.loads(alerts.read_text(encoding="utf-8"))
    assert len(data) == 5
    # The three oldest (i=0,1,2) were evicted; newest five survive.
    assert set(data) == {f"o/r#{i}" for i in range(3, 8)}


# --- bounded reverse scan (_iter_lines_reversed / latest_run_for_pr) ----------


def test_iter_lines_reversed_matches_forward(tmp_path, monkeypatch):
    # Tiny chunks force lines to span read boundaries, including a line
    # longer than one chunk and multibyte content.
    monkeypatch.setattr(rrs, "_RUNS_SCAN_CHUNK_BYTES", 32)
    lines = [
        '{"repo": "a/b", "pad": "' + "x" * 200 + '"}',
        '{"repo": "c/d", "uni": "ếễ"}',
        "",
        "not json",
        '{"repo": "e/f"}',
    ]
    path = tmp_path / "runs.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    got = list(rrs._iter_lines_reversed(path))
    want = [l for l in reversed(lines) if l.strip()]
    assert got == want


def test_iter_lines_reversed_no_trailing_newline_and_empty(tmp_path,
                                                            monkeypatch):
    monkeypatch.setattr(rrs, "_RUNS_SCAN_CHUNK_BYTES", 8)
    path = tmp_path / "runs.jsonl"
    path.write_text('{"a": 1}\n{"b": 2}', encoding="utf-8")  # unterminated tail
    assert list(rrs._iter_lines_reversed(path)) == ['{"b": 2}', '{"a": 1}']
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert list(rrs._iter_lines_reversed(empty)) == []
    assert list(rrs._iter_lines_reversed(tmp_path / "absent.jsonl")) == []


def test_latest_run_for_pr_scans_across_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(rrs, "_RUNS_SCAN_CHUNK_BYTES", 64)
    path = tmp_path / "runs.jsonl"
    records = [
        {"repo": "o/r", "pr": i % 3, "command": "review",
         "outcome": "success", "pad": "y" * 120, "ts": str(i)}
        for i in range(30)
    ]
    path.write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    # Newest record with pr == 1 is the largest i with i % 3 == 1.
    expected = max(i for i in range(30) if i % 3 == 1)
    hit = rrs.latest_run_for_pr("o/r", 1, path=path)
    assert hit is not None and hit["ts"] == str(expected)
    # Truncation/rewrite to a smaller file must not leave stale state.
    path.write_text(
        json.dumps({"repo": "o/r", "pr": 9, "command": "review",
                    "outcome": "success"}) + "\n",
        encoding="utf-8")
    assert rrs.latest_run_for_pr("o/r", 1, path=path) is None
    assert rrs.latest_run_for_pr("o/r", 9, path=path)["pr"] == 9


def test_file_line_count(tmp_path):
    path = tmp_path / "runs.jsonl"
    assert rrs._file_line_count(path) == -1  # missing file
    path.write_text("", encoding="utf-8")
    assert rrs._file_line_count(path) == 0
    path.write_text("a\nb\nc\n", encoding="utf-8")
    assert rrs._file_line_count(path) == 3
    path.write_text("a\nb\nc", encoding="utf-8")  # unterminated last line
    assert rrs._file_line_count(path) == 3
