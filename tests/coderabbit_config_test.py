"""Tests for CodeRabbit-parity config keys in repo_review_config.

Covers ``pathInstructions``/``pathFilters``/``profile`` sanitizing,
pathFilters include/exclude semantics in ``is_ignored_path`` and the
pr_processing file filter, ``path_instruction_blocks`` matching/bounds,
profile -> overrides mapping with strictness precedence, and the
``.coderabbit.yaml``/``.coderabbit.yml`` fallback reader.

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
# _sanitize: pathInstructions
# ---------------------------------------------------------------------------

def test_sanitize_path_instructions_basic():
    cfg = rrc._sanitize({"pathInstructions": [
        {"path": "src/**", "instructions": "keep it typed"},
        {"path": "*.md", "instructions": "docs only"},
    ]})
    assert cfg["pathInstructions"] == [
        {"path": "src/**", "instructions": "keep it typed"},
        {"path": "*.md", "instructions": "docs only"},
    ]


def test_sanitize_path_instructions_caps_entries_at_10():
    entries = [{"path": f"d{i}/**", "instructions": f"rule {i}"} for i in range(15)]
    cfg = rrc._sanitize({"pathInstructions": entries})
    assert len(cfg["pathInstructions"]) == 10
    assert cfg["pathInstructions"][0]["path"] == "d0/**"
    assert cfg["pathInstructions"][-1]["path"] == "d9/**"


def test_sanitize_path_instructions_truncates_long_text():
    cfg = rrc._sanitize({"pathInstructions": [
        {"path": "a/**", "instructions": "x" * 5000}]})
    assert len(cfg["pathInstructions"][0]["instructions"]) == 2000


def test_sanitize_path_instructions_drops_bad_entries():
    cfg = rrc._sanitize({"pathInstructions": [
        "not-a-dict",
        {"path": "", "instructions": "no path"},
        {"path": "a/**"},
        {"path": "b/**", "instructions": "   "},
        {"path": " c/** ", "instructions": " ok "},
        42,
    ]})
    assert cfg["pathInstructions"] == [
        {"path": "c/**", "instructions": "ok"}]


def test_sanitize_path_instructions_non_list_dropped():
    assert "pathInstructions" not in rrc._sanitize({"pathInstructions": "src/**"})
    assert "pathInstructions" not in rrc._sanitize({"pathInstructions": {}})
    assert "pathInstructions" not in rrc._sanitize({"pathInstructions": []})


# ---------------------------------------------------------------------------
# _sanitize: pathFilters + profile
# ---------------------------------------------------------------------------

def test_sanitize_path_filters_lists():
    cfg = rrc._sanitize({"pathFilters": {
        "include": ["src/**", "lib/*.py", 7, ""],
        "exclude": ["**/*.lock", "vendor/**"],
    }})
    assert cfg["pathFilters"] == {
        "include": ["src/**", "lib/*.py"],
        "exclude": ["**/*.lock", "vendor/**"],
    }


def test_sanitize_path_filters_drops_empty_and_non_dict():
    assert "pathFilters" not in rrc._sanitize({"pathFilters": {}})
    assert "pathFilters" not in rrc._sanitize(
        {"pathFilters": {"include": [], "exclude": []}})
    assert "pathFilters" not in rrc._sanitize({"pathFilters": ["src/**"]})
    assert "pathFilters" not in rrc._sanitize({"pathFilters": "src/**"})


def test_sanitize_profile_values():
    for value in ("quiet", "chill", "assertive"):
        assert rrc._sanitize({"profile": value})["profile"] == value
    # Case-insensitive, normalized to lowercase.
    assert rrc._sanitize({"profile": "Quiet"})["profile"] == "quiet"


def test_sanitize_profile_invalid_dropped():
    assert "profile" not in rrc._sanitize({"profile": "loud"})
    assert "profile" not in rrc._sanitize({"profile": 3})
    assert "profile" not in rrc._sanitize({"profile": None})


# ---------------------------------------------------------------------------
# is_ignored_path: pathFilters semantics
# ---------------------------------------------------------------------------

def test_path_filters_exclude_match_ignored():
    cfg = {"pathFilters": {"exclude": ["docs/**", "*.snap"]}}
    assert rrc.is_ignored_path(cfg, "docs/guide.md")
    assert rrc.is_ignored_path(cfg, "img/logo.snap")
    assert not rrc.is_ignored_path(cfg, "src/main.py")


def test_path_filters_include_allowlist():
    cfg = {"pathFilters": {"include": ["src/**"]}}
    assert not rrc.is_ignored_path(cfg, "src/a/b.py")
    assert rrc.is_ignored_path(cfg, "tests/test_a.py")
    assert rrc.is_ignored_path(cfg, "README.md")


def test_path_filters_exclude_wins_over_include():
    cfg = {"pathFilters": {
        "include": ["src/**"], "exclude": ["src/gen/**"]}}
    assert not rrc.is_ignored_path(cfg, "src/main.py")
    assert rrc.is_ignored_path(cfg, "src/gen/output.py")


def test_path_filters_include_only_excludes_nonmatches():
    cfg = {"pathFilters": {"include": ["*.py"]}}
    assert not rrc.is_ignored_path(cfg, "src/main.py")  # basename match
    assert rrc.is_ignored_path(cfg, "src/main.rs")


def test_path_filters_basename_semantics():
    cfg = {"pathFilters": {"exclude": ["*.min.js"]}}
    assert rrc.is_ignored_path(cfg, "static/app.min.js")
    assert not rrc.is_ignored_path(cfg, "static/app.js")


def test_path_filters_combined_with_ignore_patterns():
    cfg = {
        "ignorePatterns": ["docs/**"],
        "pathFilters": {"include": ["src/**"], "exclude": ["src/legacy/**"]},
    }
    assert rrc.is_ignored_path(cfg, "docs/x.md")          # ignorePatterns
    assert rrc.is_ignored_path(cfg, "tests/t.py")        # include allowlist
    assert rrc.is_ignored_path(cfg, "src/legacy/old.py")  # pathFilters exclude
    assert not rrc.is_ignored_path(cfg, "src/new.py")


def test_path_filters_malformed_ignored():
    assert not rrc.is_ignored_path({"pathFilters": "src/**"}, "a.py")
    assert not rrc.is_ignored_path({"pathFilters": {"include": "src/**"}}, "a.py")


# ---------------------------------------------------------------------------
# path_instruction_blocks
# ---------------------------------------------------------------------------

def _pi_cfg(entries):
    return {"pathInstructions": entries}


def test_path_instruction_blocks_match_and_format():
    cfg = _pi_cfg([{"path": "src/**", "instructions": "keep it typed"}])
    blocks = rrc.path_instruction_blocks(cfg, ["src/a/b.py", "README.md"])
    assert blocks == ["### Path instructions: src/**\nkeep it typed"]


def test_path_instruction_blocks_skip_unmatched():
    cfg = _pi_cfg([
        {"path": "src/**", "instructions": "typed"},
        {"path": "docs/**", "instructions": "docs"},
    ])
    blocks = rrc.path_instruction_blocks(cfg, ["src/a.py"])
    assert len(blocks) == 1
    assert "src/**" in blocks[0]


def test_path_instruction_blocks_dedupe_identical_pairs():
    cfg = _pi_cfg([
        {"path": "src/**", "instructions": "same"},
        {"path": "src/**", "instructions": "same"},
    ])
    assert len(rrc.path_instruction_blocks(cfg, ["src/a.py"])) == 1


def test_path_instruction_blocks_same_glob_diff_instructions():
    cfg = _pi_cfg([
        {"path": "src/**", "instructions": "one"},
        {"path": "src/**", "instructions": "two"},
    ])
    blocks = rrc.path_instruction_blocks(cfg, ["src/a.py"])
    assert len(blocks) == 2


def test_path_instruction_blocks_max_chars_cap():
    cfg = _pi_cfg([
        {"path": f"d{i}/**", "instructions": "x" * 500}
        for i in range(10)
    ])
    names = [f"d{i}/f.py" for i in range(10)]
    blocks = rrc.path_instruction_blocks(cfg, names, max_chars=2000)
    total = sum(len(b) for b in blocks)
    assert total <= 2000
    assert len(blocks) >= 2  # several fit, not just one


def test_path_instruction_blocks_empty_inputs():
    assert rrc.path_instruction_blocks({}, ["a.py"]) == []
    assert rrc.path_instruction_blocks(_pi_cfg([]), ["a.py"]) == []
    cfg = _pi_cfg([{"path": "a/**", "instructions": "x"}])
    assert rrc.path_instruction_blocks(cfg, []) == []
    assert rrc.path_instruction_blocks(cfg, None) == []
    assert rrc.path_instruction_blocks(None, ["a.py"]) == []


def test_path_instruction_blocks_basename_match():
    cfg = _pi_cfg([{"path": "*.md", "instructions": "docs"}])
    assert rrc.path_instruction_blocks(cfg, ["docs/guide.md"])


# ---------------------------------------------------------------------------
# strictness_to_overrides: profile mapping + precedence
# ---------------------------------------------------------------------------

def test_profile_quiet_overrides():
    assert rrc.strictness_to_overrides({"profile": "quiet"}) == {
        "num_max_findings": 1, "finding_confidence_threshold": 0.8}


def test_profile_chill_is_default():
    assert rrc.strictness_to_overrides({"profile": "chill"}) == {}


def test_profile_assertive_overrides():
    assert rrc.strictness_to_overrides({"profile": "assertive"}) == {
        "num_max_findings": 5, "finding_confidence_threshold": 0.45}


def test_strictness_wins_over_profile():
    cfg = {"strictness": 1, "profile": "quiet"}
    assert rrc.strictness_to_overrides(cfg) == {
        "num_max_findings": 5, "finding_confidence_threshold": 0.45}
    cfg = {"strictness": 2, "profile": "assertive"}
    assert rrc.strictness_to_overrides(cfg) == {}


def test_no_profile_no_strictness_default():
    assert rrc.strictness_to_overrides({}) == {}
    assert rrc.strictness_to_overrides({"profile": "bogus"}) == {}


# ---------------------------------------------------------------------------
# .coderabbit.yaml / .coderabbit.yml reader
# ---------------------------------------------------------------------------

def _write(root: Path, name: str, text: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_coderabbit_yaml_local_full_mapping(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml", """
reviews:
  profile: assertive
  path_filters:
    - "src/**"
    - "!src/gen/**"
    - "*.md"
  path_instructions:
    - path: "src/**"
      instructions: "keep it typed"
  request_changes_workflow: true
  high_level_summary: true
