"""Unit tests for the pr-agent.log size guard in pr_agent.log.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/log_rotation_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.log import (  # noqa: E402
    log_file_candidates,
    rotate_log_file,
    rotate_logs_once,
)


def test_no_rotation_under_cap(tmp_path):
    log = tmp_path / "pr-agent.log"
    log.write_text("x" * 100)
    assert rotate_log_file(str(log), max_bytes=1000, backup_count=2) is False
    assert log.read_text() == "x" * 100
    assert not (tmp_path / "pr-agent.log.1").exists()


def test_rotation_creates_backup_and_truncates_active(tmp_path):
    log = tmp_path / "pr-agent.log"
    log.write_text("A" * 500)
    assert rotate_log_file(str(log), max_bytes=100, backup_count=2) is True
    # Active path keeps its name and is truncated in place (same inode for
    # append-mode writers).
    assert log.read_text() == ""
    assert (tmp_path / "pr-agent.log.1").read_text() == "A" * 500


def test_backups_shift_and_oldest_dropped(tmp_path):
    log = tmp_path / "pr-agent.log"
    log.write_text("first")
    assert rotate_log_file(str(log), max_bytes=1, backup_count=2) is True
    log.write_text("second")
    assert rotate_log_file(str(log), max_bytes=1, backup_count=2) is True
    log.write_text("third")
    assert rotate_log_file(str(log), max_bytes=1, backup_count=2) is True
    assert (tmp_path / "pr-agent.log.1").read_text() == "third"
    assert (tmp_path / "pr-agent.log.2").read_text() == "second"
    # "first" was pushed out of the 2-backup window.
    assert not (tmp_path / "pr-agent.log.3").exists()


def test_missing_file_and_disabled_rotation(tmp_path):
    missing = tmp_path / "nope.log"
    assert rotate_log_file(str(missing), max_bytes=1, backup_count=1) is False
    log = tmp_path / "pr-agent.log"
    log.write_text("x" * 100)
    assert rotate_log_file(str(log), max_bytes=0, backup_count=1) is False
    assert log.stat().st_size == 100


def test_rotate_logs_once_only_touches_over_cap(tmp_path):
    big = tmp_path / "big.log"
    big.write_text("y" * 200)
    small = tmp_path / "small.log"
    small.write_text("z")
    rotated = rotate_logs_once(max_bytes=100, backup_count=1,
                               paths=[str(big), str(small), str(tmp_path / "absent.log")])
    assert rotated == 1
    assert big.read_text() == ""
    assert (tmp_path / "big.log.1").read_text() == "y" * 200
    assert small.read_text() == "z"


def test_log_file_candidates_include_env_and_defaults(monkeypatch):
    monkeypatch.setenv("AI_REVIEW_LOG_PATH", "/tmp/custom.log")
    candidates = log_file_candidates()
    assert candidates[0] == "/tmp/custom.log"
    assert "/opt/AI-Review/pr-agent.log" in candidates
