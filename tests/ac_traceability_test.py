"""Unit tests for P2-10 ticket-aware validation (AC traceability).

Covers ``shino_context_enricher._extract_ac_items`` /
``fetch_linked_issue_ac_items`` (AC parsing from enriched issue context) and
``pr_reviewer._ac_traceability_markdown`` / ``_ac_traceability_section``
(deterministic keyword matching, flag gating, cap enforcement).

No network, no LLM — providers are stubs.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/ac_traceability_test.py -v
"""
import sys
from pathlib import Path
from types import SimpleNamespace

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

import pytest  # noqa: E402

from pr_agent.algo import shino_context_enricher as enricher  # noqa: E402
from pr_agent.config_loader import get_settings  # noqa: E402
from pr_agent.tools import pr_reviewer as pr  # noqa: E402
from pr_agent.tools.pr_reviewer import PRReviewer  # noqa: E402


# ---------------------------------------------------------------------------
# _extract_ac_items — AC parsing
# ---------------------------------------------------------------------------

class TestExtractAcItems:
    def test_bullets_under_marker(self):
        body = (
            "Some description.\n\n"
            "## Acceptance Criteria\n"
            "- user can reset password\n"
            "- email is sent on reset\n"
            "- rate limit applies\n\n"
            "## Notes\n- unrelated bullet\n"
        )
        items = enricher._extract_ac_items(body)
        assert items == [
            "user can reset password",
            "email is sent on reset",
            "rate limit applies",
        ]

    def test_numbered_and_checkbox_bullets(self):
        body = "Acceptance criteria:\n1. first thing\n2) second thing\n- [ ] third thing\n"
        items = enricher._extract_ac_items(body)
        assert items == ["first thing", "second thing", "third thing"]

    def test_plain_lines_fallback(self):
        body = "Acceptance Criteria\nuser sees a confirmation\nanother plain line\n"
        items = enricher._extract_ac_items(body)
        assert items == ["user sees a confirmation", "another plain line"]

    def test_checkbox_fallback_without_marker(self):
        body = "Background text.\n- [x] deploy works\n- [ ] docs updated\n"
        items = enricher._extract_ac_items(body)
        assert items == ["deploy works", "docs updated"]

    def test_no_criteria_returns_empty(self):
        assert enricher._extract_ac_items("") == []
        assert enricher._extract_ac_items("just some prose\n- a normal bullet") == []
        assert enricher._extract_ac_items(None) == []

    def test_max_items_cap(self):
        body = "Acceptance criteria\n" + "\n".join(f"- item {i}" for i in range(15))
        items = enricher._extract_ac_items(body, max_items=5)
        assert len(items) == 5
        assert items[0] == "item 0"

    def test_item_length_capped(self):
        body = "Acceptance criteria\n- " + "x" * 500
        items = enricher._extract_ac_items(body)
        assert len(items) == 1
        assert len(items[0]) <= 200


# ---------------------------------------------------------------------------
# fetch_linked_issue_ac_items — structured fetch
# ---------------------------------------------------------------------------

class _FakeRepo:
    def __init__(self, issues):
        self._issues = issues
        self.calls = []

    def get_issue(self, num):
        self.calls.append(num)
        issue = self._issues.get(num)
        if issue is None:
            raise RuntimeError("not found")
        return issue


def _provider(issues):
    repo = _FakeRepo(issues)
    return SimpleNamespace(repo_obj=repo), repo


class TestFetchLinkedIssueAcItems:
    def test_linked_issue_ac_items(self):
        issues = {
            12: SimpleNamespace(
                title="Reset password",
                body="## Acceptance Criteria\n- user can reset password\n- email is sent",
            )
        }
        provider, repo = _provider(issues)
        items = enricher.fetch_linked_issue_ac_items(
            provider, "fix: reset flow", "Closes #12"
        )
        assert [i["issue"] for i in items] == [12, 12]
        assert items[0]["ac"] == "email is sent" or items[0]["ac"] == "user can reset password"
        assert {i["ac"] for i in items} == {"user can reset password", "email is sent"}
        assert repo.calls == [12]

    def test_no_link_returns_empty(self):
        provider, repo = _provider({12: SimpleNamespace(body="x")})
        assert enricher.fetch_linked_issue_ac_items(provider, "title", "no links") == []
        assert repo.calls == []

    def test_issue_without_ac_contributes_nothing(self):
        issues = {5: SimpleNamespace(title="t", body="no criteria here")}
        provider, _ = _provider(issues)
        assert enricher.fetch_linked_issue_ac_items(provider, "", "Fixes #5") == []

    def test_issue_fetch_error_is_fail_open(self):
        provider, _ = _provider({})  # get_issue raises for every number
        items = enricher.fetch_linked_issue_ac_items(provider, "", "Closes #9")
        assert items == []

    def test_no_repo_object_returns_empty(self):
        provider = SimpleNamespace()
        assert enricher.fetch_linked_issue_ac_items(provider, "", "Closes #9") == []

    def test_max_items_cap_across_issues(self):
        body = "Acceptance criteria\n" + "\n".join(f"- ac {i}" for i in range(8))
        issues = {n: SimpleNamespace(title="t", body=body) for n in (1, 2, 3)}
        provider, _ = _provider(issues)
        items = enricher.fetch_linked_issue_ac_items(
            provider, "", "Closes #1, closes #2, fixes #3", max_items=10
        )
        assert len(items) <= 10
        assert all(i["issue"] in (1, 2, 3) for i in items)