""")
    provider = FakeProvider()
    provider.repo_path = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["profile"] == "assertive"
    assert cfg["pathFilters"] == {
        "include": ["src/**", "*.md"],
        "exclude": ["src/gen/**"],
    }
    assert cfg["pathInstructions"] == [
        {"path": "src/**", "instructions": "keep it typed"}]
    # Unrelated CodeRabbit keys are ignored silently.
    assert "request_changes_workflow" not in cfg
    assert provider.fetches == []


def test_coderabbit_yml_extension_accepted(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yml", "reviews:\n  profile: quiet\n")
    provider = FakeProvider()
    provider.repo_root = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["profile"] == "quiet"


def test_shino_json_wins_over_coderabbit_local(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".shino-review.json", json.dumps({"strictness": 3}))
    _write(root, ".coderabbit.yaml", "reviews:\n  profile: assertive\n")
    provider = FakeProvider()
    provider.repo_path = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg == {"strictness": 3}


def test_shino_dotgithub_wins_over_coderabbit_local(tmp_path):
    root = tmp_path / "repo"
    (root / ".github").mkdir(parents=True)
    _write(root, ".github/shino-review.json", json.dumps({"reviewDrafts": False}))
    _write(root, ".coderabbit.yaml", "reviews:\n  profile: quiet\n")
    provider = FakeProvider()
    provider.repo_root = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg == {"reviewDrafts": False}


def test_coderabbit_remote_fallback_order():
    provider = FakeProvider(files={
        ".coderabbit.yaml": "reviews:\n  profile: chill\n",
    })
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["profile"] == "chill"
    assert provider.fetches == [
        ".shino-review.json",
        ".github/shino-review.json",
        ".coderabbit.yaml",
    ]


def test_shino_remote_wins_over_coderabbit_remote():
    provider = FakeProvider(files={
        ".github/shino-review.json": json.dumps({"strictness": 1}),
        ".coderabbit.yaml": "reviews:\n  profile: assertive\n",
    })
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg == {"strictness": 1}
    # coderabbit candidates are never probed once a shino file is found.
    assert ".coderabbit.yaml" not in provider.fetches


def test_coderabbit_malformed_yaml_treated_absent(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml", "reviews: [unclosed\n  : : :")
    provider = FakeProvider()
    provider.repo_path = str(root)
    assert rrc.load_repo_review_config("o/r", provider) == {}


def test_coderabbit_yaml_warns_once(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml", "reviews: [unclosed\n  : : :")
    warnings = []

    class _Log:
        def warning(self, msg, *a, **k):
            warnings.append(str(msg))

        def debug(self, *a, **k):
            pass

        def info(self, *a, **k):
            pass

    monkeypatch.setattr(rrc, "get_logger", lambda: _Log())
    # Two different repos share the same checkout root -> same source_desc,
    # so the malformed-YAML warning fires only once.
    for repo in ("o/r1", "o/r2"):
        provider = FakeProvider(repo=repo)
        provider.repo_path = str(root)
        assert rrc.load_repo_review_config(repo, provider) == {}
    yaml_warnings = [m for m in warnings if "YAML" in m]
    assert len(yaml_warnings) == 1


def test_coderabbit_yaml_non_mapping_treated_absent(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml", "- just\n- a\n- list\n")
    provider = FakeProvider()
    provider.repo_path = str(root)
    assert rrc.load_repo_review_config("o/r", provider) == {}


def test_coderabbit_yaml_without_reviews_empty(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml", "language: en-US\ntone_instructions: hi\n")
    provider = FakeProvider()
    provider.repo_path = str(root)
    assert rrc.load_repo_review_config("o/r", provider) == {}


def test_coderabbit_path_filters_dict_form(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml", """
reviews:
  path_filters:
    include: ["src/**"]
    exclude: ["src/gen/**"]
