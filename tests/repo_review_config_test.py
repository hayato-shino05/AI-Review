"""Tests for pr_agent.algo.repo_review_config (.shino-review.json).

Covers glob matching, tolerant JSON parsing, should_review_pr filtering,
strictness mapping, preset args, caching, and the pr_processing file filter.
No network, no LLM.
"""
import json
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import repo_review_config as rrc  # noqa: E402
from pr_agent.algo import pr_processing  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    rrc.clear_cache()
    monkeypatch.delenv(rrc._ENV_ROOT, raising=False)
    yield
    rrc.clear_cache()


class FakeProvider:
    """Minimal provider exposing the file-content API."""

    def __init__(self, files=None, repo="o/r"):
        self._files = dict(files or {})
        self.repo = repo
        self.fetches = []

    def get_repo_file_content(self, file_path, from_default_branch=False):
        self.fetches.append(file_path)
        return self._files.get(file_path, "")


# ---------------------------------------------------------------------------
# is_ignored_path
# ---------------------------------------------------------------------------

def test_is_ignored_path_globs():
    cfg = {"ignorePatterns": ["docs/**", "*.snap", "vendor/"]}
    assert rrc.is_ignored_path(cfg, "docs/a/b/c.md")
    assert rrc.is_ignored_path(cfg, "src/deep/file.snap")
    assert rrc.is_ignored_path(cfg, "docs/guide.md")
    assert not rrc.is_ignored_path(cfg, "src/main.py")
    assert not rrc.is_ignored_path(cfg, "docsnap/file.txt")


def test_is_ignored_path_empty_and_missing():
    assert not rrc.is_ignored_path({}, "anything.py")
    assert not rrc.is_ignored_path({"ignorePatterns": []}, "anything.py")
    assert not rrc.is_ignored_path({"ignorePatterns": ["*.py"]}, "")


def test_is_ignored_path_windows_separators():
    cfg = {"ignorePatterns": ["docs/**"]}
    assert rrc.is_ignored_path(cfg, "docs\\sub\\file.md")


# ---------------------------------------------------------------------------
# load_repo_review_config: parsing tolerance + sources
# ---------------------------------------------------------------------------

def test_load_bad_json_returns_empty(tmp_path, caplog):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text("{not json", encoding="utf-8")
    provider = FakeProvider()
    provider.repo_path = str(root)
    assert rrc.load_repo_review_config("o/r", provider) == {}


def test_load_non_object_json_returns_empty(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text("[1, 2, 3]", encoding="utf-8")
    provider = FakeProvider()
    provider.repo_path = str(root)
    assert rrc.load_repo_review_config("o/r", provider) == {}


def test_load_local_checkout_preferred(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"strictness": 3, "ignorePatterns": ["gen/**"]}), encoding="utf-8")
    provider = FakeProvider(files={".shino-review.json": '{"strictness": 1}'})
    provider.repo_path = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["strictness"] == 3
    assert cfg["ignorePatterns"] == ["gen/**"]
    assert provider.fetches == []  # local checkout wins; no API call


def test_load_dotgithub_fallback(tmp_path):
    root = tmp_path / "repo"
    (root / ".github").mkdir(parents=True)
    (root / ".github" / "shino-review.json").write_text(
        json.dumps({"reviewDrafts": False}), encoding="utf-8")
    provider = FakeProvider()
    provider.repo_root = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg == {"reviewDrafts": False}


def test_load_remote_fetch_and_candidate_order():
    provider = FakeProvider(files={
        ".github/shino-review.json": json.dumps({"strictness": 1}),
    })
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["strictness"] == 1
    # Root candidate probed first, then .github/ fallback (CodeRabbit YAML
    # candidates are only reached when every shino file is absent).
    assert provider.fetches == [".shino-review.json", ".github/shino-review.json"]


def test_load_remote_absent_caches_negative():
    provider = FakeProvider()
    assert rrc.load_repo_review_config("o/r", provider) == {}
    assert rrc.load_repo_review_config("o/r", provider) == {}
    # Second call served from cache: no additional fetches.
    assert provider.fetches == list(rrc.CONFIG_FILE_CANDIDATES)


