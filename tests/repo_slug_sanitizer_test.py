"""P0-4: repo-slug -> filesystem path sanitization regression tests.

Crafted slugs ("../", "..", separators) must never produce a path outside
``repo_memory_root()`` for the feedback dir, learnings store, or the shared
``safe_repo_stem``/``repo_memory_path`` helpers.
"""

from pr_agent.algo import repo_learnings
from pr_agent.algo.repo_memory import (
    repo_memory_path,
    repo_memory_root,
    safe_repo_stem,
)


class TestSafeRepoStem:
    def test_normal_slug(self):
        assert safe_repo_stem("owner/repo") == "owner_repo"
        assert safe_repo_stem("owner/repo", joiner="__") == "owner__repo"

    def test_dotdot_cannot_escape(self):
        for slug in ("../../etc", "a/b/../../c", "..", ".", "../x", "x/.."):
            stem = safe_repo_stem(slug)
            assert stem is None or ("/" not in stem and "\\" not in stem
                                    and stem not in (".", ".."))

    def test_separators_never_survive(self):
        for slug in ("a/b/c", "a\\b", "a//b", "owner/name;rm -rf"):
            stem = safe_repo_stem(slug)
            assert stem is not None
            assert "/" not in stem and "\\" not in stem

    def test_empty_and_none(self):
        assert safe_repo_stem("") is None
        assert safe_repo_stem(None) is None
        assert safe_repo_stem("///") is None
        assert safe_repo_stem("...") is None

    def test_leading_trailing_dots_stripped(self):
        assert safe_repo_stem(".hidden/repo") == "hidden_repo"
        assert safe_repo_stem("owner/repo.") == "owner_repo"


class TestRepoMemoryPath:
    def test_stays_inside_root(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path))
        root = repo_memory_root().resolve()
        for slug in ("../../etc", "a/b/../../c", "owner/repo", ".."):
            stem = safe_repo_stem(slug)
            if stem is None:
                continue
            path = repo_memory_path(stem)
            assert path is not None
            assert path.resolve().is_relative_to(root)

    def test_absolute_and_dotdot_parts_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path))
        assert repo_memory_path("..", "escape") is None
        # An absolute part discards the root in joinpath; containment still fails closed.
        assert repo_memory_path(str(tmp_path.parent)) is None
        assert repo_memory_path("..") is None


class TestLearningsPathContainment:
    def test_hostile_slugs_stay_under_root(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path))
        root = repo_memory_root().resolve()
        for slug in ("../../etc", "a/b/../../c", "..", "owner/repo"):
            path = repo_learnings.learnings_path(slug)
            if path is None:
                continue
            assert path.resolve().is_relative_to(root)
            assert path.name.endswith(".jsonl")

    def test_repo_slug_file_wrapper(self):
        assert repo_learnings._repo_slug_file("owner/repo") == "owner__repo"
        assert repo_learnings._repo_slug_file("../../etc") is not None
        stem = repo_learnings._repo_slug_file("../../etc")
        assert "/" not in stem and "\\" not in stem
