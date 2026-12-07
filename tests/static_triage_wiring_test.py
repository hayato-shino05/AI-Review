"""Unit tests for the static-triage wiring in PRReviewer._apply_static_triage.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/test_static_triage_wiring.py -v

The real-linter test needs `ruff` (and optionally `bandit`) on PATH; the
mocked tests do not.
"""
import os
import shutil
import sys
import types
from pathlib import Path

import pytest

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)
# venv bin holds ruff/bandit installed for this proof; PATH is what
# static_triage._detect_tools searches. Resolve repo-relative so the
# path survives checkout location changes.
_VENV_BIN = os.path.join(REPO, "venv", "bin")
if os.path.isdir(_VENV_BIN):
    os.environ["PATH"] = _VENV_BIN + os.pathsep + os.environ.get("PATH", "")


from pr_agent.algo import static_triage  # noqa: E402
from pr_agent.tools import pr_reviewer  # noqa: E402


def _reviewer(files):
    r = pr_reviewer.PRReviewer.__new__(pr_reviewer.PRReviewer)
    r.git_provider = types.SimpleNamespace(get_diff_files=lambda: files)
    return r


def _data(issues):
    return {"review": {"key_issues_to_review": issues}}


PY_FILE = {
    "filename": "pkg/foo.py",
    "head_file": "import os\n\nx = 1\nprint(x)\n",
    "head_file_is_complete": True,
    "language": "python",
}

MATCHING_ISSUE = {
    "relevant_file": "pkg/foo.py",
    "issue_header": "Unused import",
    "issue_content": "The import os is unused and should be removed.",
    "start_line": 1,
    "end_line": 1,
}

OTHER_FILE_ISSUE = {
    "relevant_file": "pkg/bar.py",
    "issue_header": "Possible Bug",
    "issue_content": "Something else entirely unrelated to imports.",
    "start_line": 10,
    "end_line": 12,
}


def _enable(monkeypatch):
    monkeypatch.setenv("SHINO_STATIC_TRIAGE", "1")
    monkeypatch.delenv("SHINO_STATIC_TRIAGE_TOOLS", raising=False)


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("SHINO_STATIC_TRIAGE", raising=False)
    data = _data([dict(MATCHING_ISSUE)])
    _reviewer([PY_FILE])._apply_static_triage(data)
    assert "static_triage_corroboration" not in data["review"]["key_issues_to_review"][0]


@pytest.mark.skipif(shutil.which("ruff") is None,
                    reason="ruff not on PATH")
def test_enabled_real_linter_match(monkeypatch):
    _enable(monkeypatch)
    issues = [dict(MATCHING_ISSUE), dict(OTHER_FILE_ISSUE)]
    reviewer = _reviewer([PY_FILE])
    data = _data(issues)
    reviewer._apply_static_triage(data)

    result = reviewer._static_triage_result
    assert result.enabled and result.findings, "ruff should flag the unused import"
    assert any(f.source_tool == "ruff" and f.rule_id == "F401" for f in result.findings)

    got = data["review"]["key_issues_to_review"]
    assert "static_triage_corroboration" in got[0]
    corr = got[0]["static_triage_corroboration"]
    assert "ruff" in corr["matched_by"]
    assert any("F401" in e for e in corr["evidence"])
    # unrelated finding untouched
    assert "static_triage_corroboration" not in got[1]


def test_mocked_triage_output(monkeypatch):
    """Verify the annotation path with fabricated triage output (no linter)."""
    _enable(monkeypatch)
    fake = static_triage.TriageResult(enabled=True)
    fake.findings = [
        static_triage.StaticFinding(
            path="pkg/foo.py", line=1, column=8, severity="error",
            rule_id="F401", message="`os` imported but unused",
            source_tool="ruff"),
        static_triage.StaticFinding(
            path="pkg/foo.py", line=30, column=0, severity="warning",
            rule_id="X", message="completely different thing",
            source_tool="ruff"),
    ]
    monkeypatch.setattr(static_triage, "triage_changed_files",
                        lambda files, cfg: fake)
    monkeypatch.setattr(static_triage, "_detect_tools", lambda req=None: ["ruff"])

    data = _data([dict(MATCHING_ISSUE)])
    reviewer = _reviewer([PY_FILE])
    reviewer._apply_static_triage(data)

    corr = data["review"]["key_issues_to_review"][0]["static_triage_corroboration"]
    assert corr["matched_by"] == ["ruff"]
    assert len(corr["evidence"]) == 1  # only the F401 finding matched
    assert "F401" in corr["evidence"][0]


def test_enabled_via_config_flag(monkeypatch):
    """[pr_reviewer].static_triage_enabled=true enables without the env var."""
    monkeypatch.delenv("SHINO_STATIC_TRIAGE", raising=False)
    from pr_agent.config_loader import get_settings
    fake = static_triage.TriageResult(enabled=True)
    fake.findings = [
        static_triage.StaticFinding(
            path="pkg/foo.py", line=1, column=8, severity="error",
            rule_id="F401", message="`os` imported but unused",
            source_tool="ruff"),
    ]
    monkeypatch.setattr(static_triage, "triage_changed_files",
                        lambda files, cfg: fake)
    get_settings().set("pr_reviewer.static_triage_enabled", True)
    try:
        data = _data([dict(MATCHING_ISSUE)])
        _reviewer([PY_FILE])._apply_static_triage(data)
        assert "static_triage_corroboration" in data["review"]["key_issues_to_review"][0]
    finally:
        get_settings().set("pr_reviewer.static_triage_enabled", False)


def test_no_findings_no_annotation(monkeypatch):
    _enable(monkeypatch)
    empty = static_triage.TriageResult(enabled=True)
    monkeypatch.setattr(static_triage, "triage_changed_files",
                        lambda files, cfg: empty)
    data = _data([dict(MATCHING_ISSUE)])
    reviewer = _reviewer([PY_FILE])
    reviewer._apply_static_triage(data)
    assert "static_triage_corroboration" not in data["review"]["key_issues_to_review"][0]


def test_triage_exception_fails_open(monkeypatch):
    _enable(monkeypatch)

    def boom(files, cfg):
        raise RuntimeError("linter exploded")

    monkeypatch.setattr(static_triage, "triage_changed_files", boom)
    data = _data([dict(MATCHING_ISSUE)])
    reviewer = _reviewer([PY_FILE])
    reviewer._apply_static_triage(data)  # must not raise
    assert "static_triage_corroboration" not in data["review"]["key_issues_to_review"][0]
