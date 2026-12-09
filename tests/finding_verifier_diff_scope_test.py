"""Unit tests for per-batch diff scoping in finding_verifier (P0.2).

Each verifier batch should receive only the diff file sections its findings
reference, with a full-diff fallback whenever scoping cannot be proven safe.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/finding_verifier_diff_scope_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import finding_verifier as fv  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_verifier_env(monkeypatch):
    monkeypatch.delenv(fv.VERIFIER_MODE_ENV, raising=False)


def _section(path: str, marker: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1,2 +1,2 @@\n"
        " ctx\n"
        f"-{marker}_old\n"
        f"+{marker}_new\n"
    )


DIFF_TWO_FILES = _section("src/alpha.py", "alpha") + _section("src/beta.py", "beta")


def _finding(path=None, line=1, content="possible bug here"):
    f = {"issue_content": content}
    if path is not None:
        f["relevant_file"] = path
    return f


def _chat_returning_all_confirmed(calls):
    def chat(system, user):
        calls.append(user)
        # Indices are 1-based per batch; emit enough verdicts for any batch.
        return ('[{"index": 1, "verdict": "CONFIRMED", "evidence": "x:1",'
                ' "reason": "ok", "confidence": 0.9},'
                '{"index": 2, "verdict": "CONFIRMED", "evidence": "x:1",'
                ' "reason": "ok", "confidence": 0.9}]')
    return chat


# --- _scope_diff_for_findings (unit) ---

def test_scope_keeps_only_referenced_file_section():
    scoped = fv._scope_diff_for_findings(
        DIFF_TWO_FILES, [_finding("src/alpha.py")])
    assert "alpha_new" in scoped
    assert "beta_new" not in scoped
    assert scoped.startswith("diff --git a/src/alpha.py")


def test_scope_missing_file_info_falls_back_to_full():
    assert fv._scope_diff_for_findings(DIFF_TWO_FILES, [_finding(None)]) == DIFF_TWO_FILES
    assert fv._scope_diff_for_findings(DIFF_TWO_FILES, []) == DIFF_TWO_FILES


def test_scope_no_matching_section_falls_back_to_full():
    scoped = fv._scope_diff_for_findings(
        DIFF_TWO_FILES, [_finding("src/gamma.py")])
    assert scoped == DIFF_TWO_FILES


def test_scope_near_full_result_falls_back():
    # alpha section is ~95% of the diff; scoping cannot pay off -> full diff.
    big_alpha = _section("src/alpha.py", "alpha") + "".join(
        f"+padding line {i}\n" for i in range(200))
    tiny_beta = _section("src/beta.py", "beta")
    diff = big_alpha + tiny_beta
    assert fv._scope_diff_for_findings(diff, [_finding("src/alpha.py")]) == diff


def test_scope_unstructured_diff_falls_back():
    plain = "@@ -1 +1 @@\n-old\n+new\n"
    assert fv._scope_diff_for_findings(plain, [_finding("src/alpha.py")]) == plain


def test_scope_normalized_list_format():
    normalized = fv._normalize_diff_context([
        {"filename": "src/alpha.py", "patch": "@@ -1 +1 @@\n-a\n+b\n"},
        {"filename": "src/beta.py", "patch": "@@ -1 +1 @@\n-c\n+d\n"},
    ])
    scoped = fv._scope_diff_for_findings(normalized, [_finding("src/alpha.py")])
    assert "src/alpha.py" in scoped
    assert "src/beta.py" not in scoped


# --- verify_findings integration (per-batch prompts) ---

def test_each_batch_gets_only_its_files_diff():
    calls = []
    findings = [
        _finding("src/alpha.py", content="alpha bug"),
        _finding("src/beta.py", content="beta bug"),
    ]
    result = fv.verify_findings(
        findings, DIFF_TWO_FILES, chat_fn=_chat_returning_all_confirmed(calls),
        config={}, batch_size=1)
    assert len(calls) == 2
    assert result.stats["diff_scoped_batches"] == 2
    # Batch 1 (alpha finding): alpha section present, beta section absent.
    assert "alpha_new" in calls[0] and "beta_new" not in calls[0]
    # Batch 2 (beta finding): beta section present, alpha section absent.
    assert "beta_new" in calls[1] and "alpha_new" not in calls[1]


def test_batch_with_pathless_finding_gets_full_diff():
    calls = []
    findings = [
        _finding("src/alpha.py", content="alpha bug"),
        _finding(None, content="no location"),
    ]
    fv.verify_findings(
        findings, DIFF_TWO_FILES, chat_fn=_chat_returning_all_confirmed(calls),
        config={}, batch_size=2)
    assert len(calls) == 1
    assert "alpha_new" in calls[0] and "beta_new" in calls[0]


def test_reflector_mode_also_gets_scoped_diff(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "reflector")
    calls = []
    fv.verify_findings(
        [_finding("src/alpha.py")], DIFF_TWO_FILES,
        chat_fn=_chat_returning_all_confirmed(calls), config={}, batch_size=1)
    assert len(calls) == 1
    assert "alpha_new" in calls[0] and "beta_new" not in calls[0]


def test_list_diff_context_still_verifies(monkeypatch):
    calls = []
    diff_list = [
        {"filename": "src/alpha.py", "patch": "@@ -1 +1 @@\n-old\n+new_alpha\n"},
        {"filename": "src/beta.py", "patch": "@@ -1 +1 @@\n-old\n+new_beta\n"},
    ]
    fv.verify_findings(
        [_finding("src/alpha.py")], diff_list,
        chat_fn=_chat_returning_all_confirmed(calls), config={})
    assert len(calls) == 1
    assert "new_alpha" in calls[0]
    assert "new_beta" not in calls[0]