def test_load_no_provider_or_repo_returns_empty():
    assert rrc.load_repo_review_config("", None) == {}
    assert rrc.load_repo_review_config("o/r", None) == {}


def test_sanitize_drops_unknown_and_bad_types():
    cfg = rrc._sanitize({
        "strictness": 7,
        "ignorePatterns": "not-a-list",
        "commentTypes": ["logic", "bogus"],
        "autoReview": ["open", "bogus"],
        "reviewDrafts": "yes",
        "prFilters": {"labels": ["bug"], "authors": "alice"},
        "statusCheck": True,
        "unknownKey": 1,
    })
    assert "strictness" not in cfg
    assert "ignorePatterns" not in cfg
    assert cfg["commentTypes"] == ["logic"]
    assert cfg["autoReview"] == ["open"]
    assert "reviewDrafts" not in cfg
    assert cfg["prFilters"]["labels"] == ["bug"]
    assert cfg["prFilters"]["authors"] == []
    assert cfg["statusCheck"] is True
    assert "unknownKey" not in cfg


def test_sanitize_custom_rules_and_exclusions():
    cfg = rrc._sanitize({
        "customRules": [
            "Never expose stack traces in API errors",
            {"name": "db", "rule": "Always use parameterized queries"},
            {"rule": "  "},
            {"name": "no-rule-key"},
            42,
            "  spaced   rule  ",
        ],
        "exclusions": ["Do not comment on missing return in Kotlin single-expression functions",
                       "", 7],
    })
    assert cfg["customRules"] == [
        "Never expose stack traces in API errors",
        "db: Always use parameterized queries",
        "spaced rule",
    ]
    assert cfg["exclusions"] == [
        "Do not comment on missing return in Kotlin single-expression functions"]


def test_custom_rules_context_render():
    assert rrc.custom_rules_context({}) == ""
    assert rrc.custom_rules_context({"customRules": [], "exclusions": []}) == ""
    block = rrc.custom_rules_context({
        "customRules": ["Rule A", {"name": "n", "rule": "Rule B"}],
        "exclusions": ["Skip X"],
    })
    assert "### Custom rules" in block
    assert "- Rule A" in block
    assert "- n: Rule B" in block
    assert "### Review exclusions" in block
    assert "- Skip X" in block


def test_custom_rules_context_bounds():
    cfg = rrc._sanitize({
        "customRules": [f"rule-{i} " + "x" * 3000 for i in range(20)],
        "exclusions": [f"excl-{i} " + "y" * 2000 for i in range(20)],
    })
    assert len(cfg["customRules"]) == rrc._CUSTOM_RULES_MAX_ENTRIES
    assert all(len(r) <= rrc._CUSTOM_RULE_MAX_CHARS for r in cfg["customRules"])
    assert len(cfg["exclusions"]) == rrc._EXCLUSIONS_MAX_ENTRIES
    assert all(len(e) <= rrc._EXCLUSIONS_MAX_CHARS for e in cfg["exclusions"])
    block = rrc.custom_rules_context(cfg)
    assert len(block) <= rrc._CUSTOM_RULES_CONTEXT_MAX_CHARS + len("\n…(truncated)")