# ---------------------------------------------------------------------------
# _ac_traceability_markdown — deterministic matching
# ---------------------------------------------------------------------------

class TestAcTraceabilityMarkdown:
    def test_covered_by_filename(self):
        md = pr._ac_traceability_markdown(
            [{"issue": 12, "ac": "user can reset password via email"}],
            ["src/auth/password_reset.py"],
            [],
        )
        assert "## Acceptance Criteria Traceability" in md
        assert "| AC item | Status | Evidence |" in md
        assert "COVERED" in md
        assert "`src/auth/password_reset.py`" in md
        assert "Issue #12" in md

    def test_covered_by_finding(self):
        findings = [{
            "issue_header": "Missing rate limit on login endpoint",
            "issue_content": "The login endpoint has no rate limiting, allowing brute force.",
            "relevant_file": "api/login.py",
        }]
        md = pr._ac_traceability_markdown(
            [{"issue": 3, "ac": "login endpoint enforces rate limiting"}],
            [],
            findings,
        )
        assert "COVERED" in md
        assert "Missing rate limit on login endpoint" in md

    def test_uncovered_marks_dashes(self):
        md = pr._ac_traceability_markdown(
            [{"issue": 3, "ac": "database migration runs automatically"}],
            ["src/auth/password_reset.py"],
            [],
        )
        assert "UNCOVERED" in md
        assert "| — |" in md

    def test_empty_items_returns_empty(self):
        assert pr._ac_traceability_markdown([], ["a.py"], []) == ""
        assert pr._ac_traceability_markdown(None, None, None) == ""
        assert pr._ac_traceability_markdown([{"issue": 1}], ["a.py"], []) == ""

    def test_cap_enforced(self):
        items = [{"issue": i, "ac": f"totally unrelated criterion number {i} zzz"}
                 for i in range(15)]
        md = pr._ac_traceability_markdown(items, ["x.py"], [], max_items=10)
        assert md.count("| UNCOVERED |") == 10
        assert "criterion number 9" in md
        assert "criterion number 10" not in md

    def test_pipe_characters_escaped(self):
        md = pr._ac_traceability_markdown(
            [{"issue": 1, "ac": "a | b criterion"}], ["x.py"], []
        )
        assert "a \\| b criterion" in md


# ---------------------------------------------------------------------------
# _ac_traceability_section — flag gating and wiring
# ---------------------------------------------------------------------------

class _DiffFile:
    def __init__(self, filename):
        self.filename = filename


class _SectionProvider:
    def __init__(self, files):
        self.pr = SimpleNamespace(title="fix: reset flow")
        self._files = files

    def get_diff_files(self):
        return [SimpleNamespace(filename=f) for f in self._files]


def _reviewer(items, files=("src/auth/password_reset.py",)):
    reviewer = PRReviewer.__new__(PRReviewer)
    reviewer.git_provider = _SectionProvider(list(files))
    reviewer._ac_traceability_items = items
    reviewer.pr_description = "Closes #12"
    return reviewer


class TestAcTraceabilitySection:
    @pytest.fixture(autouse=True)
    def _flag(self):
        settings = get_settings()
        previous = settings.pr_reviewer.get("ac_traceability_enabled", False)
        yield settings
        settings.set("pr_reviewer.ac_traceability_enabled", previous)

    def test_flag_off_returns_empty(self, _flag):
        _flag.set("pr_reviewer.ac_traceability_enabled", False)
        reviewer = _reviewer([{"issue": 12, "ac": "reset password flow"}])
        data = {"review": {"key_issues_to_review": []}}
        assert reviewer._ac_traceability_section(data) == ""

    def test_flag_on_renders_section(self, _flag):
        _flag.set("pr_reviewer.ac_traceability_enabled", True)
        reviewer = _reviewer([{"issue": 12, "ac": "user can reset password"}])
        data = {"review": {"key_issues_to_review": [{
            "issue_header": "h", "issue_content": "c", "relevant_file": "f.py",
        }]}}
        section = reviewer._ac_traceability_section(data)
        assert "## Acceptance Criteria Traceability" in section
        assert "COVERED" in section

    def test_no_items_returns_empty(self, _flag):
        _flag.set("pr_reviewer.ac_traceability_enabled", True)
        reviewer = _reviewer([])
        assert reviewer._ac_traceability_section({"review": {}}) == ""

    def test_no_linked_issue_no_section_via_empty_items(self, _flag):
        _flag.set("pr_reviewer.ac_traceability_enabled", True)
        reviewer = _reviewer(None)
        reviewer.pr_description = "no links here"
        # lazy path: fetch returns [] because provider has no repo_obj issues API
        assert reviewer._ac_traceability_section({"review": {}}) == ""
