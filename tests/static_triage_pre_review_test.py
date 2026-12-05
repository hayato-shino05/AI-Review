"""Unit tests for the pre-review static-triage context injection.

Covers ``static_triage.format_context_block`` and
``PRReviewer._attach_static_triage_context`` / the shared-run cache that
``_apply_static_triage`` reuses.  No real linters required — triage is mocked.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/static_triage_pre_review_test.py -v
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo import static_triage  # noqa: E402
from pr_agent.tools import pr_reviewer  # noqa: E402


PY_FILE = {
    "filename": "pkg/foo.py",
    "head_file": "import os\n\nprint(1)\n",
    "head_file_is_complete": True,
    "language": "python",
}


def _finding(path="pkg/foo.py", line=1, severity="error", rule="F401",
             msg="`os` imported but unused", tool="ruff"):
    return static_triage.StaticFinding(
        path=path, line=line, column=8, severity=severity,
        rule_id=rule, message=msg, source_tool=tool)


def _result(findings, enabled=True):
    r = static_triage.TriageResult(enabled=enabled)
    r.findings = list(findings)
    r.tools_used = ["ruff"]
    r.files_linted = 1
    return r


def _reviewer(files=None):
    r = pr_reviewer.PRReviewer.__new__(pr_reviewer.PRReviewer)
    r.git_provider = types.SimpleNamespace(
        get_diff_files=lambda: files if files is not None else [PY_FILE])
    r.vars = {"repo_context": "EXISTING CONTEXT"}
    r._static_triage_result = None
    return r


def _enable(monkeypatch):
    monkeypatch.setenv("SHINO_STATIC_TRIAGE", "1")
    monkeypatch.delenv("SHINO_REPO_KNOWLEDGE_ROOT", raising=False)


# ---------------------------------------------------------------------------
# format_context_block
# ---------------------------------------------------------------------------

def test_context_block_disabled_returns_empty():
    assert static_triage.format_context_block(_result([_finding()], enabled=False)) == ""
    assert static_triage.format_context_block(None) == ""
    assert static_triage.format_context_block(_result([])) == ""


def test_context_block_top_n_and_ordering():
    findings = [_finding(line=i, severity="info", rule=f"I{i}") for i in range(1, 15)]
    findings.append(_finding(line=99, severity="error", rule="E999", msg="bad"))
    block = static_triage.format_context_block(_result(findings), max_findings=10)
    assert block.startswith("<STATIC_ANALYSIS_FINDINGS>")
    assert block.rstrip().endswith("</STATIC_ANALYSIS_FINDINGS>")
    lines = [l for l in block.splitlines() if l.startswith("pkg/")]
    assert len(lines) == 10
    # errors sort first
    assert "E999" in lines[0]


def test_context_block_char_cap():
    findings = [_finding(line=i, msg="x" * 400) for i in range(1, 10)]
    block = static_triage.format_context_block(_result(findings), max_chars=600)
    assert len(block) <= 700  # cap + notice + closing delimiter slack
    assert block.rstrip().endswith("</STATIC_ANALYSIS_FINDINGS>")


# ---------------------------------------------------------------------------
# _attach_static_triage_context
# ---------------------------------------------------------------------------

def test_attach_disabled_is_noop(monkeypatch):
    monkeypatch.delenv("SHINO_STATIC_TRIAGE", raising=False)
    called = []
    monkeypatch.setattr(static_triage, "triage_changed_files",
                        lambda files, cfg: called.append(1) or _result([]))
    r = _reviewer()
    r._attach_static_triage_context()
    assert r.vars["repo_context"] == "EXISTING CONTEXT"
    assert not called


def test_attach_enabled_injects_block_and_caps_budget(monkeypatch):
    _enable(monkeypatch)
    seen = {}

    def fake(files, cfg):
        seen["budget"] = cfg.total_budget_s
        return _result([_finding()])

    monkeypatch.setattr(static_triage, "triage_changed_files", fake)
    r = _reviewer()
    r._attach_static_triage_context()

    assert seen["budget"] <= 30.0
    ctx = r.vars["repo_context"]
    assert "EXISTING CONTEXT" in ctx
    assert "<STATIC_ANALYSIS_FINDINGS>" in ctx
    assert "F401" in ctx
    assert r._static_triage_result is not None
    assert r._static_triage_result.findings


def test_attach_idempotent_across_attempts(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(static_triage, "triage_changed_files",
                        lambda files, cfg: _result([_finding()]))
    r = _reviewer()
    r._attach_static_triage_context()
    r._attach_static_triage_context()  # second model-fallback attempt
    ctx = r.vars["repo_context"]
    assert ctx.count("<STATIC_ANALYSIS_FINDINGS>") == 1


def test_attach_empty_findings_no_block(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(static_triage, "triage_changed_files",
                        lambda files, cfg: _result([]))
    r = _reviewer()
    r._attach_static_triage_context()
    assert "STATIC_ANALYSIS_FINDINGS" not in r.vars["repo_context"]


def test_attach_exception_fails_open(monkeypatch):
    _enable(monkeypatch)

    def boom(files, cfg):
        raise RuntimeError("linter exploded")

    monkeypatch.setattr(static_triage, "triage_changed_files", boom)
    r = _reviewer()
    r._attach_static_triage_context()  # must not raise
    assert r.vars["repo_context"] == "EXISTING CONTEXT"


def test_pre_review_run_reused_by_post_review(monkeypatch):
    """Linters run once: _apply_static_triage reuses the cached TriageResult."""
    _enable(monkeypatch)
    calls = []

    def fake(files, cfg):
        calls.append(cfg)
        return _result([_finding()])

    monkeypatch.setattr(static_triage, "triage_changed_files", fake)
    r = _reviewer()
    r._attach_static_triage_context()
    assert len(calls) == 1

    data = {"review": {"key_issues_to_review": [{
        "relevant_file": "pkg/foo.py",
        "issue_header": "Unused import",
        "issue_content": "The import os is unused and should be removed.",
        "start_line": 1,
        "end_line": 1,
    }]}}
    r._apply_static_triage(data)
    assert len(calls) == 1  # no second linter run
    issue = data["review"]["key_issues_to_review"][0]
    assert "static_triage_corroboration" in issue
