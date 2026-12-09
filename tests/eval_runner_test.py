"""Unit tests for evals/runner.py corpus selection and flaky-case detection."""

import json
from pathlib import Path

import pytest
import requests

from evals import runner


def _write_corpus(path: Path, case_ids: list[str]) -> Path:
    path.write_text(
        json.dumps({"cases": [{"id": cid, "diff": "", "ground_truth": ""} for cid in case_ids]}),
        encoding="utf-8",
    )
    return path


class TestResolveCorpus:
    def test_alias_default(self):
        path, key = runner._resolve_corpus("default")
        assert key == "default"
        assert path == runner.DEFAULT_CORPUS_PATH

    def test_alias_hard(self):
        path, key = runner._resolve_corpus("hard")
        assert key == "hard"
        assert path.name == "review_cases_hard.json"

    def test_alias_dimension_and_extra(self):
        dim_path, dim_key = runner._resolve_corpus("dimension")
        extra_path, extra_key = runner._resolve_corpus("extra")
        assert dim_key == "dimension" and dim_path.name == "dimension_cases.json"
        assert extra_key == "extra" and extra_path.name == "extra_cases.json"

    def test_direct_json_path(self, tmp_path):
        corpus = _write_corpus(tmp_path / "my_corpus.json", ["A-01"])
        path, key = runner._resolve_corpus(str(corpus))
        assert path == corpus
        assert key == "my_corpus"

    def test_known_filename_maps_to_canonical_key(self, tmp_path):
        corpus = _write_corpus(tmp_path / "review_cases_hard.json", ["A-01"])
        _path, key = runner._resolve_corpus(str(corpus))
        assert key == "hard"

    def test_load_cases_reads_json(self, tmp_path):
        corpus = _write_corpus(tmp_path / "c.json", ["X-1", "X-2"])
        cases = runner._load_cases(corpus)
        assert [c["id"] for c in cases] == ["X-1", "X-2"]


class TestDetectFlaky:
    def _history(self, tmp_path: Path, name: str, corpus, results) -> Path:
        hist = tmp_path / "history"
        hist.mkdir(exist_ok=True)
        data = {"run_at": "2026-01-01T00:00:00+00:00", "results": results}
        if isinstance(corpus, dict):
            data.update(corpus)
        else:
            data["corpus"] = corpus
        path = hist / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return hist

    def test_fail_now_passed_before_is_flaky(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260101-000000.json",
            "dimension",
            [
                {"case_id": "DIM-A", "verdict": "PASS"},
                {"case_id": "DIM-B", "verdict": "FAIL"},
            ],
        )
        current = [
            {"case_id": "DIM-A", "verdict": "FAIL"},
            {"case_id": "DIM-B", "verdict": "FAIL"},
            {"case_id": "DIM-C", "verdict": "FAIL"},
        ]
        assert runner._detect_flaky(current, "dimension", hist) == ["DIM-A"]

    def test_only_most_recent_matching_run_counts(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260101-000000.json",
            "dimension",
            [{"case_id": "DIM-A", "verdict": "PASS"}],
        )
        self._history(
            tmp_path,
            "eval-20260102-000000.json",
            "dimension",
            [{"case_id": "DIM-A", "verdict": "FAIL"}],
        )
        current = [{"case_id": "DIM-A", "verdict": "FAIL"}]
        # Newest prior run had DIM-A FAIL -> not flaky.
        assert runner._detect_flaky(current, "dimension", hist) == []

    def test_different_corpus_ignored(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260102-000000.json",
            "hard",
            [{"case_id": "DIM-A", "verdict": "PASS"}],
        )
        self._history(
            tmp_path,
            "eval-20260101-000000.json",
            "dimension",
            [{"case_id": "DIM-A", "verdict": "PASS"}],
        )
        current = [{"case_id": "DIM-A", "verdict": "FAIL"}]
        assert runner._detect_flaky(current, "dimension", hist) == ["DIM-A"]

    def test_legacy_file_without_corpus_field_uses_config_path(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260101-000000.json",
            {"config": {"corpus": "/opt/x/evals/corpus/review_cases_hard.json"}},
            [{"case_id": "HARD-1", "verdict": "PASS"}],
        )
        current = [{"case_id": "HARD-1", "verdict": "FAIL"}]
        assert runner._detect_flaky(current, "hard", hist) == ["HARD-1"]

    def test_no_prior_run_returns_empty(self, tmp_path):
        hist = tmp_path / "history"
        hist.mkdir()
        current = [{"case_id": "A", "verdict": "FAIL"}]
        assert runner._detect_flaky(current, "default", hist) == []

    def test_fail_to_pass_flip_is_flaky(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260101-000000.json",
            "dimension",
            [{"case_id": "DIM-A", "verdict": "FAIL"}],
        )
        current = [{"case_id": "DIM-A", "verdict": "PASS"}]
        assert runner._detect_flaky(current, "dimension", hist) == ["DIM-A"]
        changes = runner._flaky_verdict_changes(current, "dimension", hist)
        assert changes == {"DIM-A": {"prior": "FAIL", "current": "PASS"}}

    def test_same_verdict_not_flaky(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260101-000000.json",
            "dimension",
            [{"case_id": "DIM-A", "verdict": "PASS"}],
        )
        current = [{"case_id": "DIM-A", "verdict": "PASS"}]
        assert runner._detect_flaky(current, "dimension", hist) == []

    def test_missing_or_unknown_verdicts_not_flaky(self, tmp_path):
        hist = self._history(
            tmp_path,
            "eval-20260101-000000.json",
            "dimension",
            [
                {"case_id": "DIM-A", "verdict": "PASS"},
                {"case_id": "DIM-B"},
            ],
        )
        current = [
            {"case_id": "DIM-A"},               # no current verdict
            {"case_id": "DIM-B", "verdict": "PASS"},  # no prior verdict
            {"case_id": "DIM-C", "verdict": "FAIL"},  # absent from prior run
        ]
        assert runner._detect_flaky(current, "dimension", hist) == []


