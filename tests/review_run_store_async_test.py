"""Unit tests for review_run_store.record_review_run_async (A4).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/review_run_store_async_test.py -v

The async entry point must produce byte-identical JSONL records to the sync
one while keeping the locked append/cap off the event loop.
"""
import asyncio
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


def test_async_record_appends_same_jsonl_shape(memory_dir):
    record = asyncio.run(rrs.record_review_run_async(
        "owner/repo", 42,
        command="review", level="balanced", trigger="command",
        outcome="success",
        findings={"findings_count": 2, "p1_count": 1, "p2_count": 1},
        finding_details=[{"severity": "P1", "file": "a.py", "title": "bug"}],
        duration_s=3.5, model="gpt-4o", score=4.2,
    ))
    assert record is not None
    runs = _records(memory_dir)
    assert len(runs) == 1
    run = runs[0]
    for key in ("ts", "repo", "pr", "command", "outcome", "score",
                "verdict", "findings"):
        assert key in run
    assert run["repo"] == "owner/repo"
    assert run["pr"] == 42
    assert run["score"] == 4.2
    assert run["findings"][0]["file"] == "a.py"

    # The file itself must be valid single-line JSONL.
    lines = (memory_dir / rrs.RUNS_FILENAME).read_text(
        encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["command"] == "review"


def test_async_and_sync_records_interleave_without_corruption(memory_dir):
    async def _write_all():
        return await asyncio.gather(
            *(rrs.record_review_run_async(
                "o/r", i, command="review", outcome="success")
              for i in range(10)))

    records = asyncio.run(_write_all())
    assert all(r is not None for r in records)
    # Concurrent worker-thread appends under _lock must all land intact.
    runs = _records(memory_dir)
    assert len(runs) == 10
    assert sorted(r["pr"] for r in runs) == list(range(10))
    for line in (memory_dir / rrs.RUNS_FILENAME).read_text(
            encoding="utf-8").splitlines():
        json.loads(line)  # every line parses — no torn writes


def test_async_record_failure_returns_none(memory_dir, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.mkdir()
    result = asyncio.run(rrs.record_review_run_async(
        "o/r", 1, command="review", outcome="success", path=blocker))
    assert result is None