""")
    provider = FakeProvider()
    provider.repo_path = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["pathFilters"] == {
        "include": ["src/**"], "exclude": ["src/gen/**"]}


def test_coderabbit_path_instructions_sanitized(tmp_path):
    entries = "\n".join(
        f"    - path: 'd{i}/**'\n      instructions: 'rule {i}'"
        for i in range(12))
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml",
           f"reviews:\n  path_instructions:\n{entries}\n")
    provider = FakeProvider()
    provider.repo_path = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert len(cfg["pathInstructions"]) == 10
    assert cfg["pathInstructions"][0]["path"] == "d0/**"


def test_coderabbit_remote_malformed_yaml_absent(tmp_path):
    provider = FakeProvider(files={
        ".coderabbit.yml": "reviews: [bad\n",
    })
    assert rrc.load_repo_review_config("o/r", provider) == {}


# ---------------------------------------------------------------------------
# pr_processing.apply_repo_review_file_filter with pathFilters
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


def test_file_filter_path_filters_include_exclude(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".shino-review.json", json.dumps({"pathFilters": {
        "include": ["src/**"],
        "exclude": ["src/gen/**"],
    }}))
    provider = _Provider([
        _F("src/a.py"), _F("src/gen/out.py"), _F("tests/t.py"), _F("README.md"),
    ])
    provider.repo_path = str(root)
    rrc.clear_cache()
    kept = pr_processing.apply_repo_review_file_filter(
        provider.get_diff_files(), provider)
    assert [f.filename for f in kept] == ["src/a.py"]


def test_file_filter_path_filters_only_no_ignore_patterns(tmp_path):
    """pathFilters alone must trigger filtering (no ignorePatterns key)."""
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".shino-review.json",
           json.dumps({"pathFilters": {"exclude": ["docs/**"]}}))
    provider = _Provider([_F("src/a.py"), _F("docs/guide.md")])
    provider.repo_path = str(root)
    rrc.clear_cache()
    kept = pr_processing.apply_repo_review_file_filter(
        provider.get_diff_files(), provider)
    assert [f.filename for f in kept] == ["src/a.py"]


def test_file_filter_coderabbit_yaml_path_filters(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _write(root, ".coderabbit.yaml",
           "reviews:\n  path_filters:\n    - 'src/**'\n    - '!*.lock'\n")
    provider = _Provider([_F("src/a.py"), _F("src/b.lock"), _F("tests/t.py")])
    provider.repo_path = str(root)
    rrc.clear_cache()
    kept = pr_processing.apply_repo_review_file_filter(
        provider.get_diff_files(), provider)
    assert [f.filename for f in kept] == ["src/a.py"]


# ---------------------------------------------------------------------------
# PRReviewer._attach_path_instructions wiring
# ---------------------------------------------------------------------------

def _bare_reviewer(cfg, changed_paths):
    from pr_agent.tools.pr_reviewer import PRReviewer

    reviewer = PRReviewer.__new__(PRReviewer)
    reviewer.vars = {"repo_context": "EXISTING CONTEXT"}
    reviewer._repo_review_cfg_cache = cfg
    reviewer.git_provider = type("P", (), {})()
    reviewer.git_provider.get_pr_file_paths = lambda: list(changed_paths)
    reviewer.git_provider.get_diff_files = lambda: []
    return reviewer


def test_attach_path_instructions_appends_block():
    reviewer = _bare_reviewer(
        {"pathInstructions": [
            {"path": "src/**", "instructions": "keep it typed"},
            {"path": "docs/**", "instructions": "no match"},
        ]},
        ["src/a.py"],
    )
    reviewer._attach_path_instructions()
    ctx = reviewer.vars["repo_context"]
    assert "EXISTING CONTEXT" in ctx
    assert "### Path instructions: src/**\nkeep it typed" in ctx
    assert "docs/**" not in ctx
    assert "path instructions" in reviewer._context_sources


def test_attach_path_instructions_idempotent():
    reviewer = _bare_reviewer(
        {"pathInstructions": [
            {"path": "src/**", "instructions": "keep it typed"}]},
        ["src/a.py"],
    )
    reviewer._attach_path_instructions()
    reviewer._attach_path_instructions()
    ctx = reviewer.vars["repo_context"]
    assert ctx.count("### Path instructions:") == 1


def test_attach_path_instructions_no_match_noop():
    reviewer = _bare_reviewer(
        {"pathInstructions": [
            {"path": "docs/**", "instructions": "x"}]},
        ["src/a.py"],
    )
    reviewer._attach_path_instructions()
    assert reviewer.vars["repo_context"] == "EXISTING CONTEXT"


def test_attach_path_instructions_no_config_noop():
    reviewer = _bare_reviewer({}, ["src/a.py"])
    reviewer._attach_path_instructions()
    assert reviewer.vars["repo_context"] == "EXISTING CONTEXT"
