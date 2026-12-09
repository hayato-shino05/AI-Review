"""Unit tests for pr_agent.algo.run_details stage attribution (task C2).

Covers the ``stage_scope`` ContextVar, per-stage aggregation in
``RunDetails.stage_usage``, and ``PRReviewer._structured_review_snapshot``
emitting ``stage_tokens`` only when a stage recorded calls.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/run_details_test.py -v
"""
import sys
import types
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import run_details as rd  # noqa: E402
from pr_agent.tools import pr_reviewer  # noqa: E402


@pytest.fixture()
def details():
    return rd.init_run_details()


def _usage(prompt=10, completion=5, total=None):
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total if total is not None else prompt + completion,
    }


def test_record_ai_call_attributes_to_current_stage(details):
    with rd.stage_scope("review"):
        rd.record_ai_call(_usage(10, 5))
        rd.record_ai_call(_usage(1, 1))
    with rd.stage_scope("verify"):
        rd.record_ai_call(_usage(3, 2))

    review = details.stage_usage["review"]
    assert review["calls"] == 2
    assert review["prompt_tokens"] == 11
    assert review["completion_tokens"] == 6
    assert review["total_tokens"] == 17
    verify = details.stage_usage["verify"]
    assert verify["calls"] == 1
    assert verify["prompt_tokens"] == 3
    # Scalar aggregates still sum across stages.
    assert details.prompt_tokens == 14
    assert details.num_ai_calls == 3


def test_unset_stage_lands_in_default_bucket(details):
    rd.record_ai_call(_usage(2, 1))
    bucket = details.stage_usage[rd.DEFAULT_STAGE]
    assert bucket["calls"] == 1
    assert bucket["prompt_tokens"] == 2
    assert details.stage_token_breakdown()[rd.DEFAULT_STAGE]["calls"] == 1


def test_stage_scope_restores_previous_label(details):
    with rd.stage_scope("review"):
        with rd.stage_scope("verify"):
            rd.record_ai_call(_usage(1, 1))
        rd.record_ai_call(_usage(1, 1))
    rd.record_ai_call(_usage(1, 1))
    assert details.stage_usage["verify"]["calls"] == 1
    assert details.stage_usage["review"]["calls"] == 1
    assert details.stage_usage[rd.DEFAULT_STAGE]["calls"] == 1


def test_stage_scope_propagates_into_gather_children(details):
    import asyncio

    async def child():
        rd.record_ai_call(_usage(1, 1))

    async def main():
        with rd.stage_scope("review"):
            await asyncio.gather(child(), child())

    asyncio.run(main())
    assert details.stage_usage["review"]["calls"] == 2
    assert rd.DEFAULT_STAGE not in details.stage_usage


def test_init_run_details_resets_stage(details):
    with rd.stage_scope("review"):
        pass
    fresh = rd.init_run_details()
    rd.record_ai_call(_usage(1, 1))
    assert rd.DEFAULT_STAGE in fresh.stage_usage
    assert "review" not in fresh.stage_usage


def test_stage_token_breakdown_empty_and_copies(details):
    assert details.stage_token_breakdown() == {}
    with rd.stage_scope("review"):
        rd.record_ai_call(_usage(1, 1))
    out = details.stage_token_breakdown()
    out["review"]["calls"] = 99
    assert details.stage_usage["review"]["calls"] == 1


def _snapshot_reviewer():
    r = pr_reviewer.PRReviewer.__new__(pr_reviewer.PRReviewer)
    r.git_provider = types.SimpleNamespace()
    r.remaining_files_list = []
    r.partial_files_list = []
    return r


def test_structured_snapshot_omits_stage_tokens_when_empty(details):
    snap = _snapshot_reviewer()._structured_review_snapshot({"review": {}})
    assert "stage_tokens" not in snap
    assert snap["usage"] == {}
    assert snap["coverage"] == {
        "files_not_reviewed": [], "files_partially_reviewed": []}


def test_structured_snapshot_emits_stage_tokens(details):
    with rd.stage_scope("review"):
        rd.record_ai_call(_usage(10, 5, total=20))
    with rd.stage_scope("verify"):
        rd.record_ai_call(_usage(3, 2))
    snap = _snapshot_reviewer()._structured_review_snapshot({"review": {}})
    assert snap["stage_tokens"]["review"]["prompt_tokens"] == 10
    assert snap["stage_tokens"]["review"]["total_tokens"] == 20
    assert snap["stage_tokens"]["verify"]["completion_tokens"] == 2
    # Shape accepted by evals.runner._extract_stage_tokens.
    from evals import runner as eval_runner
    extracted = eval_runner._extract_stage_tokens(snap)
    assert extracted["review"]["total_tokens"] == 20
    assert extracted["verify"]["prompt_tokens"] == 3


def test_verify_review_findings_runs_under_verify_stage(details, monkeypatch):
    import pr_agent.algo.crossfile_context as crossfile
    import pr_agent.algo.verifier_repo_context as verifier_ctx

    monkeypatch.setattr(crossfile, "collect_crossfile_context", lambda *a, **k: "")
    monkeypatch.setattr(verifier_ctx, "collect_verifier_repo_context", lambda *a, **k: "")
    monkeypatch.setattr(pr_reviewer, "_finding_verification_enabled", lambda cfg: True)

    def fake_verify(issues, diff, **kwargs):
        rd.record_ai_call(_usage(4, 2))
        return types.SimpleNamespace(
            kept=list(issues), verdicts=[], stats={"total": 1}, error=None)

    monkeypatch.setattr(pr_reviewer, "verify_findings", fake_verify)

    r = pr_reviewer.PRReviewer.__new__(pr_reviewer.PRReviewer)
    r.git_provider = types.SimpleNamespace()
    r.patches_diff = "diff --git a/x b/x\n"
    r.ai_handler = None
    issue = {"issue_header": "Bug", "issue_content": "broken"}
    data = {"review": {"key_issues_to_review": [issue]}}
    r._verify_review_findings(data)

    assert details.stage_usage["verify"]["calls"] == 1
    assert details.stage_usage["verify"]["prompt_tokens"] == 4
    assert rd.DEFAULT_STAGE not in details.stage_usage
