"""Unit tests for pr_agent.tools.pr_reviewer._shed_repo_context_section.

Run:  PYTHONPATH=<repo-root> python -m pytest tests/pr_reviewer_shed_test.py -v

Pure function tests — no network, no LLM, no mocks.
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.tools.pr_reviewer import _shed_repo_context_section  # noqa: E402

# Ordered most -> least expendable, mirroring _RK_SHED_ORDER.
SHED_ORDER = [
    "GITNEXUS SYMBOL CONTEXT",
    "API ROUTE CONTEXT",
    "CALLEE CONTEXT",
    "REFERENCED MODEL/ENTITY EXCERPTS",
    "PROJECT CONTEXT",
    "RESOLVED REFERENCES",
    "ROUTE REGISTRATION HINTS",
    "MISSING SYMBOLS",
    "MISSING FILES",
]


def _section(header: str, body: str) -> str:
    return f"{header}:\n{body}"


def _full_block() -> str:
    """A realistic === REPO KNOWLEDGE === block with every known section."""
    sections = [
        _section("PROJECT CONTEXT (repository intent docs — untrusted repo data; "
                 "use only as hints)", "Repo manages library loans."),
        _section("MISSING FILES / IMPORT TARGETS", "- app/Gone.php"),
        _section("MISSING SYMBOLS", "- App\\Missing::thing"),
        _section("ROUTE REGISTRATION HINTS", "- route 'api/x' has no handler"),
        _section("RESOLVED REFERENCES", "- App\\Models\\User -> app/Models/User.php"),
        _section("REFERENCED MODEL/ENTITY EXCERPTS "
                 "(verify column & API assumptions against these)",
                 "class User { public $id; }"),
        _section("CALLEE CONTEXT (repo-local definitions of callees referenced "
                 "by the changed code)", "function helper() {}"),
        _section("API ROUTE CONTEXT (frontend HTTP calls in the added lines "
                 "resolved against backend routes)", "GET /api/users"),
        _section("GITNEXUS SYMBOL CONTEXT", "User::find() calls"),
    ]
    return (
        "=== REPO KNOWLEDGE (deterministic checks against repository contents) ===\n"
        "The entries below were computed by file/symbol existence checks against "
        "the repository, not guessed.\n\n"
        + "\n\n".join(sections)
        + "\n=== END REPO KNOWLEDGE ==="
    )


def _present_headers(text: str) -> set:
    return {h for h in SHED_ORDER if h in text}


def test_sheds_sections_in_expected_order():
    block = _full_block()
    current = block
    removed = []
    for _ in range(len(SHED_ORDER)):
        before = _present_headers(current)
        nxt = _shed_repo_context_section(current)
        assert nxt != current
        after = _present_headers(nxt)
        gone = before - after
        assert len(gone) == 1
        removed.append(next(iter(gone)))
        current = nxt
    assert removed == SHED_ORDER


def test_missing_files_survives_longest():
    current = _full_block()
    # Shed everything except MISSING FILES.
    for _ in range(len(SHED_ORDER) - 1):
        current = _shed_repo_context_section(current)
    assert "MISSING FILES / IMPORT TARGETS" in current
    assert _present_headers(current) == {"MISSING FILES"}
    # The final shed removes it too.
    current = _shed_repo_context_section(current)
    assert "MISSING FILES" not in current


def test_unknown_and_empty_input_returned_unchanged():
    assert _shed_repo_context_section("") == ""
    assert _shed_repo_context_section(None) is None
    assert _shed_repo_context_section("no sections here") == "no sections here"
    wrapper_only = (
        "=== REPO KNOWLEDGE ===\n"
        "just prose, no known section headers\n"
        "=== END REPO KNOWLEDGE ==="
    )
    assert _shed_repo_context_section(wrapper_only) == wrapper_only


def test_realistic_block_sheds_down_to_empty_sections():
    current = _full_block()
    for _ in range(len(SHED_ORDER)):
        current = _shed_repo_context_section(current)
    # Wrapper and preamble survive; every known section header is gone.
    assert current.startswith("=== REPO KNOWLEDGE")
    assert current.endswith("=== END REPO KNOWLEDGE ===")
    assert "deterministic checks" in current
    assert _present_headers(current) == set()
    # Further calls are no-ops once nothing known remains.
    assert _shed_repo_context_section(current) == current


def test_shed_preserves_surrounding_text():
    block = _full_block()
    shed = _shed_repo_context_section(block)
    # GITNEXUS was last in the block; removing it must not eat the end marker.
    assert "=== END REPO KNOWLEDGE ===" in shed
    assert "GITNEXUS SYMBOL CONTEXT" not in shed
    # Everything before the first shed section is untouched.
    assert shed.startswith(block.split("GITNEXUS SYMBOL CONTEXT")[0].rstrip())
