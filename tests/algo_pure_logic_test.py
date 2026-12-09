"""Unit tests for pure-logic modules with no I/O:

- pr_agent.algo.ci_feedback      (check-run/status summarization + rendering)
- pr_agent.algo.label_suggester  (deterministic /labels suggestions)
- pr_agent.algo.setting_utils    (bool/list setting coercion)

Run:  PYTHONPATH=<repo-root> python -m pytest tests/algo_pure_logic_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo import ci_feedback as cf  # noqa: E402
from pr_agent.algo import label_suggester as ls  # noqa: E402
from pr_agent.algo import setting_utils as su  # noqa: E402


# ---------------------------------------------------------------------------
# setting_utils
# ---------------------------------------------------------------------------

def test_as_bool_setting_accepts_real_bools_and_01():
    assert su._as_bool_setting(True) is True
    assert su._as_bool_setting(False) is False
    assert su._as_bool_setting(1) is True
    assert su._as_bool_setting(0) is False


def test_as_bool_setting_parses_strings():
    for truthy in ("true", "TRUE", " yes ", "on", "1"):
        assert su._as_bool_setting(truthy) is True
    for falsy in ("false", "no", "off", "0", "  False  "):
        assert su._as_bool_setting(falsy) is False


def test_as_bool_setting_falls_back_on_invalid():
    assert su._as_bool_setting("maybe", default=True) is True
    assert su._as_bool_setting("maybe", default=False) is False
    assert su._as_bool_setting(2) is False          # ints other than 0/1
    assert su._as_bool_setting(None) is False
    assert su._as_bool_setting(["x"]) is False


def test_normalize_setting_list_empty_and_string_modes():
    assert su.normalize_setting_list(None) == []
    assert su.normalize_setting_list("") == []
    assert su.normalize_setting_list("   ") == ["   "]
    # Without split_commas a string stays a single element (no char iteration).
    assert su.normalize_setting_list("a,b,c") == ["a,b,c"]
    assert su.normalize_setting_list(" a, b ,,c ", split_commas=True) == ["a", "b", "c"]


def test_normalize_setting_list_containers_and_scalars():
    assert su.normalize_setting_list(["x", "y"]) == ["x", "y"]
    assert su.normalize_setting_list(("x",)) == ["x"]
    assert su.normalize_setting_list({"only"}) == ["only"]
    assert su.normalize_setting_list(5) == [5]


# ---------------------------------------------------------------------------
# ci_feedback — summarize_check_runs
# ---------------------------------------------------------------------------

def _run(name, status="completed", conclusion=None, url="", summary=""):
    return {"name": name, "status": status, "conclusion": conclusion,
            "details_url": url,
            "output": {"summary": summary} if summary else {}}


def test_summarize_check_runs_classifies_failures_pending_passed():
    runs = [
        _run("tests", conclusion="failure", summary="3 tests failed"),
        _run("lint", conclusion="success"),
        _run("build", status="in_progress"),
        _run("deploy", conclusion="cancelled"),
        "not-a-dict",  # filtered out
    ]
    out = cf.summarize_check_runs(runs)
    assert out["total"] == 4
    assert out["passed"] == 1
    assert [f["name"] for f in out["failures"]] == ["tests", "deploy"]
    assert out["failures"][0]["conclusion"] == "failure"
    assert out["failures"][0]["summary"] == "3 tests failed"
    assert [p["name"] for p in out["pending"]] == ["build"]


def test_summarize_check_runs_empty_and_status_fallback():
    assert cf.summarize_check_runs(None) == {
        "failures": [], "pending": [], "passed": 0, "total": 0}
    # Legacy commit statuses are only used when there are no check runs.
    statuses = [
        {"context": "ci/tests", "state": "failure", "target_url": "http://x"},
        {"context": "ci/lint", "state": "success"},
        {"context": "ci/build", "state": "pending"},
    ]
    out = cf.summarize_check_runs([], statuses)
    assert out["total"] == 3 and out["passed"] == 1
    assert [f["name"] for f in out["failures"]] == ["ci/tests"]
    assert out["failures"][0]["url"] == "http://x"
    assert [p["name"] for p in out["pending"]] == ["ci/build"]
    # Runs take precedence over statuses when both are present.
    both = cf.summarize_check_runs([_run("r", conclusion="success")], statuses)
    assert both["total"] == 1 and both["passed"] == 1


def test_summarize_check_runs_caps_lists_at_max_checks():
    runs = [_run(f"f{i}", conclusion="failure") for i in range(cf.MAX_CHECKS + 3)]
    out = cf.summarize_check_runs(runs)
    assert len(out["failures"]) == cf.MAX_CHECKS
    assert out["total"] == cf.MAX_CHECKS + 3


def test_clip_truncates_and_normalizes_whitespace():
    assert cf._clip("  a\n\nb  ") == "a b"
    clipped = cf._clip("x" * (cf.MAX_SUMMARY_CHARS + 10))
    assert len(clipped) == cf.MAX_SUMMARY_CHARS
    assert clipped.endswith("…")
    assert cf._clip(None) == ""


# ---------------------------------------------------------------------------
# ci_feedback — rendering
# ---------------------------------------------------------------------------

def test_format_checks_comment_empty_and_passing():
    empty = cf.format_checks_comment(
        {"failures": [], "pending": [], "passed": 0, "total": 0}, "abc1234")
    assert "No check runs or commit statuses found" in empty
    assert cf.checks_marker("abc1234") in empty

    passing = cf.format_checks_comment(
        {"failures": [], "pending": [], "passed": 3, "total": 3},
        "abc1234", repo="o/r")
    assert "All 3 checks are passing for `o/r`." in passing


def test_format_checks_comment_lists_failures_and_pending():
    summary = {
        "failures": [{"name": "tests", "conclusion": "failure",
                      "url": "http://ci/1", "summary": "boom"}],
        "pending": [{"name": "build", "conclusion": "", "url": "",
                     "summary": ""}],
        "passed": 2, "total": 4,
    }
    out = cf.format_checks_comment(summary, "deadbeefcafe", repo="o/r")
    assert "1 failed check" in out and "deadbee" in out
    assert "- **tests** — `failure` — http://ci/1" in out
    assert "> boom" in out
    assert "Still running: `build`" in out
    assert "2 checks passing." in out


def test_format_checks_error_comment_uses_error_marker():
    out = cf.format_checks_error_comment("sha999")
    assert cf.checks_error_marker("sha999") in out
    assert "Could not fetch check runs" in out


# ---------------------------------------------------------------------------
# ci_feedback — preMergeChecks
# ---------------------------------------------------------------------------

def test_match_pre_merge_checks_states():
    runs = [{"name": "Unit Tests", "conclusion": "failure",
             "details_url": "http://ci/ut"},
            {"name": "Lint", "conclusion": "success"}]
    statuses = [{"context": "coverage", "state": "error",
                 "target_url": "http://ci/cov"}]
    results = cf.match_pre_merge_checks(
        ["unit tests", "LINT", "coverage", "missing-check"],
        check_runs=runs, statuses=statuses)
    by_name = {r["name"]: r for r in results}
    assert by_name["unit tests"]["state"] == "failing"
    assert by_name["unit tests"]["detail"] == "http://ci/ut"
    assert by_name["LINT"]["state"] == "passing"
    assert by_name["coverage"]["state"] == "failing"
    assert by_name["missing-check"]["state"] == "not reported"


def test_match_pre_merge_checks_skips_blank_names_and_empty_input():
    assert cf.match_pre_merge_checks([], check_runs=[{"name": "x"}]) == []
    assert cf.match_pre_merge_checks(["", "  "], check_runs=[]) == []
    assert cf.match_pre_merge_checks(None) == []


def test_format_pre_merge_block_only_non_passing_and_capped():
    assert cf.format_pre_merge_block(
        [{"name": "a", "state": "passing"},
         {"name": "b", "state": "passing"}]) == ""
    assert cf.format_pre_merge_block(None) == ""
    assert cf.format_pre_merge_block([]) == ""

    results = [
        {"name": "Unit Tests", "state": "failing", "detail": "see http://ci"},
        {"name": "E2E", "state": "not reported", "detail": ""},
        {"name": "Lint", "state": "passing", "detail": ""},
    ]
    block = cf.format_pre_merge_block(results)
    assert block.startswith(cf.PRE_MERGE_BLOCK_HEADER)
    assert "- Unit Tests: failing — see http://ci" in block
    assert "- E2E: not reported" in block
    assert "Lint" not in block

    # Tiny budget still emits a minimal block instead of nothing.
    tiny = cf.format_pre_merge_block(results, max_chars=10)
    assert tiny == cf.PRE_MERGE_BLOCK_HEADER + "\n- …"


# ---------------------------------------------------------------------------
# label_suggester
# ---------------------------------------------------------------------------

def test_suggest_labels_title_keywords_priority():
    labels = ls.suggest_labels(title="Fix crash in auth flow")
    # bug rules come first; auth also implies security.
    assert labels[0] == "bug"
    assert "security" in labels


def test_suggest_labels_keyword_match_is_whole_word():
    # "fixture" contains "fix" but must not match the bug keyword.
    assert ls.suggest_labels(title="Update fixture helpers") == []
    # ...while a real whole-word hit does.
    assert "bug" in ls.suggest_labels(title="fix the null handling")


def test_suggest_labels_path_rules():
    labels = ls.suggest_labels(
        file_paths=["tests/test_payments.py", "docs/guide.md",
                    "package.json", "src/api/handler.py"])
    assert "documentation" in labels   # docs/ prefix + .md
    assert "tests" in labels           # tests/ prefix + test_ pattern
    assert "dependencies" in labels    # package.json basename
    assert "backend" in labels         # src/api/ prefix + .py


def test_suggest_labels_empty_and_unmatched_input():
    assert ls.suggest_labels() == []
    assert ls.suggest_labels(title="", body="", file_paths=[],
                             commit_messages="") == []
    assert ls.suggest_labels(title="random prose", file_paths=["src/x.txt"]) == []
    assert ls.suggest_labels(file_paths=None) == []


def test_suggest_labels_respects_max_labels_and_dedupes():
    # Title hits many keyword groups; body/path hits must not duplicate.
    labels = ls.suggest_labels(
        title="fix bug security perf refactor docs test dependencies ci",
        body="fix bug again",
        file_paths=["tests/test_x.py", "tests/test_y.py"])
    assert len(labels) <= ls.MAX_LABELS
    assert len(labels) == len(set(labels))
    assert labels[0] == "bug"


def test_format_labels_comment_with_and_without_labels():
    with_labels = ls.format_labels_comment(["bug", "tests"])
    assert "- `bug`" in with_labels and "- `tests`" in with_labels
    assert "does not modify labels" in with_labels
    empty = ls.format_labels_comment([])
    assert "No confident label suggestions" in empty
