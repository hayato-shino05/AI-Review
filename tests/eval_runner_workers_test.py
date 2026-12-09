"""Tests for evals/runner.py --workers parallel case execution."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from evals import runner

CLEAN_GT = "0 bugs; expected bot to return 0 findings (False Positive = 0)"
BUG_GT = "P1 SQL injection in login query; expected finding on unsanitized input"


def _write_corpus(path: Path, cases: list[dict]) -> Path:
    path.write_text(json.dumps({"cases": cases}), encoding="utf-8")
    return path


def _clean_case(cid: str, **extra) -> dict:
    case = {"id": cid, "diff": "", "ground_truth": CLEAN_GT, "severity": "none"}
    case.update(extra)
    return case


def _bug_case(cid: str, **extra) -> dict:
    case = {"id": cid, "diff": "", "ground_truth": BUG_GT, "severity": "P1"}
    case.update(extra)
    return case


def _pipeline(findings=None, usage=None, model="m/x"):
    return {
        "review_output": "review text",
        "structured": {
            "review": {"key_issues_to_review": findings or []},
            "usage": usage or {},
        },
        "stdout_markdown": "",
        "stderr_tail": "",
        "duration": 0.01,
        "error": None,
        "model": model,
        "cost_usd": None,
    }


@pytest.fixture
def isolated_run(tmp_path, monkeypatch):
    """run_all sandboxed: history -> tmp_path, corpus key unique to tmp file."""
    hist = tmp_path / "history"
    monkeypatch.setattr(runner, "HISTORY_DIR", hist)
    return tmp_path


def _run(corpus: Path, workers: int = 1, **kwargs):
    return runner.run_all(
        dry_run=True, corpus_path=corpus, workers=workers, **kwargs
    )


def _stable(row: dict) -> dict:
    """Result row minus wall-clock fields for cross-mode comparison."""
    row = dict(row)
    row.pop("case_duration_seconds", None)
    row.pop("pipeline_duration_seconds", None)
    return row


class TestWorkersExecution:
    def test_workers_1_matches_workers_2_output(self, isolated_run, monkeypatch):
        corpus = _write_corpus(
            isolated_run / "workers_parity_corpus.json",
            [
                _bug_case("P1-A"),
                _clean_case("CLEAN-1"),
                _bug_case("P1-B"),
                _clean_case("CLEAN-2"),
            ],
        )
        verdicts = {"P1 bug": "PASS"}

        def fake_pipeline(case, work_dir, model=None):
            if case["severity"] == "P1":
                return _pipeline(findings=[{"x": 1}], usage={"total_tokens": 10})
            return _pipeline()

        def fake_judge(gt, ro):
            return {"verdict": "PASS", "overall": 4.0, "reason": "ok"}

        monkeypatch.setattr(runner, "_run_pipeline_review", fake_pipeline)
        monkeypatch.setattr(runner, "_judge_with_cache", fake_judge)

        seq = _run(corpus, workers=1)
        par = _run(corpus, workers=2)

        assert [r["case_id"] for r in par["results"]] == [
            r["case_id"] for r in seq["results"]
        ] == ["P1-A", "CLEAN-1", "P1-B", "CLEAN-2"]
        assert [_stable(r) for r in par["results"]] == [
            _stable(r) for r in seq["results"]
        ]
        for key in (
            "recall_rate", "caught_p1", "total_p1", "false_positives",
            "average_judge_score", "tier_stats", "tokens", "violations",
            "flaky_cases", "infra_failure",
        ):
            assert par[key] == seq[key], key

    def test_results_stay_in_corpus_order_when_later_case_finishes_first(
        self, isolated_run, monkeypatch
    ):
        corpus = _write_corpus(
            isolated_run / "workers_order_corpus.json",
            [_clean_case("SLOW-FIRST"), _clean_case("FAST-SECOND"), _clean_case("MID")],
        )
        completed = []

        def fake_pipeline(case, work_dir, model=None):
            delays = {"SLOW-FIRST": 0.20, "FAST-SECOND": 0.01, "MID": 0.05}
            time.sleep(delays[case["id"]])
            completed.append(case["id"])
            return _pipeline()

        monkeypatch.setattr(runner, "_run_pipeline_review", fake_pipeline)

        summary = _run(corpus, workers=3)

        # FAST-SECOND really did finish before SLOW-FIRST...
        assert completed.index("FAST-SECOND") < completed.index("SLOW-FIRST")
        # ...but results keep corpus order regardless of completion order.
        assert [r["case_id"] for r in summary["results"]] == [
            "SLOW-FIRST", "FAST-SECOND", "MID"
        ]
        assert all(r["verdict"] == "PASS" for r in summary["results"])

    def test_raising_case_becomes_fail_and_does_not_abort_siblings(
        self, isolated_run, monkeypatch
    ):
        corpus = _write_corpus(
            isolated_run / "workers_raise_corpus.json",
            [_clean_case("OK-1"), _clean_case("BOOM"), _clean_case("OK-2")],
        )

        def fake_pipeline(case, work_dir, model=None):
            if case["id"] == "BOOM":
                raise RuntimeError("simulated pipeline crash")
            time.sleep(0.02)
            return _pipeline()

        monkeypatch.setattr(runner, "_run_pipeline_review", fake_pipeline)

        summary = _run(corpus, workers=2)

        by_id = {r["case_id"]: r for r in summary["results"]}
        assert by_id["OK-1"]["verdict"] == "PASS"
        assert by_id["OK-2"]["verdict"] == "PASS"
        boom = by_id["BOOM"]
        assert boom["verdict"] == "FAIL"
        assert boom["overall"] == 0.0
        assert "simulated pipeline crash" in boom["pipeline_error"]
        assert "simulated pipeline crash" in boom["scores"]["error"]
        # Clean case FAIL counts as a false positive in aggregation.
        assert summary["false_positives"] == 1

    def test_summary_aggregation_unchanged_under_workers(
        self, isolated_run, monkeypatch
    ):
        corpus = _write_corpus(
            isolated_run / "workers_agg_corpus.json",
            [
                _bug_case("P1-PASS"),
                _bug_case("P1-FAIL"),
                _clean_case("CLEAN-FP"),
                _clean_case("CLEAN-OK"),
            ],
        )

        def fake_pipeline(case, work_dir, model=None):
            if case["id"] == "CLEAN-FP":
                return _pipeline(findings=[{"x": 1}], usage={"total_tokens": 7})
            if case["severity"] == "P1":
                return _pipeline(findings=[{"x": 1}], usage={"total_tokens": 10})
            return _pipeline(usage={"total_tokens": 3})

        judge_map = {
            "P1-PASS": ("PASS", 4.0),
            "P1-FAIL": ("FAIL", 1.0),
            "CLEAN-FP": ("FAIL", 0.5),
        }

        def fake_judge(gt, ro):
            for cid, (v, o) in judge_map.items():
                if cid in gt or cid in ro:
                    return {"verdict": v, "overall": o, "reason": f"for {cid}"}
            return {"verdict": "PASS", "overall": 5.0, "reason": "clean"}

        monkeypatch.setattr(runner, "_run_pipeline_review", fake_pipeline)
        monkeypatch.setattr(runner, "_judge_with_cache", fake_judge)
        # Ground truths must carry the case id so fake_judge can route on it.
        cases = runner._load_cases(corpus)
        for c in cases:
            c["ground_truth"] = f"{c['id']} {c['ground_truth']}"
        corpus.write_text(json.dumps({"cases": cases}), encoding="utf-8")

        summary = _run(corpus, workers=4)

        assert summary["total_p1"] == 2
        assert summary["caught_p1"] == 1
        assert summary["recall_rate"] == 0.5
        assert summary["false_positives"] == 1
        # CLEAN-OK bypasses the judge (skipped_clean, overall 5.0).
        assert summary["average_judge_score"] == round((4.0 + 1.0 + 0.5 + 5.0) / 4, 4)
        assert summary["tier_stats"] == {
            "standard": {"cases": 4, "passed": 2, "pass_rate": 0.5}
        }
        assert summary["tokens"]["total_tokens"] == 10 + 10 + 7 + 3
        assert summary["tokens"]["cases_with_usage"] == 4
        by_id = {r["case_id"]: r for r in summary["results"]}
        assert by_id["CLEAN-OK"]["judge_skipped"] is True
        assert by_id["CLEAN-OK"]["verdict"] == "PASS"
        assert by_id["CLEAN-FP"]["verdict"] == "FAIL"

    def test_workers_arg_recorded_in_config_only_when_parallel(
        self, isolated_run, monkeypatch
    ):
        corpus = _write_corpus(
            isolated_run / "workers_cfg_corpus.json", [_clean_case("ONLY")]
        )
        monkeypatch.setattr(
            runner, "_run_pipeline_review", lambda c, w, model=None: _pipeline()
        )

        seq = _run(corpus, workers=1)
        par = _run(corpus, workers=3)
        assert "workers" not in seq["config"]
        assert par["config"]["workers"] == 3


class TestJudgeCacheConcurrency:
    def test_parallel_writers_do_not_drop_entries(
        self, tmp_path, monkeypatch
    ):
        cache_path = tmp_path / ".judge_cache.json"
        monkeypatch.setattr(runner, "JUDGE_CACHE_PATH", cache_path)

        def fake_retry(gt, ro):
            time.sleep(0.01)  # widen the race window between load and store
            return {"verdict": "PASS", "overall": 4.0, "_usage": {"total_tokens": 1}}

        monkeypatch.setattr(runner, "_judge_with_retry", fake_retry)

        gts = [f"gt-{i}" for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda gt: runner._judge_with_cache(gt, "ro"), gts))

        stored = json.loads(cache_path.read_text(encoding="utf-8"))
        assert len(stored) == 8
        assert all(
            runner._judge_cache_key(gt, "ro") in stored for gt in gts
        )

    def test_concurrent_same_key_judges_once_each_but_stores_once(
        self, tmp_path, monkeypatch
    ):
        cache_path = tmp_path / ".judge_cache.json"
        monkeypatch.setattr(runner, "JUDGE_CACHE_PATH", cache_path)
        calls = []
        lock = threading.Lock()

        def fake_retry(gt, ro):
            with lock:
                calls.append(gt)
            time.sleep(0.01)
            return {"verdict": "PASS", "overall": 4.0}

        monkeypatch.setattr(runner, "_judge_with_retry", fake_retry)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(lambda _i: runner._judge_with_cache("gt", "ro"), range(4))
            )
        assert all(r["verdict"] == "PASS" for r in results)
        stored = json.loads(cache_path.read_text(encoding="utf-8"))
        assert len(stored) == 1