class TestCaseTier:
    def test_default_tier_is_standard(self):
        assert runner._case_tier({}) == "standard"
        assert runner._case_tier({"tier": None}) == "standard"
        assert runner._case_tier({"tier": "bogus"}) == "standard"

    def test_explicit_tier_normalized(self):
        assert runner._case_tier({"tier": "Hard"}) == "hard"
        assert runner._case_tier({"tier": " smoke "}) == "smoke"

    def test_normalize_tier(self):
        assert runner._normalize_tier("HARD") == "hard"
        assert runner._normalize_tier("bogus") is None
        assert runner._normalize_tier(None) is None

    def test_load_cases_reads_tier_field(self, tmp_path):
        corpus = tmp_path / "c.json"
        corpus.write_text(json.dumps({"cases": [
            {"id": "A", "tier": "hard"},
            {"id": "B"},
        ]}), encoding="utf-8")
        cases = runner._load_cases(corpus)
        assert runner._case_tier(cases[0]) == "hard"
        assert runner._case_tier(cases[1]) == "standard"


class TestTierStats:
    def test_per_tier_pass_rates(self):
        results = [
            {"case_id": "a", "verdict": "PASS", "tier": "smoke"},
            {"case_id": "b", "verdict": "FAIL", "tier": "smoke"},
            {"case_id": "c", "verdict": "PASS", "tier": "hard"},
            {"case_id": "d", "verdict": "PASS"},  # missing tier -> standard
        ]
        stats = runner._tier_stats(results)
        assert stats["smoke"] == {"cases": 2, "passed": 1, "pass_rate": 0.5}
        assert stats["hard"] == {"cases": 1, "passed": 1, "pass_rate": 1.0}
        assert stats["standard"] == {"cases": 1, "passed": 1, "pass_rate": 1.0}

    def test_empty_results(self):
        assert runner._tier_stats([]) == {}


class TestAggregateTokens:
    def test_sums_usage_and_cost(self):
        results = [
            {"token_usage": {"prompt_tokens": 10, "completion_tokens": 5,
                             "total_tokens": 15}, "cost_usd": 0.01},
            {"token_usage": {"prompt_tokens": 20, "completion_tokens": 10,
                             "total_tokens": 30}, "cost_usd": 0.02},
            {"token_usage": {}, "cost_usd": None},
        ]
        agg = runner._aggregate_tokens(results)
        assert agg["prompt_tokens"] == 30
        assert agg["completion_tokens"] == 15
        assert agg["total_tokens"] == 45
        assert agg["cost_usd"] == 0.03
        assert agg["cases_with_usage"] == 2

    def test_missing_fields_count_zero(self):
        agg = runner._aggregate_tokens([{}, {"token_usage": "bad"}])
        assert agg["total_tokens"] == 0
        assert agg["cost_usd"] == 0.0
        assert agg["cases_with_usage"] == 0


