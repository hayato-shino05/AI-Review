"""Unit tests for evals/runner.py corpus selection and flaky-case detection."""

import json
from pathlib import Path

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
