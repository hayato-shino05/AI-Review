"""Tests for BugBot-parity features: review size caps and linguist-generated exclusion.

Covers .shino-review.json maxFiles/maxHunks sanitizing, [config]
max_review_files/max_review_hunks truncation in pr_processing, and root
.gitattributes `linguist-generated` parsing/matching/filtering.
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
from pr_agent.algo.types import FilePatchInfo  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_caches(monkeypatch):
    rrc.clear_cache()
    pr_processing.clear_gitattributes_cache()
    monkeypatch.delenv(rrc._ENV_ROOT, raising=False)
    yield
    rrc.clear_cache()
    pr_processing.clear_gitattributes_cache()


class _Provider:
    """Minimal provider: repo slug, optional local checkout, optional file API."""

    def __init__(self, files=None, repo="o/r"):
        self.repo = repo
        self._files = dict(files or {})
        self.fetches = []
        self.filtered_diff_file_names = []

    def get_repo_file_content(self, file_path, from_default_branch=False):
        self.fetches.append(file_path)
        return self._files.get(file_path, "")


def _f(name, hunks=0, patch=None):
    if patch is None:
        patch = "".join(f"@@ -{i} +{i} @@\n-old\n+new\n" for i in range(hunks))
    return FilePatchInfo(base_file="", head_file="", patch=patch, filename=name)


class _Settings:
    def __init__(self, cfg):
        self.config = cfg


def _patch_settings(monkeypatch, **cfg):
    monkeypatch.setattr(
        pr_processing, "get_settings",
        lambda use_context=True: _Settings(cfg))


# ---------------------------------------------------------------------------
# repo_review_config._sanitize: maxFiles / maxHunks
# ---------------------------------------------------------------------------

def test_sanitize_maxfiles_maxhunks():
    cfg = rrc._sanitize({"maxFiles": 10, "maxHunks": 0})
    assert cfg["maxFiles"] == 10
    assert cfg["maxHunks"] == 0  # explicit 0 = unlimited override is kept


def test_sanitize_maxfiles_rejects_bad_values():
    cfg = rrc._sanitize({
        "maxFiles": -1, "maxHunks": "many", "maxFiles2": 5,
    })
    assert "maxFiles" not in cfg
    assert "maxHunks" not in cfg
    cfg = rrc._sanitize({"maxFiles": True, "maxHunks": 2.5})
    assert "maxFiles" not in cfg  # bool is an int subclass; rejected
    assert "maxHunks" not in cfg


def test_sanitize_maxfiles_clamped_to_500():
    cfg = rrc._sanitize({"maxFiles": 9999, "maxHunks": 600})
    assert cfg["maxFiles"] == 500
    assert cfg["maxHunks"] == 500


def test_load_maxfiles_from_local_checkout(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"maxFiles": 3, "maxHunks": 7}), encoding="utf-8")
    provider = _Provider()
    provider.repo_path = str(root)
    cfg = rrc.load_repo_review_config("o/r", provider)
    assert cfg["maxFiles"] == 3
    assert cfg["maxHunks"] == 7


# ---------------------------------------------------------------------------
# gitattributes parsing
# ---------------------------------------------------------------------------

def test_parse_linguist_generated_patterns():
    text = (
        "# a comment\n"
        "\n"
        "*.min.js linguist-generated\n"
        "dist/** linguist-generated -text\n"
        "docs/*.md text\n"
        "foo linguist-vendored\n"
        "bar.txt -linguist-generated\n"
        "baz linguist-generated\n"
        "single-token-line\n"
    )
    patterns = pr_processing.parse_linguist_generated_patterns(text)
    assert patterns == ("*.min.js", "dist/**", "baz")


def test_parse_empty_and_none():
    assert pr_processing.parse_linguist_generated_patterns("") == ()
    assert pr_processing.parse_linguist_generated_patterns(None) == ()


# ---------------------------------------------------------------------------
# gitattributes pattern matching
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("pattern,path,expected", [
    ("*.min.js", "src/app.min.js", True),     # no slash -> basename at any depth
    ("*.min.js", "app.min.js", True),
    ("*.min.js", "src/app.min.jsx", False),
    ("*.min.js", "src/min.js/app.py", False),
    ("dist/**", "dist/a/b.js", True),          # trailing /** subtree
    ("dist/**", "dist/x", True),
    ("dist/**", "src/dist/x", False),          # slash -> anchored at root
    ("docs/*.md", "docs/a.md", True),
    ("docs/*.md", "docs/sub/a.md", False),     # '*' does not cross '/'
    ("**/gen_*.py", "a/b/gen_x.py", True),
    ("**/gen_*.py", "gen_x.py", True),
    ("/locked/**", "locked/f.txt", True),      # leading / anchors at root
    ("src/file?.txt", "src/file1.txt", True),
    ("src/file?.txt", "src/file12.txt", False),
])
def test_gitattributes_pattern_matches(pattern, path, expected):
    assert pr_processing.gitattributes_pattern_matches(pattern, path) is expected


def test_is_linguist_generated_file():
    patterns = ("*.min.js", "dist/**")
    assert pr_processing.is_linguist_generated_file(patterns, "a/b.min.js")
    assert pr_processing.is_linguist_generated_file(patterns, "dist/x/y.js")
    assert not pr_processing.is_linguist_generated_file(patterns, "src/main.py")
    assert not pr_processing.is_linguist_generated_file((), "a/b.min.js")
    assert not pr_processing.is_linguist_generated_file(patterns, "")


# ---------------------------------------------------------------------------
# linguist-generated filter through apply_repo_review_file_filter
# ---------------------------------------------------------------------------

def test_apply_filter_excludes_linguist_generated_local(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".gitattributes").write_text(
        "generated/** linguist-generated\n*.snap linguist-generated\n",
        encoding="utf-8")
    provider = _Provider()
    provider.repo_path = str(root)
    files = [_f("src/a.py"), _f("generated/out.py"), _f("img/logo.snap")]
    kept = pr_processing.apply_repo_review_file_filter(files, provider)
    assert [f.filename for f in kept] == ["src/a.py"]


def test_apply_filter_linguist_generated_remote_fetch():
    provider = _Provider(files={
        ".gitattributes": "vendor/** linguist-generated\n",
    })
    files = [_f("src/a.py"), _f("vendor/lib/x.c")]
    kept = pr_processing.apply_repo_review_file_filter(files, provider)
    assert [f.filename for f in kept] == ["src/a.py"]
    assert ".gitattributes" in provider.fetches


def test_apply_filter_no_gitattributes_passthrough(tmp_path):
    provider = _Provider()
    provider.repo_path = str(tmp_path)  # checkout exists, no .gitattributes
    files = [_f("docs/guide.md")]
    assert pr_processing.apply_repo_review_file_filter(files, provider) is files


def test_apply_filter_linguist_and_ignore_patterns_compose(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"ignorePatterns": ["docs/**"]}), encoding="utf-8")
    (root / ".gitattributes").write_text(
        "gen/** linguist-generated\n", encoding="utf-8")
    provider = _Provider()
    provider.repo_path = str(root)
    files = [_f("src/a.py"), _f("docs/guide.md"), _f("gen/x.py")]
    kept = pr_processing.apply_repo_review_file_filter(files, provider)
    assert [f.filename for f in kept] == ["src/a.py"]


# ---------------------------------------------------------------------------
# apply_review_size_caps
# ---------------------------------------------------------------------------

def test_size_caps_unlimited_passthrough():
    provider = _Provider()
    files = [_f("a.py"), _f("b.py")]
    assert pr_processing.apply_review_size_caps(files, provider) is files


def test_size_caps_max_files_global(monkeypatch):
    _patch_settings(monkeypatch, max_review_files=2, max_review_hunks=0)
    provider = _Provider()
    files = [_f("a.py"), _f("b.py"), _f("c.py")]
    kept = pr_processing.apply_review_size_caps(files, provider)
    assert [f.filename for f in kept] == ["a.py", "b.py"]
    assert provider.filtered_diff_file_names == ["c.py"]


def test_size_caps_max_hunks_greedy(monkeypatch):
    _patch_settings(monkeypatch, max_review_files=0, max_review_hunks=3)
    provider = _Provider()
    files = [_f("a.py", hunks=2), _f("b.py", hunks=2), _f("c.py", hunks=1)]
    kept = pr_processing.apply_review_size_caps(files, provider)
    # b.py would push cumulative hunks to 4 > 3 and is skipped; c.py still fits.
    assert [f.filename for f in kept] == ["a.py", "c.py"]
    assert provider.filtered_diff_file_names == ["b.py"]


def test_size_caps_first_file_always_admitted(monkeypatch):
    _patch_settings(monkeypatch, max_review_files=0, max_review_hunks=1)
    provider = _Provider()
    files = [_f("big.py", hunks=10), _f("small.py", hunks=1)]
    kept = pr_processing.apply_review_size_caps(files, provider)
    assert [f.filename for f in kept] == ["big.py"]
    assert provider.filtered_diff_file_names == ["small.py"]


def test_size_caps_repo_override_wins(tmp_path, monkeypatch):
    # Global allows 10 files; repo config caps at 1.
    _patch_settings(monkeypatch, max_review_files=10, max_review_hunks=0)
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"maxFiles": 1}), encoding="utf-8")
    provider = _Provider()
    provider.repo_path = str(root)
    files = [_f("a.py"), _f("b.py")]
    kept = pr_processing.apply_review_size_caps(files, provider)
    assert [f.filename for f in kept] == ["a.py"]
    assert provider.filtered_diff_file_names == ["b.py"]


def test_size_caps_repo_zero_overrides_global(tmp_path, monkeypatch):
    # Repo explicitly sets maxFiles=0 (unlimited), beating a global cap.
    _patch_settings(monkeypatch, max_review_files=1, max_review_hunks=0)
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"maxFiles": 0}), encoding="utf-8")
    provider = _Provider()
    provider.repo_path = str(root)
    files = [_f("a.py"), _f("b.py")]
    assert pr_processing.apply_review_size_caps(files, provider) is files


def test_size_caps_noted_files_dedup(monkeypatch):
    _patch_settings(monkeypatch, max_review_files=1, max_review_hunks=0)
    provider = _Provider()
    provider.filtered_diff_file_names = ["c.py"]
    files = [_f("a.py"), _f("b.py"), _f("c.py")]
    pr_processing.apply_review_size_caps(files, provider)
    assert provider.filtered_diff_file_names == ["c.py", "b.py"]


def test_size_caps_dict_files(monkeypatch):
    _patch_settings(monkeypatch, max_review_files=1, max_review_hunks=0)
    provider = _Provider()
    files = [{"new_path": "a.py", "patch": "@@ -1 +1 @@\n-x\n+y"},
             {"new_path": "b.py", "patch": ""}]
    kept = pr_processing.apply_review_size_caps(files, provider)
    assert kept == [{"new_path": "a.py", "patch": "@@ -1 +1 @@\n-x\n+y"}]
    assert provider.filtered_diff_file_names == ["b.py"]


def test_review_size_limits_resolution(tmp_path, monkeypatch):
    _patch_settings(monkeypatch, max_review_files=7, max_review_hunks=9)
    provider = _Provider()
    assert pr_processing._review_size_limits(provider) == (7, 9)
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".shino-review.json").write_text(
        json.dumps({"maxHunks": 3}), encoding="utf-8")
    provider.repo_path = str(root)
    rrc.clear_cache()
    assert pr_processing._review_size_limits(provider) == (7, 3)