class TestParseRunDetails:
    def test_model_and_cost(self):
        md = (
            "some review\n\n<details> <summary><strong>⚙️ Agent run details</strong></summary>\n\n"
            "- Model: openrouter/foo:free\n"
            "- Tokens: 1,234 in / 56 out / 1,290 total\n"
            "- Time cost: 12.3s\n"
            "- Estimated API cost: $0.0042 USD\n\n</details>\n"
        )
        d = runner._parse_run_details(md)
        assert d["model"] == "openrouter/foo:free"
        assert d["cost_usd"] == 0.0042

    def test_models_plural_and_fallback_suffix(self):
        md = "- Models: a/x, b/y (includes fallback)\n- Estimated API cost: <$0.01 USD"
        d = runner._parse_run_details(md)
        assert d["model"] == "a/x, b/y"
        assert d["cost_usd"] == 0.01

    def test_no_footer_returns_empty(self):
        assert runner._parse_run_details("plain review, no footer") == {}
        assert runner._parse_run_details("") == {}


CLEAN_GT = "0 bugs; expected bot to return 0 findings (False Positive = 0)"
BUG_GT = "P1 SQL injection in login query; expected finding on unsanitized input"


def _pipeline(structured=None, review_output="review text"):
    return {
        "review_output": review_output,
        "structured": structured,
        "stdout_markdown": "",
        "stderr_tail": "",
        "duration": 1.0,
        "error": None,
        "model": "m/x",
        "cost_usd": None,
    }


class TestCleanCaseDetection:
    def test_clean_case_requires_severity_and_clean_gt(self):
        assert runner._case_expects_zero_findings(
            {"severity": "none", "ground_truth": CLEAN_GT})
        assert runner._case_expects_zero_findings(
            {"severity": "", "ground_truth": CLEAN_GT})
        # Bug severity never bypasses, even with clean-looking GT.
        assert not runner._case_expects_zero_findings(
            {"severity": "P1", "ground_truth": CLEAN_GT})
        # Missing severity + non-clean GT (e.g. pipeline_cases bug cases) must
        # NOT be treated as clean.
        assert not runner._case_expects_zero_findings(
            {"ground_truth": BUG_GT})
        assert not runner._case_expects_zero_findings({})

    def test_review_findings_count(self):
        pipe = _pipeline({"review": {"key_issues_to_review": []}})
        assert runner._review_findings_count(pipe) == 0
        pipe = _pipeline({"review": {"key_issues_to_review": [{"a": 1}]}})
        assert runner._review_findings_count(pipe) == 1
        # structured may itself be the review payload
        pipe = _pipeline({"key_issues_to_review": []})
        assert runner._review_findings_count(pipe) == 0
        # unparseable -> None (no bypass)
        assert runner._review_findings_count(_pipeline(None)) is None
        assert runner._review_findings_count(_pipeline({"review": {}})) is None


