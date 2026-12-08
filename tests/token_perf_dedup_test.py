"""Tests for the perf work in token counting, skills context, and finding dedup."""
import random

import pytest

from pr_agent.algo import rust_accel, skills_loader, token_handler


def _finding(idx, file="a.py", start=1, end=10, severity="P2", header="h", content="c"):
    return {"idx": idx, "file": file, "start": start, "end": end,
            "severity": severity, "header": header, "content": content}


def _random_findings(rng, n):
    files = ["a.py", "b.py", "c.py"]
    headers = ["h1", "h2", "h3"] + ["distinct-%d" % i for i in range(4)]
    sevs = ["P0", "P1", "P2", "P3"]
    out = []
    for i in range(n):
        start = rng.randint(1, 200)
        end = start + rng.randint(0, 30)
        out.append(_finding(
            idx=i + 1,
            file=rng.choice(files),
            start=start,
            end=end,
            severity=rng.choice(sevs),
            header=rng.choice(headers),
        ))
    return out


def test_dedup_overlap_matches_naive_on_random_inputs():
    rng = random.Random(1234)
    for trial in range(300):
        findings = _random_findings(rng, rng.randint(0, 30))
        keep_a = set(range(1, len(findings) + 1))
        kept_findings = [f for f in findings if f["idx"] in keep_a]

        keep_opt = set(keep_a)
        rust_accel._dedup_overlap(list(kept_findings), keep_opt)

        keep_naive = set(keep_a)
        rust_accel._dedup_overlap_naive(list(kept_findings), keep_naive)

        assert keep_opt == keep_naive, f"trial {trial} diverged"


def test_dedup_overlap_same_header_across_distant_lines():
    findings = [
        _finding(1, start=1, end=5, header="same", severity="P1"),
        _finding(2, start=500, end=510, header="same", severity="P3"),
        _finding(3, start=600, end=610, header="other", severity="P2"),
    ]
    keep = {1, 2, 3}
    rust_accel._dedup_overlap(findings, keep)
    # same header -> overlap dedup regardless of lines; P3 loses to P1
    assert keep == {1, 3}


def test_dedup_overlap_severity_wins_and_tie_keeps_earlier():
    findings = [
        _finding(1, start=1, end=10, severity="P2", header="x"),
        _finding(2, start=5, end=15, severity="P0", header="y"),
        _finding(3, start=8, end=20, severity="P2", header="z"),
    ]
    keep = {1, 2, 3}
    rust_accel._dedup_overlap(findings, keep)
    # 1 vs 2 overlap: P0 wins -> 1 dropped. 2 vs 3 overlap: P0 wins -> 3 dropped.
    # 1 was dropped before its row? 1 is row 0; it discards itself vs 2 then
    # still compares vs 3 (same semantics as naive): P2 vs P2 tie -> drops 3.
    assert keep == {2}


def test_py_filter_findings_end_to_end():
    findings = [
        _finding(1, file="a.py", start=10, end=20, severity="P1", header="real issue"),
        _finding(2, file="a.py", start=12, end=18, severity="P3", header="real issue"),
        _finding(3, file="a.py", start=500, end=510, severity="P2", header="off diff"),
    ]
    diff_files = [("a.py", 1, 100)]
    kept = rust_accel._py_filter_findings(findings, diff_files, profile="balanced")
    # 3 is outside hunks -> dropped; 2 duplicates 1's header+overlap, lower sev -> dropped
    assert kept == [1]


def test_fast_token_estimate_flag_off_by_default(monkeypatch):
    monkeypatch.delenv("SHINO_FAST_TOKEN_ESTIMATE", raising=False)
    handler = token_handler.TokenHandler(model="gpt-4o")
    text = "word " * 500  # > 1000 chars
    assert token_handler._fast_token_estimate(text) is None
    assert handler.count_tokens(text) == len(handler.encoder.encode(text, disallowed_special=()))


def test_fast_token_estimate_requires_native(monkeypatch):
    monkeypatch.setenv("SHINO_FAST_TOKEN_ESTIMATE", "1")
    monkeypatch.setattr(rust_accel, "is_native_loaded", lambda: False)
    text = "word " * 500
    assert token_handler._fast_token_estimate(text) is None


def test_fast_token_estimate_small_text_stays_exact(monkeypatch):
    monkeypatch.setenv("SHINO_FAST_TOKEN_ESTIMATE", "1")
    monkeypatch.setattr(rust_accel, "is_native_loaded", lambda: True)
    monkeypatch.setattr(rust_accel, "estimate_tokens_fast", lambda t: 42)
    assert token_handler._fast_token_estimate("short") is None


def test_fast_token_estimate_large_text_uses_native(monkeypatch):
    monkeypatch.setenv("SHINO_FAST_TOKEN_ESTIMATE", "1")
    monkeypatch.setattr(rust_accel, "is_native_loaded", lambda: True)
    monkeypatch.setattr(rust_accel, "estimate_tokens_fast", lambda t: 42)
    handler = token_handler.TokenHandler(model="gpt-4o")
    assert handler.count_tokens("word " * 500) == 42


def test_skills_context_passes_cached_token_count(monkeypatch):
    skill = skills_loader.Skill(
        name="s", description="d", body="body " * 200, resources=())
    calls = []

    real_clip = skills_loader.clip_tokens

    def spy_clip(text, max_tokens, **kwargs):
        calls.append(kwargs)
        return real_clip(text, max_tokens, **kwargs)

    monkeypatch.setattr(skills_loader, "clip_tokens", spy_clip)
    result = skills_loader.format_skills_context([skill], max_tokens=5)
    assert isinstance(result, str)
    assert calls, "expected clip_tokens to engage for an oversized first skill"
    expected = skills_loader._count_tokens(skills_loader._format_skill(skill))
    assert calls[0].get("num_input_tokens") == expected