def test_local_cache_busted_on_mtime_change(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    cfg_path = root / ".shino-review.json"
    cfg_path.write_text(json.dumps({"strictness": 1}), encoding="utf-8")
    provider = FakeProvider()
    provider.repo_path = str(root)
    assert rrc.load_repo_review_config("o/r", provider)["strictness"] == 1
    cfg_path.write_text(json.dumps({"strictness": 3}), encoding="utf-8")
    # Force a different mtime signature.
    stat = cfg_path.stat()
    import os
    os.utime(cfg_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert rrc.load_repo_review_config("o/r", provider)["strictness"] == 3


# ---------------------------------------------------------------------------
# should_review_pr
# ---------------------------------------------------------------------------

def _meta(**kw):
    base = {"labels": [], "author": "alice", "head_branch": "feat/x",
            "base_branch": "main", "draft": False, "event": "opened"}
    base.update(kw)
    return base


def test_should_review_pr_empty_config():
    assert rrc.should_review_pr({}, _meta()) == (True, "")


def test_should_review_pr_label_filters():
    cfg = {"prFilters": {"labels": ["needs-review"]}}
    assert rrc.should_review_pr(cfg, _meta(labels=["needs-review"]))[0] is True
    ok, reason = rrc.should_review_pr(cfg, _meta(labels=["wip"]))
    assert ok is False and "labels" in reason

    cfg = {"prFilters": {"excludeLabels": ["skip-review"]}}
    assert rrc.should_review_pr(cfg, _meta(labels=["Skip-Review"]))[0] is False
    assert rrc.should_review_pr(cfg, _meta(labels=["ok"]))[0] is True


def test_should_review_pr_author_and_branch_filters():
    cfg = {"prFilters": {"authors": ["alice"]}}
    assert rrc.should_review_pr(cfg, _meta(author="Alice"))[0] is True
    assert rrc.should_review_pr(cfg, _meta(author="bob"))[0] is False

    cfg = {"prFilters": {"excludeAuthors": ["bot"]}}
    assert rrc.should_review_pr(cfg, _meta(author="bot"))[0] is False

    cfg = {"prFilters": {"branches": ["main"]}}
    assert rrc.should_review_pr(cfg, _meta(base_branch="main"))[0] is True
    assert rrc.should_review_pr(cfg, _meta(base_branch="dev", head_branch="feat"))[0] is False

    cfg = {"prFilters": {"excludeBranches": ["release/*"]}}
    # fnmatch is not used for branch filters: exact match only.
    assert rrc.should_review_pr(cfg, _meta(head_branch="release/1.0"))[0] is False
    assert rrc.should_review_pr(cfg, _meta(head_branch="feature"))[0] is True


def test_should_review_pr_review_drafts():
    cfg = {"reviewDrafts": False}
    ok, reason = rrc.should_review_pr(cfg, _meta(draft=True))
    assert ok is False and "draft" in reason
    assert rrc.should_review_pr(cfg, _meta(draft=False))[0] is True
    # Absent reviewDrafts: drafts allowed (server-level flag decides).
    assert rrc.should_review_pr({}, _meta(draft=True))[0] is True


def test_should_review_pr_auto_review_events():
    cfg = {"autoReview": ["open"]}
    assert rrc.should_review_pr(cfg, _meta(event="opened"))[0] is True
    assert rrc.should_review_pr(cfg, _meta(event="synchronize"))[0] is False
    # Undeterminable actions do not filter.
    assert rrc.should_review_pr(cfg, _meta(event="edited"))[0] is True
    assert rrc.should_review_pr(cfg, _meta(event=""))[0] is True

    cfg = {"autoReview": ["push"]}
    assert rrc.should_review_pr(cfg, _meta(event="synchronize"))[0] is True
    assert rrc.should_review_pr(cfg, _meta(event="opened"))[0] is False


def test_webhook_action_mapping():
    assert rrc.webhook_action_to_review_event("opened") == "open"
    assert rrc.webhook_action_to_review_event("reopened") == "open"
    assert rrc.webhook_action_to_review_event("ready_for_review") == "open"
    assert rrc.webhook_action_to_review_event("synchronize") == "push"
    assert rrc.webhook_action_to_review_event("edited") == ""


# ---------------------------------------------------------------------------
# strictness + presets
# ---------------------------------------------------------------------------

def test_strictness_to_overrides():
    assert rrc.strictness_to_overrides({}) == {}
    assert rrc.strictness_to_overrides({"strictness": 2}) == {}
    assert rrc.strictness_to_overrides({"strictness": 1}) == {
        "num_max_findings": 5, "finding_confidence_threshold": 0.45}
    assert rrc.strictness_to_overrides({"strictness": 3}) == {
        "num_max_findings": 2, "finding_confidence_threshold": 0.75}


# ---------------------------------------------------------------------------
# statusCheck -> review_status_check_enabled override
# ---------------------------------------------------------------------------

def test_status_check_override():
    # Repo file is per-repo authoritative: explicit true opts in even when the
    # global setting is off; explicit false opts out even when it is on.
    assert rrc.status_check_override({"statusCheck": True}) == {
        "review_status_check_enabled": True}
    assert rrc.status_check_override({"statusCheck": False}) == {
        "review_status_check_enabled": False}
    # Absent key and non-bool junk (sanitizer normally drops it) -> no override.
    assert rrc.status_check_override({}) == {}
    assert rrc.status_check_override({"statusCheck": "yes"}) == {}
    assert rrc.status_check_override({"statusCheck": 1}) == {}
    assert rrc.status_check_override(None) == {}


def test_sanitize_comment_routing_and_display_flags():
    cfg = rrc._sanitize({
        "commentRouting": {
            "inlineMinSeverity": "p1",
            "maxInlineFindings": 5,
            "maxSummaryFindings": 0,
            "bogus": 1,
        },
        "showResolvedFindings": False,
        "showContextSources": "yes",  # non-bool dropped
        "unknownKey": 1,
    })
    assert cfg["commentRouting"] == {
        "inlineMinSeverity": "P1", "maxInlineFindings": 5, "maxSummaryFindings": 0}
    assert cfg["showResolvedFindings"] is False
    assert "showContextSources" not in cfg


def test_sanitize_comment_routing_presence_is_opt_in():
    # An empty object still marks the key present — consumers treat dict
    # presence (not truthiness) as the per-repo inline opt-in.
    assert rrc._sanitize({"commentRouting": {}}) == {"commentRouting": {}}
    # Non-dict values are dropped entirely.
    assert "commentRouting" not in rrc._sanitize({"commentRouting": "yes"})
    # Bad severity / negative counts are dropped with a warning, not fatal.
    cfg = rrc._sanitize({"commentRouting": {
        "inlineMinSeverity": "P9", "maxInlineFindings": -1, "maxSummaryFindings": "x"}})
    assert cfg["commentRouting"] == {}


def test_should_review_pr_ignore_titles():
    cfg = {"prFilters": {"ignoreTitles": [r"^\[auto\]", r"bump\s+deps"]}}
    assert rrc.should_review_pr(cfg, _meta(title="[Auto] sync lockfile"))[0] is False
    # Case-insensitive regex search.
    assert rrc.should_review_pr(cfg, _meta(title="Bump Deps: lodash"))[0] is False
    assert rrc.should_review_pr(cfg, _meta(title="Fix login bug"))[0] is True
    # Missing title cannot be evaluated -> fail open.
    assert rrc.should_review_pr(cfg, _meta(title=""))[0] is True


def test_should_review_pr_ignore_titles_bad_regex_fails_open():
    cfg = {"prFilters": {"ignoreTitles": ["([unclosed", r"^auto"]}}
    ok, _ = rrc.should_review_pr(cfg, _meta(title="auto-generated change"))
    assert ok is False  # the valid pattern still applies
    # The uncompilable pattern warns and is skipped -> fail open.
    assert rrc.should_review_pr(cfg, _meta(title="normal change"))[0] is True


def test_should_review_pr_ignore_bot_authors():
    cfg = {"prFilters": {"ignoreBotAuthors": ["dependabot", "renovate"]}}
    assert rrc.should_review_pr(cfg, _meta(author="dependabot[bot]"))[0] is False
    assert rrc.should_review_pr(cfg, _meta(author="Renovate-Bot"))[0] is False
    assert rrc.should_review_pr(cfg, _meta(author="alice"))[0] is True
    # No author in pr_meta -> fail open.
    assert rrc.should_review_pr(cfg, _meta(author=""))[0] is True


def test_should_review_pr_allow_only_folders():
    cfg = {"prFilters": {"allowOnlyFolders": ["src/**", "lib/*.py"]}}
    # String paths.
    assert rrc.should_review_pr(cfg, _meta(changed_files=["src/a/b.py"]))[0] is True
    assert rrc.should_review_pr(cfg, _meta(changed_files=["docs/guide.md"]))[0] is False
    # File-like dicts (provider PullRequestFile shapes).
    assert rrc.should_review_pr(
        cfg, _meta(changed_files=[{"filename": "lib/x.py"}]))[0] is True
    assert rrc.should_review_pr(
        cfg, _meta(changed_files=[{"new_path": "tests/t.py"}]))[0] is False
    # Absent or empty file list -> fail open.
    assert rrc.should_review_pr(cfg, _meta())[0] is True
    assert rrc.should_review_pr(cfg, _meta(changed_files=[]))[0] is True


def test_preset_to_args():
    deep = rrc.preset_to_args("deep")
    assert "--pr_reviewer.num_max_findings=6" in deep
    assert "--pr_reviewer.finding_confidence_threshold=0.5" in deep
    fast = rrc.preset_to_args("fast")
    assert "--pr_reviewer.num_max_findings=2" in fast
    assert "--pr_reviewer.finding_confidence_threshold=0.75" in fast
    assert rrc.preset_to_args("nope") == []
    assert rrc.preset_to_args("") == []


# ---------------------------------------------------------------------------
# pr_processing.apply_repo_review_file_filter
# ---------------------------------------------------------------------------

class _F:
    def __init__(self, filename, old_filename=None):
        self.filename = filename
        self.old_filename = old_filename


class _Provider:
    repo = "o/r"

    def __init__(self, files):
        self._files = files

    def get_diff_files(self):
        return self._files


def test_apply_repo_review_file_filter(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"ignorePatterns": ["docs/**", "*.snap"]}), encoding="utf-8")
    provider = _Provider([_F("src/a.py"), _F("docs/guide.md"), _F("img/logo.snap")])
    provider.repo_path = str(root)
    rrc.clear_cache()
    kept = pr_processing.apply_repo_review_file_filter(provider.get_diff_files(), provider)
    assert [f.filename for f in kept] == ["src/a.py"]