class TestScoreCase:
    def test_clean_case_zero_findings_skips_judge(self, monkeypatch):
        called = []

        def fake_judge(gt, ro):
            called.append((gt, ro))
            return {"verdict": "FAIL", "overall": 0.0}

        monkeypatch.setattr(runner, "_judge_with_cache", fake_judge)
        case = {"id": "CLEAN-1", "severity": "none", "ground_truth": CLEAN_GT}
        pipe = _pipeline({"review": {"key_issues_to_review": []}})
        scores, verdict, overall = runner._score_case(case, pipe)
        assert called == []
        assert verdict == "PASS" and overall == 5.0
        assert scores["judge"] == "skipped_clean"
        assert scores["verdict"] == "PASS"

    def test_clean_case_with_findings_still_judged(self, monkeypatch):
        called = []

        def fake_judge(gt, ro):
            called.append((gt, ro))
            return {"verdict": "FAIL", "overall": 1.0, "reason": "fp"}

        monkeypatch.setattr(runner, "_judge_with_cache", fake_judge)
        case = {"id": "CLEAN-1", "severity": "none", "ground_truth": CLEAN_GT}
        pipe = _pipeline({"review": {"key_issues_to_review": [{"x": 1}]}})
        scores, verdict, overall = runner._score_case(case, pipe)
        assert len(called) == 1
        assert verdict == "FAIL" and overall == 1.0

    def test_bug_case_zero_findings_still_judged(self, monkeypatch):
        called = []

        def fake_judge(gt, ro):
            called.append((gt, ro))
            return {"verdict": "FAIL", "overall": 0.0}

        monkeypatch.setattr(runner, "_judge_with_cache", fake_judge)
        case = {"id": "BUG-1", "severity": "P1", "ground_truth": BUG_GT}
        pipe = _pipeline({"review": {"key_issues_to_review": []}})
        _scores, verdict, _overall = runner._score_case(case, pipe)
        assert len(called) == 1 and verdict == "FAIL"

    def test_clean_case_unparseable_review_still_judged(self, monkeypatch):
        called = []

        def fake_judge(gt, ro):
            called.append((gt, ro))
            return {"verdict": "PASS", "overall": 5.0}

        monkeypatch.setattr(runner, "_judge_with_cache", fake_judge)
        case = {"id": "CLEAN-1", "severity": "none", "ground_truth": CLEAN_GT}
        scores, verdict, _ = runner._score_case(case, _pipeline(None))
        assert len(called) == 1
        assert verdict == "PASS"

    def test_judge_error_is_fail(self, monkeypatch):
        def boom(gt, ro):
            raise RuntimeError("judge down")

        monkeypatch.setattr(runner, "_judge_with_cache", boom)
        case = {"id": "B-1", "severity": "P1", "ground_truth": BUG_GT}
        scores, verdict, overall = runner._score_case(case, _pipeline(None))
        assert verdict == "FAIL" and overall == 0.0
        assert "judge down" in scores["error"]


class TestJudgeCache:
    @pytest.fixture
    def cache_path(self, tmp_path, monkeypatch):
        p = tmp_path / ".judge_cache.json"
        monkeypatch.setattr(runner, "JUDGE_CACHE_PATH", p)
        return p

    def _stub_retry(self, monkeypatch, result=None, calls=None):
        def fake(gt, ro):
            if calls is not None:
                calls.append((gt, ro))
            if isinstance(result, Exception):
                raise result
            return dict(result or {"verdict": "PASS", "overall": 4.5, "_usage": {"total_tokens": 9}})

        monkeypatch.setattr(runner, "_judge_with_retry", fake)

    def test_miss_then_hit(self, cache_path, monkeypatch):
        calls = []
        self._stub_retry(monkeypatch, calls=calls)
        first = runner._judge_with_cache("gt", "review-a")
        assert "judge_cached" not in first
        second = runner._judge_with_cache("gt", "review-a")
        assert second["judge_cached"] is True
        assert second["verdict"] == "PASS"
        assert len(calls) == 1  # second call served from disk cache
        # cached entry stores no _usage (no tokens were spent on the hit)
        assert "_usage" not in second
        stored = json.loads(cache_path.read_text(encoding="utf-8"))
        assert len(stored) == 1

    def test_different_inputs_miss(self, cache_path, monkeypatch):
        calls = []
        self._stub_retry(monkeypatch, calls=calls)
        runner._judge_with_cache("gt", "review-a")
        runner._judge_with_cache("gt", "review-b")
        runner._judge_with_cache("gt2", "review-a")
        assert len(calls) == 3

    def test_failures_not_cached(self, cache_path, monkeypatch):
        calls = []
        self._stub_retry(monkeypatch, result=RuntimeError("boom"), calls=calls)
        for _ in range(2):
            with pytest.raises(RuntimeError):
                runner._judge_with_cache("gt", "ro")
        assert len(calls) == 2
        assert not cache_path.exists() or json.loads(
            cache_path.read_text(encoding="utf-8")) == {}

    def test_corrupt_cache_file_treated_as_empty(self, cache_path, monkeypatch):
        cache_path.write_text("{not json", encoding="utf-8")
        calls = []
        self._stub_retry(monkeypatch, calls=calls)
        res = runner._judge_with_cache("gt", "ro")
        assert res["verdict"] == "PASS"
        assert len(calls) == 1

    def test_cache_key_changes_with_prompt(self, monkeypatch):
        k1 = runner._judge_cache_key("gt", "ro")
        monkeypatch.setattr(runner.judge_module, "_JUDGE_PROMPT", "different prompt")
        k2 = runner._judge_cache_key("gt", "ro")
        assert k1 != k2

    def test_eviction_keeps_newest(self, cache_path, monkeypatch):
        monkeypatch.setattr(runner, "JUDGE_CACHE_MAX_ENTRIES", 3)
        calls = []
        self._stub_retry(monkeypatch, calls=calls)
        for i in range(5):
            runner._judge_with_cache(f"gt{i}", "ro")
        stored = json.loads(cache_path.read_text(encoding="utf-8"))
        assert len(stored) == 3
        # oldest two keys evicted; verify by recomputing keys
        keys = [runner._judge_cache_key(f"gt{i}", "ro") for i in range(5)]
        assert keys[0] not in stored and keys[1] not in stored
        assert keys[4] in stored


