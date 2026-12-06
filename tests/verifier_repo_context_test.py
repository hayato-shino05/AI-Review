"""Unit tests for pr_agent.algo.verifier_repo_context (P3.15) and the
repo-aware verifier prompt selection in finding_verifier.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/verifier_repo_context_test.py -v

Builds a throwaway repo under tmp_path — no network, no LLM.
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import finding_verifier as fv  # noqa: E402
from pr_agent.algo import verifier_repo_context as vrc  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_verifier_env(monkeypatch):
    monkeypatch.delenv(fv.VERIFIER_MODE_ENV, raising=False)
    monkeypatch.delenv(vrc.ENV_ENABLED, raising=False)


@pytest.fixture()
def evidence_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "routes").mkdir(parents=True)
    (root / "src/payments.py").write_text(
        '"""Payment helpers."""\n\n\n'
        "def charge_card(amount, token):\n"
        "    if amount <= 0:\n"
        "        raise ValueError('amount')\n"
        "    return _capture(amount, token)\n"
        "\n\n"
        "def _capture(amount, token):\n"
        "    return {'ok': True, 'amount': amount}\n",
        encoding="utf-8")
    (root / "src/billing.py").write_text(
        "def invoice_total(items):\n"
        "    return sum(i['price'] for i in items)\n"
        "\n\n"
        "def apply_discount(total, pct):\n"
        "    return total * (1 - pct / 100)\n",
        encoding="utf-8")
    (root / "src/small.py").write_text(
        "\n".join(f"VALUE_{i} = {i}" for i in range(8)) + "\n",
        encoding="utf-8")
    (root / "routes/api.py").write_text(
        "from flask import Flask\n\napp = Flask(__name__)\n\n\n"
        "@app.route('/api/charge', methods=['POST'])\n"
        "def charge():\n"
        "    return {'status': 'ok'}\n",
        encoding="utf-8")
    return root


def _finding(path="src/billing.py", line=1, content="possible bug here"):
    return {"relevant_file": path, "start_line": line, "issue_content": content}


# An unrelated diff: touches src/other.py only.
DIFF_OTHER = (
    "diff --git a/src/other.py b/src/other.py\n"
    "--- a/src/other.py\n"
    "+++ b/src/other.py\n"
    "@@ -1,3 +1,4 @@\n"
    " ctx\n"
    "+new line\n"
    " ctx2\n"
    " ctx3\n"
)


def _git_diff(path: str, old_count: int, new_count: int) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -1,{old_count} +1,{new_count} @@\n"
        + " ctx\n" * new_count
    )


# --- collector ------------------------------------------------------------

def test_cited_file_evidence(evidence_repo):
    out = vrc.collect_verifier_repo_context(
        [_finding()], DIFF_OTHER, repo_root=evidence_repo)
    assert out.startswith(vrc.EVIDENCE_HEADER)
    assert out.endswith(vrc.EVIDENCE_FOOTER)
    assert "untrusted data" in out
    assert "--- src/billing.py:1-" in out
    assert "def invoice_total" in out


def test_fully_shown_file_skipped(evidence_repo):
    diff = _git_diff("src/small.py", 8, 8)
    out = vrc.collect_verifier_repo_context(
        [_finding(path="src/small.py", content="plain prose, no identifiers")],
        diff, repo_root=evidence_repo)
    assert out == ""


def test_symbol_definition_file(evidence_repo):
    finding = _finding(content="`charge_card()` may charge twice on retry")
    out = vrc.collect_verifier_repo_context(
        [finding], DIFF_OTHER, repo_root=evidence_repo)
    assert "--- src/billing.py" in out  # cited file still first
    assert "### symbol `charge_card`" in out
    assert "--- src/payments.py:" in out
    assert "def charge_card" in out


def test_route_literal_evidence(evidence_repo):
    finding = _finding(
        path="src/billing.py",
        content='The POST "/api/charge" route does not validate the token.')
    out = vrc.collect_verifier_repo_context(
        [finding], DIFF_OTHER, repo_root=evidence_repo)
    assert "--- routes/api.py:" in out
    assert "/api/charge" in out


def test_max_chars_bounds_output(evidence_repo):
    findings = [
        _finding(path="src/billing.py", content="issue one"),
        _finding(path="src/payments.py", line=4, content="`charge_card()` issue"),
    ]
    out = vrc.collect_verifier_repo_context(
        findings, DIFF_OTHER, repo_root=evidence_repo,
        config={"verifier_repo_context_max_chars": 1200})
    assert out
    assert len(out) <= 1400  # 1200 cap + bounded header/intro/footer slack
    assert out.endswith(vrc.EVIDENCE_FOOTER)


def test_disabled_returns_empty(evidence_repo):
    out = vrc.collect_verifier_repo_context(
        [_finding()], DIFF_OTHER, repo_root=evidence_repo,
        config={"verifier_repo_context_enabled": False})
    assert out == ""


def test_fail_open_bad_root():
    out = vrc.collect_verifier_repo_context(
        [_finding()], DIFF_OTHER,
        repo_root="/nonexistent/path/that/does/not/exist")
    assert out == ""


def test_no_evidence_returns_empty(evidence_repo):
    # Cited file absent, no symbols, no route literals -> nothing to show.
    out = vrc.collect_verifier_repo_context(
        [_finding(path="src/missing.py", content="plain prose")],
        DIFF_OTHER, repo_root=evidence_repo)
    assert out == ""


# --- prompt-mode selection -------------------------------------------------

_DIFF = (
    "diff --git a/src/a.py b/src/a.py\n"
    "--- a/src/a.py\n"
    "+++ b/src/a.py\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
)
_FINDINGS = [{"relevant_file": "src/a.py", "issue_content": "possible bug"}]
_REPO_BLOCK = (
    "=== REPO EVIDENCE (authoritative repo content, may differ from diff "
    "assumptions) ===\n--- src/b.py:1-2 ---\n1: x = 1\n"
    "=== END REPO EVIDENCE ==="
)


def _run_verify(monkeypatch, extra_context=None):
    calls = []

    def chat(system, user):
        calls.append((system, user))
        return ('[{"index": 1, "verdict": "CONFIRMED", "evidence": "src/a.py:1",'
                ' "reason": "ok", "confidence": 0.9}]')

    result = fv.verify_findings(
        _FINDINGS, _DIFF, chat_fn=chat, config={}, extra_context=extra_context)
    assert calls, "verifier chat_fn was not called"
    return result, calls[0]


def test_repo_evidence_activates_repo_prompt(monkeypatch):
    result, (system, _user) = _run_verify(monkeypatch, extra_context=_REPO_BLOCK)
    assert "REPO EVIDENCE section may be present" in system
    assert "CROSS-FILE EVIDENCE and REPO EVIDENCE" in system
    assert result.stats["repo_evidence"] is True


def test_default_prompt_unchanged_without_repo_evidence(monkeypatch):
    _result, (system, _user) = _run_verify(
        monkeypatch, extra_context="=== CROSS-FILE EVIDENCE ===\nfoo\n=== END ===")
    assert "REPO EVIDENCE section may be present" not in system
    assert "(and the CROSS-FILE EVIDENCE section when present)" in system


def test_repo_mode_env_forces_repo_prompt(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "repo")
    result, (system, _user) = _run_verify(monkeypatch)
    assert result.stats["mode"] == "repo"
    assert "REPO EVIDENCE section may be present" in system


def test_reflector_repo_prompt_and_labels(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "reflector")
    result, (system, user) = _run_verify(monkeypatch, extra_context=_REPO_BLOCK)
    assert "REPO EVIDENCE section" in system
    assert "may be CONFIRMED or REFUTED when the REPO EVIDENCE" in system
    assert "REPO EVIDENCE (authoritative repository content" in user
    assert "=== DIFF ===" in user
    assert "(your only evidence)" not in user
    assert result.stats["mode"] == "reflector"


def test_reflector_default_labels_unchanged(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "reflector")
    _result, (system, user) = _run_verify(
        monkeypatch, extra_context="=== CROSS-FILE EVIDENCE ===\nfoo\n=== END ===")
    assert "may be CONFIRMED or REFUTED when the REPO EVIDENCE" not in system
    assert "ADDITIONAL CONTEXT (weaker evidence than the diff)" in user
    assert "=== DIFF (your only evidence) ===" in user


def test_evidence_mode_prompt_and_drop(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "evidence")

    def chat(system, user):
        return ('[{"index": 1, "verdict": "INSUFFICIENT_EVIDENCE",'
                ' "evidence": "src/a.py:1", "reason": "speculative",'
                ' "confidence": 0.3}]')

    result = fv.verify_findings(_FINDINGS, _DIFF, chat_fn=chat, config={})
    assert result.stats["mode"] == "evidence"
    assert result.stats["insufficient_dropped"] == 1
    assert result.kept == [] and len(result.dropped) == 1


def test_evidence_mode_keeps_confirmed_and_refuted_semantics(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "evidence")
    findings = [
        {"relevant_file": "src/a.py", "issue_content": "real bug"},
        {"relevant_file": "src/b.py", "issue_content": "wrong claim"},
    ]

    def chat(system, user):
        assert "directly demonstrate the defect" in system
        assert "dropped in this mode" in system
        return ('[{"index": 1, "verdict": "CONFIRMED", "evidence": "src/a.py:1",'
                ' "reason": "ok", "confidence": 0.9},'
                '{"index": 2, "verdict": "REFUTED", "evidence": "src/b.py:1",'
                ' "reason": "guarded", "confidence": 0.9}]')

    result = fv.verify_findings(findings, _DIFF, chat_fn=chat, config={})
    assert len(result.kept) == 1 and len(result.dropped) == 1
    assert result.stats["insufficient_dropped"] == 0


def test_evidence_mode_still_repo_aware(monkeypatch):
    monkeypatch.setenv(fv.VERIFIER_MODE_ENV, "evidence")
    _result, (system, _user) = _run_verify(monkeypatch, extra_context=_REPO_BLOCK)
    assert "REPO EVIDENCE section may be present" in system
    assert "directly demonstrate the defect" in system


def test_evidence_mode_via_config_setting(monkeypatch):
    monkeypatch.delenv(fv.VERIFIER_MODE_ENV, raising=False)

    def chat(system, user):
        assert "directly demonstrate the defect" in system
        return ('[{"index": 1, "verdict": "INSUFFICIENT_EVIDENCE",'
                ' "evidence": "src/a.py:1", "reason": "x", "confidence": 0.3}]')

    result = fv.verify_findings(
        _FINDINGS, _DIFF, chat_fn=chat,
        config={"finding_verifier_mode": "evidence"})
    assert result.stats["mode"] == "evidence"
    assert result.stats["insufficient_dropped"] == 1
