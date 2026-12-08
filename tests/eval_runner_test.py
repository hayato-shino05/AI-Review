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