class TestJudgeRetryClassification:
    def _http_error(self, status: int) -> requests.exceptions.HTTPError:
        resp = requests.Response()
        resp.status_code = status
        return requests.exceptions.HTTPError(response=resp)

    def test_transient_classification(self):
        assert runner._is_transient_judge_error(requests.exceptions.Timeout())
        assert runner._is_transient_judge_error(requests.exceptions.ConnectionError())
        assert runner._is_transient_judge_error(self._http_error(429))
        assert runner._is_transient_judge_error(self._http_error(503))
        assert runner._is_transient_judge_error(self._http_error(408))

    def test_permanent_classification(self):
        assert not runner._is_transient_judge_error(ValueError("no JSON in response"))
        assert not runner._is_transient_judge_error(json.JSONDecodeError("x", "y", 0))
        assert not runner._is_transient_judge_error(self._http_error(400))
        assert not runner._is_transient_judge_error(self._http_error(401))
        assert not runner._is_transient_judge_error(KeyError("choices"))

    def test_wrapped_cause_chain(self):
        try:
            try:
                raise ValueError("bad json")
            except ValueError as inner:
                raise RuntimeError("judge failed") from inner
        except RuntimeError as outer:
            assert not runner._is_transient_judge_error(outer)
        try:
            try:
                raise requests.exceptions.Timeout("slow")
            except requests.exceptions.Timeout as inner:
                raise RuntimeError("judge failed") from inner
        except RuntimeError as outer:
            assert runner._is_transient_judge_error(outer)

    def test_retry_fails_fast_on_parse_error(self, monkeypatch):
        attempts = []

        def fake_judge(gt, ro):
            attempts.append("judge")
            raise RuntimeError("parse fail") from ValueError("no JSON")

        def fake_tolerant(gt, ro):
            attempts.append("tolerant")
            raise RuntimeError("tolerant parse fail") from ValueError("no JSON")

        sleeps = []
        monkeypatch.setattr(runner.judge_module, "judge", fake_judge)
        monkeypatch.setattr(runner, "_judge_tolerant", fake_tolerant)
        monkeypatch.setattr(runner.time, "sleep", lambda s: sleeps.append(s))
        with pytest.raises(RuntimeError):
            runner._judge_with_retry("gt", "ro")
        # one outer attempt only: judge + tolerant, no backoff retries
        assert attempts == ["judge", "tolerant"]
        assert sleeps == []

    def test_retry_retries_on_transient(self, monkeypatch):
        attempts = []

        def fake_judge(gt, ro):
            attempts.append("judge")
            raise RuntimeError("gw down") from requests.exceptions.Timeout("t")

        def fake_tolerant(gt, ro):
            attempts.append("tolerant")
            raise RuntimeError("tolerant down") from requests.exceptions.ConnectionError("c")

        sleeps = []
        monkeypatch.setattr(runner.judge_module, "judge", fake_judge)
        monkeypatch.setattr(runner, "_judge_tolerant", fake_tolerant)
        monkeypatch.setattr(runner.time, "sleep", lambda s: sleeps.append(s))
        with pytest.raises(RuntimeError):
            runner._judge_with_retry("gt", "ro")
        assert attempts == ["judge", "tolerant"] * runner.JUDGE_ATTEMPTS
        assert sleeps == [runner.JUDGE_BACKOFF_SECONDS] * (runner.JUDGE_ATTEMPTS - 1)

    def test_retry_succeeds_after_transient(self, monkeypatch):
        state = {"n": 0}

        def fake_judge(gt, ro):
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("gw down") from requests.exceptions.Timeout("t")
            return {"verdict": "PASS", "overall": 4.0}

        def fake_tolerant(gt, ro):
            # Runs on the first failed attempt too; must also look transient
            # for the outer retry loop to continue.
            raise RuntimeError("tolerant down") from requests.exceptions.Timeout("t")

        monkeypatch.setattr(runner.judge_module, "judge", fake_judge)
        monkeypatch.setattr(runner, "_judge_tolerant", fake_tolerant)
        monkeypatch.setattr(runner.time, "sleep", lambda s: None)
        res = runner._judge_with_retry("gt", "ro")
        assert res["verdict"] == "PASS"
        assert state["n"] == 2


