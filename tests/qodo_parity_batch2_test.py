"""Unit tests for the second Qodo-parity batch.

Covers: .shino-review.json keys (autoEffort, mergeRiskLabels,
publishInProgressComment, notifyOnReReview, showPreviousReviews,
findingSections), the autoEffort preset picker and its github_app wiring,
merge-risk label banding + publish logic, findingSections rendering in
_build_key_issue_comment, and review_run_store.recent_runs_for_pr.

Pure functions and stub providers only — no network, no LLM.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import repo_review_config as rrc  # noqa: E402
from pr_agent.algo import review_run_store as rrs  # noqa: E402
from pr_agent.servers import github_app as ga  # noqa: E402
from pr_agent.tools import pr_reviewer as pr  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_rrc_cache():
    rrc.clear_cache()
    yield
    rrc.clear_cache()


# ---------------------------------------------------------------------------
# config sanitizing: new keys
# ---------------------------------------------------------------------------

def test_sanitize_new_bool_keys():
    cfg = rrc._sanitize({
        "autoEffort": True,
        "mergeRiskLabels": True,
        "publishInProgressComment": True,
        "notifyOnReReview": False,
        "showPreviousReviews": True,
    })
    assert cfg["autoEffort"] is True
    assert cfg["mergeRiskLabels"] is True
    assert cfg["publishInProgressComment"] is True
    assert cfg["notifyOnReReview"] is False
    assert cfg["showPreviousReviews"] is True


def test_sanitize_new_keys_reject_non_bool():
    cfg = rrc._sanitize({
        "autoEffort": "yes", "mergeRiskLabels": 1,
        "publishInProgressComment": None, "notifyOnReReview": "false",
        "showPreviousReviews": [],
    })
    for key in ("autoEffort", "mergeRiskLabels", "publishInProgressComment",
                "notifyOnReReview", "showPreviousReviews"):
        assert key not in cfg


def test_sanitize_finding_sections():
    cfg = rrc._sanitize({"findingSections": {
        "description": False, "code": True, "recommendation": False,
        "bogus": False, "extra": "x"}})
    assert cfg["findingSections"] == {
        "description": False, "code": True, "recommendation": False}
    # Non-dict and non-bool values are dropped.
    assert "findingSections" not in rrc._sanitize({"findingSections": "no"})
    assert rrc._sanitize({"findingSections": {"description": "no"}})[
        "findingSections"] == {}


# ---------------------------------------------------------------------------
# auto_effort_preset boundaries
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("lines,files,expected", [
    (0, 0, "fast"),
    (199, 4, "fast"),
    (199, 5, "standard"),      # files boundary: <5 required
    (200, 4, "standard"),      # lines boundary: <200 required
    (150, 20, "deep"),         # large files wins over small lines
    (801, 1, "deep"),
    (800, 15, "standard"),     # both large boundaries are strict >
    (801, 16, "deep"),
    (500, 10, "standard"),
    (None, 3, "standard"),     # unmeasurable lines cannot confirm small
    (None, 16, "deep"),        # but files alone can confirm large
    (150, None, "standard"),
    (900, None, "deep"),
    (None, None, "standard"),
    (True, 3, "standard"),     # bool is not a size
    (150.0, 3, "standard"),    # non-int rejected
    ("150", 3, "standard"),
])
def test_auto_effort_preset_boundaries(lines, files, expected):
    assert rrc.auto_effort_preset(lines, files) == expected


# ---------------------------------------------------------------------------
# github_app auto-effort wiring (no network)
# ---------------------------------------------------------------------------

class _SizeProvider:
    def __init__(self, pr_attrs=None, file_names=None, file_names_error=False):
        self.pr = SimpleNamespace(**(pr_attrs or {}))
        self._file_names = file_names or []
        self._file_names_error = file_names_error
        self.file_name_calls = 0

    def get_pr_file_names(self):
        self.file_name_calls += 1
        if self._file_names_error:
            raise RuntimeError("boom")
        return self._file_names


def test_pr_size_from_pr_attrs():
    provider = _SizeProvider(pr_attrs={
        "additions": 120, "deletions": 80, "changed_files": 4})
    assert ga._pr_size_for_auto_effort(provider) == (200, 4)
    assert provider.file_name_calls == 0  # payload attrs are free


def test_pr_size_falls_back_to_file_names():
    provider = _SizeProvider(pr_attrs={"additions": 10, "deletions": 5},
                             file_names=["a", "b", "c"])
    assert ga._pr_size_for_auto_effort(provider) == (15, 3)
    assert provider.file_name_calls == 1


def test_pr_size_fail_open():
    provider = _SizeProvider(pr_attrs={}, file_names_error=True)
    assert ga._pr_size_for_auto_effort(provider) == (None, None)
    provider2 = _SizeProvider(pr_attrs={"additions": "x"}, file_names=["a"] * 20)
    assert ga._pr_size_for_auto_effort(provider2) == (None, 20)


def test_auto_effort_preset_args_gating():
    provider = _SizeProvider(pr_attrs={
        "additions": 10, "deletions": 5, "changed_files": 2})
    # Feature off -> no args, no provider reads.
    assert ga._auto_effort_preset_args(provider, {}) == []
    assert ga._auto_effort_preset_args(provider, {"autoEffort": False}) == []
    # Small PR -> fast preset args.
    args = ga._auto_effort_preset_args(provider, {"autoEffort": True})
    assert "--pr_reviewer.num_max_findings=2" in args
    assert "--pr_reviewer.finding_confidence_threshold=0.75" in args
    # Large PR -> deep preset args.
    big = _SizeProvider(pr_attrs={
        "additions": 900, "deletions": 0, "changed_files": 1})
    args = ga._auto_effort_preset_args(big, {"autoEffort": True})
    assert "--pr_reviewer.num_max_findings=6" in args
    assert "--pr_reviewer.finding_confidence_threshold=0.5" in args
    # Standard size -> no override.
    mid = _SizeProvider(pr_attrs={
        "additions": 300, "deletions": 100, "changed_files": 8})
    assert ga._auto_effort_preset_args(mid, {"autoEffort": True}) == []


def test_inject_review_preset_args():
    args = ["--pr_reviewer.num_max_findings=2",
            "--pr_reviewer.finding_confidence_threshold=0.75"]
    out = ga._inject_review_preset_args("/review", args)
    assert out.startswith("/review --pr_reviewer.num_max_findings=2")
    assert out.endswith("--pr_reviewer.finding_confidence_threshold=0.75")
    # Extra args are preserved after the injected preset args.
    out = ga._inject_review_preset_args("/review -i", args)
    assert "--pr_reviewer.num_max_findings=2" in out and out.endswith(" -i")
    # Explicit preset always wins.
    assert ga._inject_review_preset_args("/review deep", args) == "/review deep"
    assert ga._inject_review_preset_args("/review fast", args) == "/review fast"
    # Non-review commands and empty args pass through.
    assert ga._inject_review_preset_args("/ask something", args) == "/ask something"
    assert ga._inject_review_preset_args("/review", []) == "/review"
    assert ga._inject_review_preset_args(None, args) is None
    assert ga._inject_review_preset_args(["/review"], args) == ["/review"]


def test_explicit_review_preset_detection():
    assert ga._explicit_review_preset("/review deep")
    assert ga._explicit_review_preset("/review FAST")
    assert ga._explicit_review_preset("/review_pr deep")
    assert not ga._explicit_review_preset("/review")
    assert not ga._explicit_review_preset("/review -i")
    assert not ga._explicit_review_preset("/ask deep")
    assert not ga._explicit_review_preset("/review deeper")
    assert not ga._explicit_review_preset(None)


# ---------------------------------------------------------------------------
# merge_risk_label_for_score bands
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("score,label", [
    (5.0, "merge-risk: low"), (4.0, "merge-risk: low"), (4.2, "merge-risk: low"),
    (3.9, "merge-risk: medium"), (3.0, "merge-risk: medium"), (3.5, "merge-risk: medium"),
    (2.9, "merge-risk: high"), (0.0, "merge-risk: high"), (1.2, "merge-risk: high"),
])
def test_merge_risk_label_bands(score, label):
    assert pr.merge_risk_label_for_score(score) == label


@pytest.mark.parametrize("score", [None, "x", -0.1, 5.1, True, float("nan")])
def test_merge_risk_label_invalid(score):
    assert pr.merge_risk_label_for_score(score) == ""


# ---------------------------------------------------------------------------
# _maybe_apply_merge_risk_label (stub reviewer)
# ---------------------------------------------------------------------------

class _LabelProvider:
    def __init__(self, labels=None, supported=True, fail=False):
        self._labels = labels
        self._supported = supported
        self._fail = fail
        self.published = []

    def is_supported(self, capability):
        return self._supported

    def get_pr_labels(self, update=False):
        if self._fail:
            raise RuntimeError("labels api down")
        return self._labels

    def publish_labels(self, labels):
        self.published.append(list(labels))


def _stub_reviewer(score, cfg, provider, is_answer=False):
    """PRReviewer instance shell with only the attrs the label/history paths read."""
    reviewer = object.__new__(pr.PRReviewer)
    reviewer.is_answer = is_answer
    reviewer._merge_readiness_score = score
    reviewer.git_provider = provider
    reviewer._repo_review_cfg_cache = cfg
    reviewer.pr_url = ""
    return reviewer


def test_merge_risk_label_config_gates(monkeypatch):
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True)))
    provider = _LabelProvider(labels=["bug"])
    # Config off (default) -> nothing published.
    reviewer = _stub_reviewer(4.2, {}, provider)
    reviewer._maybe_apply_merge_risk_label()
    assert provider.published == []
    # mergeRiskLabels not exactly True -> nothing.
    reviewer = _stub_reviewer(4.2, {"mergeRiskLabels": False}, provider)
    reviewer._maybe_apply_merge_risk_label()
    assert provider.published == []


def test_merge_risk_label_publishes_and_replaces(monkeypatch):
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True)))
    provider = _LabelProvider(labels=["bug", "merge-risk: high", "ui"])
    reviewer = _stub_reviewer(4.2, {"mergeRiskLabels": True}, provider)
    reviewer._maybe_apply_merge_risk_label()
    # Old merge-risk band removed, human labels kept, new band appended.
    assert provider.published == [["bug", "ui", "merge-risk: low"]]


def test_merge_risk_label_bands_end_to_end(monkeypatch):
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True)))
    for score, band in ((4.5, "low"), (3.2, "medium"), (1.0, "high")):
        provider = _LabelProvider(labels=[])
        reviewer = _stub_reviewer(score, {"mergeRiskLabels": True}, provider)
        reviewer._maybe_apply_merge_risk_label()
        assert provider.published == [[f"merge-risk: {band}"]]


def test_merge_risk_label_fail_open(monkeypatch):
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True)))
    cfg = {"mergeRiskLabels": True}
    # Unreadable label set -> skip (never wipe human labels).
    provider = _LabelProvider(labels=None)
    _stub_reviewer(4.2, cfg, provider)._maybe_apply_merge_risk_label()
    assert provider.published == []
    # Provider without label support -> skip.
    provider = _LabelProvider(labels=[], supported=False)
    _stub_reviewer(4.2, cfg, provider)._maybe_apply_merge_risk_label()
    assert provider.published == []
    # Provider raising -> swallowed.
    provider = _LabelProvider(labels=[], fail=True)
    _stub_reviewer(4.2, cfg, provider)._maybe_apply_merge_risk_label()
    assert provider.published == []
    # No score / answer mode / publish_output off -> skip.
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=False)))
    provider = _LabelProvider(labels=[])
    _stub_reviewer(4.2, cfg, provider)._maybe_apply_merge_risk_label()
    assert provider.published == []


def test_merge_risk_label_noop_when_unchanged(monkeypatch):
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True)))
    provider = _LabelProvider(labels=["merge-risk: low", "bug"])
    reviewer = _stub_reviewer(4.8, {"mergeRiskLabels": True}, provider)
    reviewer._maybe_apply_merge_risk_label()
    assert provider.published == []


# ---------------------------------------------------------------------------
# findingSections in _build_key_issue_comment
# ---------------------------------------------------------------------------

class _File:
    filename = "src/a.py"
    head_file = "line1\nline2\nline3\nline4\n"


class _CommentProvider:
    def supports_commit_suggestion_fences(self):
        return False


def _issue(**over):
    issue = {
        "relevant_file": "src/a.py",
        "issue_header": "P1: race condition",
        "issue_content": "Reads stale state.\n\n```suggestion\nfixed_line()\n```",
        "start_line": 1,
        "end_line": 2,
        "reasoning": "the counter is shared",
    }
    issue.update(over)
    return issue


def _comment_reviewer(cfg):
    reviewer = object.__new__(pr.PRReviewer)
    reviewer.git_provider = _CommentProvider()
    reviewer._repo_review_cfg_cache = cfg
    return reviewer


def _build(cfg, issue=None):
    reviewer = _comment_reviewer(cfg)
    return reviewer._build_key_issue_comment(issue or _issue(), {"src/a.py": _File()})


def test_finding_sections_default_renders_everything():
    comment = _build({})
    body = comment["body"]
    assert "P1: race condition" in body
    assert "Reads stale state." in body
    assert "Prompt To Fix With AI" in body
    # fix_commit disabled -> suggestion fence downgraded, code still shown.
    assert "fixed_line()" in body


def test_finding_sections_code_off_strips_fences():
    body = _build({"findingSections": {"code": False}})["body"]
    assert "Reads stale state." in body
    assert "fixed_line()" not in body
    assert "Prompt To Fix With AI" in body


def test_finding_sections_description_off_keeps_header():
    body = _build({"findingSections": {"description": False}})["body"]
    assert "P1: race condition" in body
    assert "Reads stale state." not in body
    assert "the counter is shared" not in body  # reasoning rides with description
    assert "Prompt To Fix With AI" in body


def test_finding_sections_recommendation_off():
    body = _build({"findingSections": {"recommendation": False}})["body"]
    assert "Reads stale state." in body
    assert "Prompt To Fix With AI" not in body
    assert "For each issue above" not in body


def test_finding_sections_all_off_is_header_only():
    body = _build({"findingSections": {
        "description": False, "code": False, "recommendation": False}})["body"]
    assert "P1: race condition" in body
    assert "Reads stale state." not in body
    assert "Prompt To Fix With AI" not in body


def test_strip_fenced_code_blocks_unit():
    text = "prose one\n\n```python\ncode_line\n```\nprose two\n```\nunclosed\nrest"
    out = pr._strip_fenced_code_blocks(text)
    assert "prose one" in out and "prose two" in out
    assert "code_line" not in out and "unclosed" not in out and "rest" not in out
    assert pr._strip_fenced_code_blocks("") == ""
    assert pr._strip_fenced_code_blocks(None) == ""


def test_finding_section_enabled_defaults():
    assert pr._finding_section_enabled({}, "description")
    assert pr._finding_section_enabled(None, "code")
    assert pr._finding_section_enabled({"findingSections": "x"}, "code")
    assert pr._finding_section_enabled({"findingSections": {"code": False}}, "code") is False
    assert pr._finding_section_enabled({"findingSections": {"code": True}}, "code") is True
    # Absent key inside the object still renders.
    assert pr._finding_section_enabled({"findingSections": {"code": False}}, "description")


# ---------------------------------------------------------------------------
# review_run_store.recent_runs_for_pr
# ---------------------------------------------------------------------------

def _write_runs(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records),
                    encoding="utf-8")


def _run_record(repo="o/r", pr=7, command="review", outcome="success",
                head_sha="abcdef123456", score=4.2, findings=3, ts="2024-01-01T00:00:00+00:00"):
    return {"ts": ts, "repo": repo, "pr": pr, "command": command,
            "outcome": outcome, "head_sha": head_sha, "score": score,
            "findings_count": findings}


def test_recent_runs_for_pr_orders_and_limits(tmp_path):
    path = tmp_path / "runs.jsonl"
    _write_runs(path, [
        _run_record(head_sha="aaaaaaa1", ts="2024-01-01T00:00:00+00:00"),
        _run_record(repo="o/other", head_sha="bbbbbbb2"),
        _run_record(pr=8, head_sha="ccccccc3"),
        _run_record(command="ask", head_sha="ddddddd4"),
        _run_record(outcome="failure", head_sha="eeeeeee5"),
        _run_record(head_sha="fffffff6", ts="2024-01-02T00:00:00+00:00"),
        _run_record(head_sha="ggggggg7", ts="2024-01-03T00:00:00+00:00"),
    ])
    runs = rrs.recent_runs_for_pr(
        "o/r", 7, limit=2, path=path, outcome="success",
        commands={"review", "auto_review"})
    # Newest first; other repos/PRs, non-review commands and failures excluded.
    assert [r["head_sha"] for r in runs] == ["ggggggg7", "fffffff6"]
    all_runs = rrs.recent_runs_for_pr("o/r", 7, limit=10, path=path,
                                      outcome="success",
                                      commands={"review", "auto_review"})
    assert [r["head_sha"] for r in all_runs] == [
        "ggggggg7", "fffffff6", "aaaaaaa1"]


def test_recent_runs_for_pr_fail_open(tmp_path):
    assert rrs.recent_runs_for_pr("", 7, path=tmp_path / "x") == []
    assert rrs.recent_runs_for_pr("o/r", None, path=tmp_path / "x") == []
    assert rrs.recent_runs_for_pr("o/r", 7, limit=0, path=tmp_path / "x") == []
    assert rrs.recent_runs_for_pr("o/r", 7, path=tmp_path / "missing") == []
    bad = tmp_path / "bad.jsonl"
    bad.write_text("not json\n\n" + json.dumps(_run_record()) + "\n",
                   encoding="utf-8")
    runs = rrs.recent_runs_for_pr("o/r", 7, path=bad)
    assert len(runs) == 1


# ---------------------------------------------------------------------------
# PRReviewer history helpers (stub reviewer + monkeypatched store)
# ---------------------------------------------------------------------------

def _history_reviewer(pr_url="https://api.github.com/repos/o/r/pulls/7",
                      head_sha="abc1234def"):
    reviewer = object.__new__(pr.PRReviewer)
    reviewer.pr_url = pr_url
    reviewer.git_provider = SimpleNamespace(get_pr_head_sha=lambda: head_sha)
    return reviewer


def test_re_review_marker_requires_prior_success(monkeypatch):
    reviewer = _history_reviewer()
    monkeypatch.setattr(pr.review_run_store, "recent_runs_for_pr",
                        lambda *a, **k: [])
    assert reviewer._re_review_marker() == ""
    monkeypatch.setattr(pr.review_run_store, "recent_runs_for_pr",
                        lambda *a, **k: [{"head_sha": "old1234"}])
    reviewer._prior_runs_cache = None  # history is cached per review
    assert reviewer._re_review_marker() == "\n\n*Updated for latest commit abc1234*"
    # Unresolvable head SHA still marks, without the sha.
    def _boom():
        raise RuntimeError("x")
    reviewer.git_provider = SimpleNamespace(get_pr_head_sha=_boom)
    assert reviewer._re_review_marker() == "\n\n*Updated for latest commit*"
    # Unparseable PR URL -> no marker even with history.
    reviewer.pr_url = "not-a-url"
    reviewer._prior_runs_cache = None
    assert reviewer._re_review_marker() == ""


def test_prior_review_runs_filters_commands(monkeypatch):
    reviewer = _history_reviewer()
    seen = {}

    def fake(repo, pr_num, **kwargs):
        seen.update(kwargs)
        seen["repo"] = repo
        seen["pr"] = pr_num
        return [{"head_sha": "x"}]

    monkeypatch.setattr(pr.review_run_store, "recent_runs_for_pr", fake)
    runs = reviewer._prior_review_runs(limit=2)
    assert runs == [{"head_sha": "x"}]
    assert seen["repo"] == "o/r" and seen["pr"] == 7
    # The store is always queried for the max cache page (3); callers slice.
    assert seen["outcome"] == "success" and seen["limit"] == 3
    assert seen["commands"] == pr._REVIEW_HISTORY_COMMANDS


def test_previous_reviews_line_format(monkeypatch):
    reviewer = _history_reviewer()
    monkeypatch.setattr(pr.review_run_store, "recent_runs_for_pr", lambda *a, **k: [
        {"head_sha": "aaaaaaa111", "score": 4.25, "findings_count": 3},
        {"head_sha": "bbbbbbb222", "score": None, "findings_count": 1},
        {"head_sha": "", "score": 2.0, "findings_count": 0},
    ])
    line = reviewer._previous_reviews_line()
    assert line.startswith("\n\n<sub>Previous reviews: ")
    assert "commit aaaaaaa — score 4.2 — 3 findings" in line
    assert "commit bbbbbbb — 1 finding" in line
    assert "commit unknown — score 2.0 — 0 findings" in line
    # No history -> empty.
    monkeypatch.setattr(pr.review_run_store, "recent_runs_for_pr",
                        lambda *a, **k: [])
    reviewer._prior_runs_cache = None
    assert reviewer._previous_reviews_line() == ""


# ---------------------------------------------------------------------------
# publishInProgressComment constant + progress prefix wiring (unit level)
# ---------------------------------------------------------------------------

def test_in_progress_comment_constant():
    assert "reviewing" in pr.IN_PROGRESS_REVIEW_COMMENT


def test_review_progress_body_uses_prefix():
    reviewer = object.__new__(pr.PRReviewer)
    reviewer._progress_prefix = pr.IN_PROGRESS_REVIEW_COMMENT
    assert reviewer._review_progress_body("") == pr.IN_PROGRESS_REVIEW_COMMENT
    assert reviewer._review_progress_body("analyzed 1 of 2 chunks").endswith(
        "analyzed 1 of 2 chunks")
    # Default falls back to the legacy placeholder.
    reviewer2 = object.__new__(pr.PRReviewer)
    assert reviewer2._review_progress_body("") == pr.REVIEW_PROGRESS_COMMENT
