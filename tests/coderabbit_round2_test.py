"""Tests for CodeRabbit-parity round 2: preMergeChecks, reviewEffortLabels,
and per-repo static-triage ``tools`` toggles.

All deterministic, fail-open, zero LLM calls. Provider/store are mocked.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo import ci_feedback  # noqa: E402
from pr_agent.algo import repo_review_config as rrc  # noqa: E402
from pr_agent.algo import static_triage  # noqa: E402
from pr_agent.tools import pr_reviewer as pr  # noqa: E402


# ---------------------------------------------------------------------------
# _sanitize: preMergeChecks / reviewEffortLabels / tools
# ---------------------------------------------------------------------------

def test_sanitize_pre_merge_checks_basic():
    cfg = rrc._sanitize({"preMergeChecks": ["ci/tests", "lint"]})
    assert cfg["preMergeChecks"] == ["ci/tests", "lint"]


def test_sanitize_pre_merge_checks_drops_bad_values():
    assert "preMergeChecks" not in rrc._sanitize({"preMergeChecks": "ci"})
    assert "preMergeChecks" not in rrc._sanitize({"preMergeChecks": {}})
    assert "preMergeChecks" not in rrc._sanitize({"preMergeChecks": []})
    cfg = rrc._sanitize({"preMergeChecks": ["  ", "", 42, None, "ok"]})
    assert cfg["preMergeChecks"] == ["ok"]


def test_sanitize_pre_merge_checks_caps_at_20():
    cfg = rrc._sanitize({"preMergeChecks": [f"check-{i}" for i in range(30)]})
    assert len(cfg["preMergeChecks"]) == 20
    assert cfg["preMergeChecks"][0] == "check-0"


def test_sanitize_pre_merge_checks_truncates_long_names():
    cfg = rrc._sanitize({"preMergeChecks": ["x" * 500]})
    assert len(cfg["preMergeChecks"][0]) == 200


def test_sanitize_review_effort_labels_bool_only():
    assert rrc._sanitize({"reviewEffortLabels": True})["reviewEffortLabels"] is True
    assert rrc._sanitize({"reviewEffortLabels": False})["reviewEffortLabels"] is False
    assert "reviewEffortLabels" not in rrc._sanitize({"reviewEffortLabels": "yes"})
    assert "reviewEffortLabels" not in rrc._sanitize({})


def test_sanitize_tools_map_bool_values_only():
    cfg = rrc._sanitize({"tools": {"ruff": False, "shellcheck": True,
                                   "bandit": "no", 5: True, "": False}})
    assert cfg["tools"] == {"ruff": False, "shellcheck": True}


def test_sanitize_tools_map_drops_empty_and_non_dict():
    assert "tools" not in rrc._sanitize({"tools": {}})
    assert "tools" not in rrc._sanitize({"tools": {"ruff": "off"}})
    assert "tools" not in rrc._sanitize({"tools": ["ruff"]})
    assert "tools" not in rrc._sanitize({"tools": "ruff"})


def test_sanitize_tools_map_normalizes_names_and_caps():
    cfg = rrc._sanitize({"tools": {"  ruff   check ": False}})
    assert cfg["tools"] == {"ruff check": False}
    many = {f"tool-{i}": True for i in range(80)}
    assert len(rrc._sanitize({"tools": many})["tools"]) == 50


# ---------------------------------------------------------------------------
# ci_feedback.match_pre_merge_checks / format_pre_merge_block
# ---------------------------------------------------------------------------

def _run(name, conclusion="success", status="completed", url="https://x/y"):
    return {"name": name, "status": status, "conclusion": conclusion,
            "details_url": url}


def test_match_pre_merge_all_passing():
    results = ci_feedback.match_pre_merge_checks(
        ["CI", "lint"],
        check_runs=[_run("CI"), _run("Lint", conclusion="neutral")])
    assert [r["state"] for r in results] == ["passing", "passing"]


def test_match_pre_merge_case_insensitive_and_missing():
    results = ci_feedback.match_pre_merge_checks(
        ["ci", "Deploy", "ghost"],
        check_runs=[_run("CI"), _run("deploy")])
    states = {r["name"]: r["state"] for r in results}
    assert states == {"ci": "passing", "Deploy": "passing", "ghost": "not reported"}


def test_match_pre_merge_failure_conclusions():
    for conclusion in ("failure", "timed_out", "cancelled", "action_required"):
        results = ci_feedback.match_pre_merge_checks(
            ["ci"], check_runs=[_run("ci", conclusion=conclusion)])
        assert results[0]["state"] == "failing"
        assert results[0]["detail"] == "https://x/y"


def test_match_pre_merge_non_failure_conclusions_pass():
    for conclusion in ("success", "skipped", "neutral", "stale"):
        results = ci_feedback.match_pre_merge_checks(
            ["ci"], check_runs=[_run("ci", conclusion=conclusion)])
        assert results[0]["state"] == "passing"


def test_match_pre_merge_status_fallback():
    statuses = [{"context": "ci/required", "state": "failure",
                 "target_url": "https://x/s"},
                {"context": "ci/ok", "state": "success"}]
    results = ci_feedback.match_pre_merge_checks(
        ["CI/Required", "ci/ok", "absent"], statuses=statuses)
    states = {r["name"]: r["state"] for r in results}
    assert states["CI/Required"] == "failing"
    assert states["ci/ok"] == "passing"
    assert states["absent"] == "not reported"
    failing = [r for r in results if r["state"] == "failing"][0]
    assert failing["detail"] == "https://x/s"


def test_match_pre_merge_check_run_beats_status():
    # A matching check run wins over a same-named commit status.
    results = ci_feedback.match_pre_merge_checks(
        ["ci"],
        check_runs=[_run("ci", conclusion="success")],
        statuses=[{"context": "ci", "state": "failure"}])
    assert results[0]["state"] == "passing"


def test_match_pre_merge_empty_inputs():
    assert ci_feedback.match_pre_merge_checks([], check_runs=[_run("a")]) == []
    assert ci_feedback.match_pre_merge_checks(None) == []
    assert ci_feedback.match_pre_merge_checks(["x"], check_runs="bad") == [
        {"name": "x", "state": "not reported", "detail": ""}]


def test_format_pre_merge_block_empty_when_all_passing():
    results = [{"name": "a", "state": "passing", "detail": ""}]
    assert ci_feedback.format_pre_merge_block(results) == ""
    assert ci_feedback.format_pre_merge_block([]) == ""
    assert ci_feedback.format_pre_merge_block(None) == ""


def test_format_pre_merge_block_lists_problems_only():
    results = [
        {"name": "good", "state": "passing", "detail": ""},
        {"name": "bad", "state": "failing", "detail": "https://x/bad"},
        {"name": "gone", "state": "not reported", "detail": ""},
    ]
    block = ci_feedback.format_pre_merge_block(results)
    assert block.startswith("### ⚠️ Pre-merge checks")
    assert "- bad: failing — https://x/bad" in block
    assert "- gone: not reported" in block
    assert "good" not in block


def test_format_pre_merge_block_clips_names_and_caps_size():
    long_name = "n" * 300
    results = [{"name": long_name, "state": "failing",
                "detail": "d" * 500}]
    block = ci_feedback.format_pre_merge_block(results)
    assert len(block) <= ci_feedback.PRE_MERGE_BLOCK_MAX_CHARS
    assert "n" * 101 not in block
    # Enough long bullets to exceed the cap -> trailing bullets dropped.
    many = [{"name": f"check-{i:02d}-" + "x" * 80, "state": "not reported",
             "detail": ""} for i in range(20)]
    block = ci_feedback.format_pre_merge_block(many)
    assert len(block) <= ci_feedback.PRE_MERGE_BLOCK_MAX_CHARS
    assert "check-19" not in block


# ---------------------------------------------------------------------------
# review_effort_label_for_preset
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("preset,label", [
    ("fast", "review-effort: lite"),
    ("deep", "review-effort: comprehensive"),
    ("standard", "review-effort: moderate"),
    ("", "review-effort: moderate"),
    (None, "review-effort: moderate"),
    ("bogus", "review-effort: moderate"),
    ("FAST", "review-effort: lite"),
])
def test_review_effort_label_bands(preset, label):
    assert pr.review_effort_label_for_preset(preset) == label


# ---------------------------------------------------------------------------
# PRReviewer stubs
# ---------------------------------------------------------------------------

class _LabelProvider:
    def __init__(self, labels=None, supported=True, fail=False, pr_obj=None,
                 diff_files=None):
        self._labels = labels  # None models an unreadable label snapshot
        self._supported = supported
        self._fail = fail
        self.pr = pr_obj
        self._diff_files = diff_files
        self.published = []

    def is_supported(self, capability):
        return self._supported

    def get_pr_labels(self, update=False):
        if self._fail:
            raise RuntimeError("labels api down")
        return self._labels

    def publish_labels(self, labels):
        self.published.append(list(labels))

    def get_diff_files(self):
        if isinstance(self._diff_files, Exception):
            raise self._diff_files
        return self._diff_files or []


def _stub_reviewer(cfg, provider, is_answer=False):
    reviewer = object.__new__(pr.PRReviewer)
    reviewer.is_answer = is_answer
    reviewer.git_provider = provider
    reviewer._repo_review_cfg_cache = cfg
    reviewer.pr_url = ""
    return reviewer


def _publish_on(monkeypatch):
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True),
        pr_reviewer={}))


# ---------------------------------------------------------------------------
# _maybe_apply_review_effort_label
# ---------------------------------------------------------------------------

def test_effort_label_config_gate(monkeypatch):
    _publish_on(monkeypatch)
    provider = _LabelProvider(labels=[])
    for cfg in ({}, {"reviewEffortLabels": False}, {"reviewEffortLabels": "yes"}):
        _stub_reviewer(cfg, provider)._maybe_apply_review_effort_label()
    assert provider.published == []


def test_effort_label_publishes_and_replaces(monkeypatch):
    _publish_on(monkeypatch)
    provider = _LabelProvider(
        labels=["bug", "review-effort: moderate", "ui"],
        pr_obj=SimpleNamespace(additions=900, deletions=100, changed_files=30))
    reviewer = _stub_reviewer({"reviewEffortLabels": True}, provider)
    reviewer._maybe_apply_review_effort_label()
    # deep preset -> comprehensive; old effort label replaced, others kept.
    assert provider.published == [["bug", "ui", "review-effort: comprehensive"]]


@pytest.mark.parametrize("add,deletions,files,preset_band", [
    (50, 50, 3, "lite"),            # small -> fast -> lite
    (200, 200, 10, "moderate"),     # middle -> standard -> moderate
    (900, 0, 20, "comprehensive"),  # large lines+files -> deep
    (0, 0, 0, "moderate"),          # degenerate -> moderate
])
def test_effort_label_size_bands(monkeypatch, add, deletions, files, preset_band):
    _publish_on(monkeypatch)
    provider = _LabelProvider(
        labels=[],
        pr_obj=SimpleNamespace(additions=add, deletions=deletions,
                               changed_files=files))
    reviewer = _stub_reviewer({"reviewEffortLabels": True}, provider)
    reviewer._maybe_apply_review_effort_label()
    assert provider.published == [[f"review-effort: {preset_band}"]]


def test_effort_label_unknown_size_is_moderate(monkeypatch):
    _publish_on(monkeypatch)
    provider = _LabelProvider(labels=[], pr_obj=None,
                              diff_files=RuntimeError("no diff"))
    reviewer = _stub_reviewer({"reviewEffortLabels": True}, provider)
    reviewer._maybe_apply_review_effort_label()
    assert provider.published == [["review-effort: moderate"]]


def test_effort_label_fail_open(monkeypatch):
    _publish_on(monkeypatch)
    cfg = {"reviewEffortLabels": True}
    # Unreadable labels -> skip.
    provider = _LabelProvider(labels=None)
    _stub_reviewer(cfg, provider)._maybe_apply_review_effort_label()
    assert provider.published == []
    # Unsupported provider -> skip.
    provider = _LabelProvider(labels=[], supported=False)
    _stub_reviewer(cfg, provider)._maybe_apply_review_effort_label()
    assert provider.published == []
    # Provider raising -> swallowed.
    provider = _LabelProvider(labels=[], fail=True)
    _stub_reviewer(cfg, provider)._maybe_apply_review_effort_label()
    assert provider.published == []
    # publish_output off / answer mode -> skip.
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=False), pr_reviewer={}))
    provider = _LabelProvider(labels=[])
    _stub_reviewer(cfg, provider)._maybe_apply_review_effort_label()
    assert provider.published == []
    _publish_on(monkeypatch)
    provider = _LabelProvider(labels=[])
    _stub_reviewer(cfg, provider, is_answer=True)._maybe_apply_review_effort_label()
    assert provider.published == []


def test_effort_label_noop_when_unchanged(monkeypatch):
    _publish_on(monkeypatch)
    provider = _LabelProvider(
        labels=["review-effort: moderate"],
        pr_obj=SimpleNamespace(additions=200, deletions=200, changed_files=10))
    _stub_reviewer({"reviewEffortLabels": True}, provider)._maybe_apply_review_effort_label()
    assert provider.published == []


def test_pr_size_counts_fallbacks():
    # pr attrs win; missing changed_files falls back to diff list.
    provider = _LabelProvider(pr_obj=SimpleNamespace(additions=10, deletions=5),
                              diff_files=[1, 2, 3])
    reviewer = _stub_reviewer({}, provider)
    assert reviewer._pr_size_counts() == (15, 3)
    # No pr object at all -> (None, None)-ish moderation path.
    provider = _LabelProvider(pr_obj=None, diff_files=RuntimeError("x"))
    reviewer = _stub_reviewer({}, provider)
    lines, files = reviewer._pr_size_counts()
    assert lines is None and files is None


# ---------------------------------------------------------------------------
# _maybe_append_pre_merge_checks
# ---------------------------------------------------------------------------

class _CheckProvider:
    def __init__(self, payload=None, fail=False, has_method=True):
        self._payload = payload
        self._fail = fail
        if has_method:
            self.get_pr_check_runs = self._fetch

    def _fetch(self):
        if self._fail:
            raise RuntimeError("checks api down")
        return self._payload


def test_pre_merge_checks_gates(monkeypatch):
    _publish_on(monkeypatch)
    provider = _CheckProvider(payload={"check_runs": []})
    base = "review body"
    # No config -> unchanged.
    assert _stub_reviewer({}, provider)._maybe_append_pre_merge_checks(base) == base
    # publish_output off -> unchanged.
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=False), pr_reviewer={}))
    cfg = {"preMergeChecks": ["ci"]}
    assert _stub_reviewer(cfg, provider)._maybe_append_pre_merge_checks(base) == base
    _publish_on(monkeypatch)
    # answer mode -> unchanged.
    assert _stub_reviewer(cfg, provider, is_answer=True)._maybe_append_pre_merge_checks(base) == base
    # Provider without get_pr_check_runs -> unchanged.
    assert _stub_reviewer(cfg, _CheckProvider(has_method=False))._maybe_append_pre_merge_checks(base) == base


def test_pre_merge_checks_fetch_failure_fail_open(monkeypatch):
    _publish_on(monkeypatch)
    provider = _CheckProvider(fail=True)
    cfg = {"preMergeChecks": ["ci"]}
    base = "review body"
    assert _stub_reviewer(cfg, provider)._maybe_append_pre_merge_checks(base) == base


def test_pre_merge_checks_all_passing_no_block(monkeypatch):
    _publish_on(monkeypatch)
    provider = _CheckProvider(payload={"check_runs": [_run("ci")]})
    cfg = {"preMergeChecks": ["ci"]}
    base = "review body"
    assert _stub_reviewer(cfg, provider)._maybe_append_pre_merge_checks(base) == base


def test_pre_merge_checks_appends_warning(monkeypatch):
    _publish_on(monkeypatch)
    provider = _CheckProvider(payload={
        "check_runs": [_run("ci", conclusion="failure")],
        "statuses": [{"context": "deploy", "state": "failure"}],
    })
    cfg = {"preMergeChecks": ["ci", "deploy", "missing-one"]}
    out = _stub_reviewer(cfg, provider)._maybe_append_pre_merge_checks("review body")
    assert out.startswith("review body\n\n### ⚠️ Pre-merge checks")
    assert "- ci: failing — https://x/y" in out
    assert "- deploy: failing" in out
    assert "- missing-one: not reported" in out


def test_pre_merge_checks_empty_payload_all_missing(monkeypatch):
    _publish_on(monkeypatch)
    provider = _CheckProvider(payload={})
    cfg = {"preMergeChecks": ["ci"]}
    out = _stub_reviewer(cfg, provider)._maybe_append_pre_merge_checks("body")
    assert "### ⚠️ Pre-merge checks" in out
    assert "- ci: not reported" in out


# ---------------------------------------------------------------------------
# enabled_tools_override + _static_triage_config wiring
# ---------------------------------------------------------------------------

def test_enabled_tools_override_none_cases():
    assert static_triage.enabled_tools_override({}) is None
    assert static_triage.enabled_tools_override(None) is None
    assert static_triage.enabled_tools_override({"tools": "ruff"}) is None
    assert static_triage.enabled_tools_override({"tools": {}}) is None


def test_enabled_tools_override_disable_and_enable():
    out = static_triage.enabled_tools_override(
        {"tools": {"ruff": False, "my-custom-lint": True}})
    assert "ruff" not in out
    assert "bandit" in out and "shellcheck" in out  # built-ins stay
    assert "my-custom-lint" in out


def test_enabled_tools_override_disable_matches_base_name():
    out = static_triage.enabled_tools_override(
        {"tools": {"ruff": False, "my-custom-lint": True}})
    assert "ruff" not in out and "my-custom-lint" in out
    # A disabled base name also removes an enabled custom request sharing it
    # ("python -m ruff" resolves exe "python", same as _detect_tools).
    out2 = static_triage.enabled_tools_override(
        {"tools": {"python": False, "python -m ruff": True}})
    assert "python -m ruff" not in out2
    assert "ruff" in out2  # the builtin ruff tool is a different request


def test_enabled_tools_override_empty_when_all_disabled():
    out = static_triage.enabled_tools_override({"tools": {"ruff": False}})
    # only ruff disabled -> others remain; disable every known tool -> empty
    all_off = {name: False for name in static_triage._TOOL_EXTENSIONS}
    assert static_triage.enabled_tools_override({"tools": all_off}) == set()
    assert out is not None and "ruff" not in out


def test_detect_tools_empty_list_means_none(monkeypatch):
    monkeypatch.setattr(static_triage, "_resolve_tool_exe",
                        lambda exe: f"/usr/bin/{exe}")
    assert static_triage._detect_tools([]) == []
    detected = static_triage._detect_tools(None)
    assert set(detected) == set(static_triage._TOOL_EXTENSIONS)


def _triage_reviewer(cfg, env_tools=None):
    reviewer = object.__new__(pr.PRReviewer)
    reviewer.git_provider = SimpleNamespace()
    reviewer._repo_review_cfg_cache = cfg
    reviewer.pr_url = ""
    return reviewer


def test_static_triage_config_applies_repo_tools(monkeypatch):
    monkeypatch.setenv("SHINO_STATIC_TRIAGE", "1")
    monkeypatch.delenv("SHINO_STATIC_TRIAGE_TOOLS", raising=False)
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True), pr_reviewer={}))
    reviewer = _triage_reviewer({"tools": {"ruff": False, "bandit": False}})
    cfg = reviewer._static_triage_config()
    assert cfg.enabled
    assert "ruff" not in cfg.tools and "bandit" not in cfg.tools
    assert "shellcheck" in cfg.tools


def test_static_triage_config_absent_tools_keeps_env(monkeypatch):
    monkeypatch.setenv("SHINO_STATIC_TRIAGE", "1")
    monkeypatch.setenv("SHINO_STATIC_TRIAGE_TOOLS", "ruff,bandit")
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True), pr_reviewer={}))
    reviewer = _triage_reviewer({})
    cfg = reviewer._static_triage_config()
    assert cfg.tools == ["ruff", "bandit"]


def test_static_triage_config_disabled_skips_repo_lookup(monkeypatch):
    monkeypatch.delenv("SHINO_STATIC_TRIAGE", raising=False)
    monkeypatch.setattr(pr, "get_settings", lambda: SimpleNamespace(
        config=SimpleNamespace(publish_output=True), pr_reviewer={}))
    reviewer = _triage_reviewer({"tools": {"ruff": False}})

    calls = []

    def boom():
        calls.append(1)
        return {}

    reviewer._repo_review_config = boom
    cfg = reviewer._static_triage_config()
    assert cfg is not None and cfg.enabled is False
    assert calls == []