class TestParseRunDetailsExtended:
    def test_tokens_ai_calls_time_cost(self):
        md = (
            "review\n\n- Model: m/x\n"
            "- Tokens: 12,340 in / 1,205 out / 13,545 total\n"
            "- Time cost: 12.3s\n"
            "- AI calls: 3\n"
            "- Estimated API cost: $0.0042 USD\n"
        )
        d = runner._parse_run_details(md)
        assert d["tokens"] == {
            "prompt_tokens": 12340,
            "completion_tokens": 1205,
            "total_tokens": 13545,
        }
        assert d["ai_calls"] == 3
        assert d["time_cost_seconds"] == 12.3
        assert d["cost_usd"] == 0.0042

    def test_partial_token_line(self):
        d = runner._parse_run_details("- Tokens: 500 total\n")
        assert d["tokens"] == {"total_tokens": 500}

    def test_no_token_lines(self):
        d = runner._parse_run_details("- Model: m/x\n- AI calls: 2\n")
        assert "tokens" not in d
        assert d["ai_calls"] == 2


class TestExtractStageTokens:
    def test_aggregate_usage_is_not_a_breakdown(self):
        # Today's --json-output shape: aggregate usage only -> {} (honest).
        structured = {"review": {}, "usage": {"prompt_tokens": 10,
                                              "completion_tokens": 5,
                                              "total_tokens": 15}}
        assert runner._extract_stage_tokens(structured) == {}

    def test_dict_form(self):
        structured = {"stage_tokens": {
            "prep": {"prompt_tokens": 100, "completion_tokens": 10},
            "review": {"total_tokens": 500},
            "summarize": 42,
        }}
        out = runner._extract_stage_tokens(structured)
        assert out["prep"]["total_tokens"] == 110
        assert out["review"]["total_tokens"] == 500
        assert out["summarize"] == {"total_tokens": 42}

    def test_list_form_with_stage_names(self):
        structured = {"ai_calls": [
            {"stage": "diff_prep", "prompt_tokens": 10, "completion_tokens": 2},
            {"name": "main_review", "tokens": 300},
            {"prompt_tokens": "not-a-number"},  # no usable numbers -> skipped
            "garbage",
        ]}
        out = runner._extract_stage_tokens(structured)
        assert out["diff_prep"]["total_tokens"] == 12
        assert out["main_review"]["total_tokens"] == 300
        # non-numeric and non-dict records contribute nothing
        assert len(out) == 2
        assert all(isinstance(v, dict) for v in out.values())

    def test_empty_and_non_dict_inputs(self):
        assert runner._extract_stage_tokens(None) == {}
        assert runner._extract_stage_tokens("x") == {}
        assert runner._extract_stage_tokens({}) == {}
        assert runner._extract_stage_tokens({"stage_tokens": {}}) == {}


class TestRunCaseStageTokens:
    def test_result_carries_stage_tokens_and_run_details(self, tmp_path, monkeypatch):
        pipe = _pipeline({"review": {"key_issues_to_review": []}})
        pipe["stage_tokens"] = {"prep": {"total_tokens": 7}}
        pipe["run_details"] = {"ai_calls": 2, "tokens": {"total_tokens": 9}}
        monkeypatch.setattr(runner, "_run_pipeline_review",
                            lambda case, work_dir, model=None: pipe)
        monkeypatch.setattr(runner, "_score_case",
                            lambda case, pipeline: ({"verdict": "PASS",
                                                     "overall": 5.0}, "PASS", 5.0))
        case = {"id": "C-1", "severity": "P1", "ground_truth": BUG_GT}
        result = runner._run_case(case, tmp_path)
        assert result["stage_tokens"] == {"prep": {"total_tokens": 7}}
        assert result["run_details"]["ai_calls"] == 2

    def test_missing_keys_default_empty(self, tmp_path, monkeypatch):
        # Older/mocked pipeline dicts without the new keys still work.
        monkeypatch.setattr(runner, "_run_pipeline_review",
                            lambda case, work_dir, model=None: _pipeline(None))
        monkeypatch.setattr(runner, "_score_case",
                            lambda case, pipeline: ({"error": "x"}, "FAIL", 0.0))
        case = {"id": "C-2", "severity": "P1", "ground_truth": BUG_GT}
        result = runner._run_case(case, tmp_path)
        assert result["stage_tokens"] == {}
        assert result["run_details"] == {}


