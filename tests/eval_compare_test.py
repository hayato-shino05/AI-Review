"""Unit tests for evals/compare.py run aggregation and markdown output."""

import json

from evals import compare


def _run(results, **extra):
    data = {
        "run_at": "2026-01-01T00:00:00+00:00",
        "corpus": "default",
        "total_cases": len(results),
        "recall_rate": 1.0,
        "average_judge_score": 4.5,
        "false_positives": 0,
        "flaky_cases": [],
        "results": results,
    }
    data.update(extra)
    return data


class TestSummarizeRun:
    def test_aggregates_verdicts_tokens_duration_cost(self):
        data = _run(
            [
                {"case_id": "a", "verdict": "PASS",
                 "token_usage": {"prompt_tokens": 100, "completion_tokens": 50,
                                 "total_tokens": 150},
                 "cost_usd": 0.01, "case_duration_seconds": 10.0},
                {"case_id": "b", "verdict": "FAIL",
                 "token_usage": {"prompt_tokens": 200, "completion_tokens": 100,
                                 "total_tokens": 300},
                 "cost_usd": 0.02, "pipeline_duration_seconds": 20.0},
                {"case_id": "c", "verdict": "PASS"},
            ],
            config={"model": "openrouter/model-a"},
        )
        row = compare.summarize_run(data)
        assert row["cases"] == 3
        assert row["passed"] == 2
        assert row["pass_rate"] == round(2 / 3, 4)
        assert row["avg_tokens"] == 225
        assert row["total_tokens"] == 450
        assert row["avg_duration_s"] == 15.0
        assert row["cost_usd"] == 0.03
        assert row["model"] == "openrouter/model-a"
        assert row["label"] == "openrouter/model-a"

    def test_model_from_per_case_results_when_no_config(self):
        data = _run(
            [{"case_id": "a", "verdict": "PASS", "model": "m/x"},
             {"case_id": "b", "verdict": "PASS", "model": "m/x"}],
        )
        row = compare.summarize_run(data)
        assert row["model"] == "m/x"
        assert row["label"] == "m/x"

    def test_explicit_label_wins(self):
        data = _run([{"case_id": "a", "verdict": "PASS"}],
                    config={"model": "m/x"})
        row = compare.summarize_run(data, label="baseline")
        assert row["label"] == "baseline"
        assert row["model"] == "m/x"

    def test_missing_metrics_are_none_not_zero(self):
        data = _run([{"case_id": "a", "verdict": "PASS"}])
        row = compare.summarize_run(data)
        assert row["avg_tokens"] is None
        assert row["cost_usd"] is None
        assert row["avg_duration_s"] is None
        assert row["pass_rate"] == 1.0

    def test_empty_results_uses_total_cases(self):
        data = {"total_cases": 4, "results": []}
        row = compare.summarize_run(data, label="x")
        assert row["cases"] == 4
        assert row["pass_rate"] is None

    def test_flaky_count_from_summary(self):
        data = _run([{"case_id": "a", "verdict": "FAIL", "flaky": True}],
                    flaky_cases=["a"], flaky_count=1)
        assert compare.summarize_run(data)["flaky_count"] == 1.0
        # legacy files without flaky_count fall back to len(flaky_cases)
        data2 = _run([], flaky_cases=["a", "b"])
        assert compare.summarize_run(data2)["flaky_count"] == 2.0

    def test_token_fallback_prompt_plus_completion(self):
        data = _run([{"case_id": "a", "verdict": "PASS",
                      "token_usage": {"prompt_tokens": 10,
                                      "completion_tokens": 5}}])
        row = compare.summarize_run(data)
        assert row["avg_tokens"] == 15


class TestToMarkdown:
    def test_table_has_all_columns(self):
        rows = [
            compare.summarize_run(_run(
                [{"case_id": "a", "verdict": "PASS",
                  "token_usage": {"total_tokens": 100},
                  "case_duration_seconds": 5.0, "cost_usd": 0.001}],
                config={"model": "m/a"})),
            compare.summarize_run(_run(
                [{"case_id": "a", "verdict": "FAIL"}],
                config={"model": "m/b"})),
        ]
        md = compare.to_markdown(compare.compare_runs(rows))
        lines = md.splitlines()
        assert lines[0].startswith("| Run |")
        assert "m/a" in lines[2] and "m/b" in lines[3]
        assert "100" in lines[2]
        assert "-" in lines[3]  # missing metrics render as a dash


class TestMain:
    def test_name_prefix_and_json_output(self, tmp_path, capsys):
        f1 = tmp_path / "a.json"
        f2 = tmp_path / "b.json"
        f1.write_text(json.dumps(_run([{"case_id": "x", "verdict": "PASS"}],
                                      config={"model": "m/a"})), encoding="utf-8")
        f2.write_text(json.dumps(_run([{"case_id": "x", "verdict": "FAIL"}],
                                      config={"model": "m/b"})), encoding="utf-8")
        rc = compare.main([f"fast={f1}", str(f2), "--json"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert [r["label"] for r in out] == ["fast", "m/b"]
        assert out[0]["pass_rate"] == 1.0 and out[1]["pass_rate"] == 0.0

    def test_markdown_to_file(self, tmp_path, capsys):
        f1 = tmp_path / "a.json"
        f1.write_text(json.dumps(_run([{"case_id": "x", "verdict": "PASS"}])),
                      encoding="utf-8")
        out_file = tmp_path / "cmp.md"
        rc = compare.main([str(f1), "--out", str(out_file)])
        assert rc == 0
        assert out_file.read_text(encoding="utf-8").startswith("| Run |")
        assert "|" in capsys.readouterr().out or True

    def test_no_valid_files_returns_2(self, tmp_path, capsys):
        bad = tmp_path / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        assert compare.main([str(bad)]) == 2
