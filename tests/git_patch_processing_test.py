"""Tests for pr_agent.algo.git_patch_processing.process_patch_lines.

Focus: the "extra lines before hunk" comparison between the original and new
file. When the two context windows differ, the code trims the longest matching
suffix (previously an O(n^2) scan, now O(n)); when no suffix matches it falls
back to the unextended hunk. These tests pin the exact output for each branch:
suffix match, full match, no match, trailing-only difference, and unequal
context lengths (short new file).

Run:  PYTHONPATH=<repo-root> python -m pytest tests/git_patch_processing_test.py -v
"""
import sys
from pathlib import Path

REPO = str(Path(__file__).resolve().parent.parent)
sys.path.insert(0, REPO)

from pr_agent.algo.git_patch_processing import process_patch_lines  # noqa: E402

ORIG_LINES = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
ORIGINAL = "\n".join(ORIG_LINES)
SINGLE_HUNK_PATCH = "@@ -5,1 +5,1 @@\n-epsilon\n+EPSILON"


def _new_file(*replacements):
    lines = list(ORIG_LINES)
    for idx, value in replacements:
        lines[idx] = value
    return "\n".join(lines)


def test_suffix_match_trims_only_the_diverging_prefix():
    """Context differs only at the first line: the matching suffix
    (beta/gamma/delta) is kept, the divergent head is dropped."""
    new = _new_file((0, "ALPHA"), (4, "EPSILON"))
    out = process_patch_lines(SINGLE_HUNK_PATCH, ORIGINAL, 4, 1, new)
    assert out == (
        "\n@@ -2,5 +2,5 @@ \n"
        " beta\n gamma\n delta\n"
        "-epsilon\n+EPSILON\n"
        " zeta"
    )


def test_no_common_suffix_resets_to_unextended_hunk():
    """Every context line differs -> no mini match -> hunk emitted without
    before-context (after-context line is still appended)."""
    new = _new_file((0, "ALPHA"), (1, "BETA"), (2, "GAMMA"), (3, "DELTA"),
                    (4, "EPSILON"))
    out = process_patch_lines(SINGLE_HUNK_PATCH, ORIGINAL, 4, 1, new)
    assert out == "\n@@ -5,1 +5,1 @@ \n-epsilon\n+EPSILON\n zeta"


def test_trailing_only_difference_is_not_a_match():
    """Difference at the LAST context line: the original loop bound
    (i < len(delta_lines_original)) excludes the empty-suffix match, so the
    hunk resets — this pins the boundary semantics of the rewrite."""
    new = _new_file((3, "DELTA"), (4, "EPSILON"))
    out = process_patch_lines(SINGLE_HUNK_PATCH, ORIGINAL, 4, 1, new)
    assert out == "\n@@ -5,1 +5,1 @@ \n-epsilon\n+EPSILON\n zeta"


def test_identical_context_extends_fully():
    """When original and new context windows are equal, no trimming happens
    and the hunk is extended by the full requested context."""
    new = _new_file((4, "EPSILON"))
    out = process_patch_lines(SINGLE_HUNK_PATCH, ORIGINAL, 4, 1, new)
    assert out == (
        "\n@@ -1,6 +1,6 @@ \n"
        " alpha\n beta\n gamma\n delta\n"
        "-epsilon\n+EPSILON\n"
        " zeta"
    )


def test_unequal_context_lengths_reset():
    """A new file shorter than the context window yields unequal delta
    lengths; suffixes can never be equal, so the hunk resets."""
    new_short = "alpha\nbeta\nEPSILON"
    out = process_patch_lines(SINGLE_HUNK_PATCH, ORIGINAL, 4, 1, new_short)
    assert out == "\n@@ -5,1 +5,1 @@ \n-epsilon\n+EPSILON\n zeta"


def test_multiple_hunks_with_context_lines():
    """Two hunks in one patch, each extended with before/after context;
    context identical between original and new file."""
    orig = "\n".join(f"l{i}" for i in range(1, 13))
    new_lines = [f"l{i}" for i in range(1, 13)]
    new_lines[4] = "L5"
    new_lines[9] = "L10"
    patch = "@@ -5,1 +5,1 @@\n-l5\n+L5\n@@ -10,1 +10,1 @@\n-l10\n+L10"
    out = process_patch_lines(patch, orig, 2, 1, "\n".join(new_lines))
    assert out == (
        "\n@@ -3,4 +3,4 @@ \n"
        " l3\n l4\n"
        "-l5\n+L5\n"
        " l6\n"
        "\n@@ -8,4 +8,4 @@ \n"
        " l8\n l9\n"
        "-l10\n+L10\n"
        " l11"
    )


def test_multiple_hunks_second_hunk_context_diverges():
    """Same two-hunk shape, but the second hunk's before-context differs
    between original and new file with a common suffix -> trimmed."""
    orig = "\n".join(f"l{i}" for i in range(1, 13))
    new_lines = [f"l{i}" for i in range(1, 13)]
    new_lines[4] = "L5"
    new_lines[7] = "L8"   # diverges inside hunk2's before-context
    new_lines[9] = "L10"
    patch = "@@ -5,1 +5,1 @@\n-l5\n+L5\n@@ -10,1 +10,1 @@\n-l10\n+L10"
    out = process_patch_lines(patch, orig, 2, 1, "\n".join(new_lines))
    # hunk2 context orig = [l8, l9], new = [L8, l9] -> differ only at index 0,
    # suffix [l9] matches -> keep one context line, header -9,3 +9,3.
    assert "@@ -9,3 +9,3 @@" in out
    assert " l9\n-l10\n+L10\n l11" in out
    assert " l8" not in out.split("@@ -9,3 +9,3 @@")[1]