class TestAggregateStageTokens:
    def test_sums_per_stage_buckets(self):
        results = [
            {"stage_tokens": {
                "review": {"calls": 2, "prompt_tokens": 100,
                           "completion_tokens": 20, "total_tokens": 120,
                           "cache_read_tokens": 30},
                "verify": {"calls": 1, "prompt_tokens": 40,
                           "completion_tokens": 10, "total_tokens": 50},
            }},
            {"stage_tokens": {
                "review": {"calls": 1, "prompt_tokens": 10,
                           "completion_tokens": 5, "total_tokens": 15},
            }},
            {},  # no stage_tokens
            {"stage_tokens": "bad"},
            {"stage_tokens": {"x": "nope", "ok": {"calls": 1,
                                                "total_tokens": 7}}},
        ]
        agg = runner._aggregate_stage_tokens(results)
        assert agg["review"]["calls"] == 3
        assert agg["review"]["prompt_tokens"] == 110
        assert agg["review"]["total_tokens"] == 135
        assert agg["review"]["cache_read_tokens"] == 30
        assert agg["verify"]["total_tokens"] == 50
        assert agg["ok"]["total_tokens"] == 7
        assert "x" not in agg

    def test_empty(self):
        assert runner._aggregate_stage_tokens([]) == {}
        assert runner._aggregate_stage_tokens([{}]) == {}


class TestTokenGateMetric:
    def test_avg_tokens_per_case_in_gate(self):
        assert "avg_tokens_per_case" in runner.GATE_METRICS
        direction, tol = runner.GATE_METRICS["avg_tokens_per_case"]
        assert direction == "max" and tol > 0


class TestExtractQuality:
    def test_full_payload(self):
        structured = {
            "quality_gate": {"status": "failed",
                             "failed": [{"metric": "p0_count"},
                                        {"metric": "score"}]},
            "quality_ratings": {"security": "D", "reliability": "B",
                                "maintainability": "C"},
            "security_hotspots": 2,
        }
        out = runner._extract_quality(structured)
        assert out["gate_status"] == "failed"
        assert out["gate_failed"] == 2
        assert out["ratings"] == {"security": "D", "reliability": "B",
                                  "maintainability": "C"}
        assert out["security_hotspots"] == 2

    def test_partial_and_junk_dropped(self):
        structured = {
            "quality_gate": {"status": "BOGUS", "failed": "x"},
            "quality_ratings": {"security": "Z", "reliability": None},
            "security_hotspots": -1,
        }
        assert runner._extract_quality(structured) == {}

    def test_non_dict_and_missing(self):
        assert runner._extract_quality(None) == {}
        assert runner._extract_quality("x") == {}
        assert runner._extract_quality({}) == {}
        assert runner._extract_quality({"quality_gate": "bad"}) == {}


class TestAggregateQuality:
    def test_rollup(self):
        results = [
            {"quality": {"gate_status": "passed", "security_hotspots": 1}},
            {"quality": {"gate_status": "failed", "gate_failed": 2}},
            {"quality": {"gate_status": "skipped"}},
            {"quality": {"ratings": {"security": "A"}}},  # ratings only
            {"quality": {}},
            {},
        ]
        agg = runner._aggregate_quality(results)
        assert agg == {"cases": 4, "gate_passed": 1, "gate_failed": 1,
                       "gate_skipped": 1, "hotspots": 1}

    def test_empty(self):
        assert runner._aggregate_quality([]) == {
            "cases": 0, "gate_passed": 0, "gate_failed": 0,
            "gate_skipped": 0, "hotspots": 0}