def test_apply_repo_review_file_filter_no_config_passthrough(tmp_path):
    provider = _Provider([_F("docs/guide.md")])
    provider.repo_path = str(tmp_path)  # checkout exists, no config file
    rrc.clear_cache()
    files = provider.get_diff_files()
    assert pr_processing.apply_repo_review_file_filter(files, provider) is files


def test_apply_repo_review_file_filter_dict_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"ignorePatterns": ["fixtures/**"]}), encoding="utf-8")
    files = [{"new_path": "src/a.py"}, {"new_path": "fixtures/data.json"}]
    provider = _Provider(files)
    provider.repo_path = str(root)
    rrc.clear_cache()
    kept = pr_processing.apply_repo_review_file_filter(files, provider)
    assert kept == [{"new_path": "src/a.py"}]


# ---------------------------------------------------------------------------
# github_app preset expansion (thin wiring, no network)
# ---------------------------------------------------------------------------

def test_expand_review_preset():
    from pr_agent.servers import github_app as ga

    out = ga._expand_review_preset("/review deep")
    assert out.startswith("/review --pr_reviewer.num_max_findings=6")
    assert "--pr_reviewer.finding_confidence_threshold=0.5" in out

    out = ga._expand_review_preset("/review fast")
    assert "--pr_reviewer.num_max_findings=2" in out

    # Non-preset and non-review commands pass through untouched.
    assert ga._expand_review_preset("/review") == "/review"
    assert ga._expand_review_preset("/review -i") == "/review -i"
    assert ga._expand_review_preset("/ask deep") == "/ask deep"
    assert ga._expand_review_preset("/review deeper") == "/review deeper"
    # Trailing args are preserved.
    out = ga._expand_review_preset("/review deep --pr_reviewer.foo=bar")
    assert out.endswith("--pr_reviewer.foo=bar")
