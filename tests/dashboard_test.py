"""Smoke tests for the ops dashboard JSON API."""

import json
import time
import tomllib
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pr_agent.servers import dashboard


@pytest.fixture()
def client(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "repo_memory").mkdir(parents=True)
    (repo / "evals" / "history").mkdir(parents=True)
    (repo / "evals" / "specs").mkdir(parents=True)
    monkeypatch.setattr(dashboard, "_REPO_ROOT", repo)
    monkeypatch.setattr(dashboard, "_log_path", lambda: str(tmp_path / "none.log"))
    app = FastAPI()
    app.include_router(dashboard.router)
    return TestClient(app)


def test_overview_shape(client):
    r = client.get("/api/dashboard/overview")
    assert r.status_code == 200
    body = r.json()
    for key in ("uptime_seconds", "pid", "python", "log_path", "time"):
        assert key in body


def test_queue_empty(client):
    r = client.get("/api/dashboard/queue")
    assert r.status_code == 200
    assert r.json()["items"] == []


def test_circuits_missing_file(client):
    r = client.get("/api/dashboard/circuits")
    assert r.status_code == 200
    assert r.json()["models"] == []


def test_circuits_open_and_closed(client, tmp_path, monkeypatch):
    repo = dashboard._REPO_ROOT
    now = time.time()
    (repo / "repo_memory" / ".circuit_state.json").write_text(json.dumps({
        "models": {
            "openai/model-a": {"cooldown": 120, "kind": "server",
                               "opened_at": now - 10},
            "openai/model-b": {"cooldown": 120, "kind": "quota",
                               "opened_at": now - 500},
        }
    }))
    body = client.get("/api/dashboard/circuits").json()["models"]
    by_name = {m["model"]: m for m in body}
    assert by_name["openai/model-a"]["open"] is True
    assert by_name["openai/model-a"]["remaining_seconds"] > 0
    assert by_name["openai/model-b"]["open"] is False


def test_eval_aggregates_runs_and_specs(client):
    repo = dashboard._REPO_ROOT
    (repo / "evals" / "history" / "eval-1.json").write_text(json.dumps({
        "run_at": "2026-01-01T00:00:00", "mode": "real-pipeline",
        "total_cases": 4, "total_duration_seconds": 100.0,
        "recall_rate": 1.0, "caught_p1": 3, "total_p1": 3,
        "false_positives": 0, "average_judge_score": 4.5,
    }))
    (repo / "evals" / "history" / "verifier-x.json").write_text(json.dumps({
        "CASE-1": {"stats": {"total": 2, "kept": 1, "dropped": 1,
                            "confirmed": 1},
                  "verdicts": [{"verdict": "CONFIRMED"}, {"verdict": "REFUTED"}]},
        "meta": "string-value-must-be-skipped",
    }))
    (repo / "evals" / "specs" / "suite-a.json").write_text(json.dumps({"a": 1}))
    body = client.get("/api/dashboard/eval").json()
    assert len(body["runs"]) == 1 and body["runs"][0]["recall_rate"] == 1.0
    assert body["case_files"][0]["stats"]["refuted"] == 1
    assert body["case_files"][0]["stats"]["cases"] == 2
    assert body["specs"][0]["name"] == "suite-a"


def test_activity_missing_log(client):
    r = client.get("/api/dashboard/activity")
    assert r.status_code == 200
    body = r.json()
    assert body["events"] == []
    assert body["error_buckets"] == []


def test_activity_error_buckets(client, monkeypatch, tmp_path):
    log = tmp_path / "pr-agent.log"
    monkeypatch.setattr(dashboard, "_log_path", lambda: str(log))
    now = time.time()

    def rec(ts, level, msg):
        return {"text": "x", "record": {
            "time": {"repr": "", "timestamp": ts},
            "level": {"name": level}, "message": msg,
            "extra": {}, "function": "f"}}

    log.write_text("\n".join(json.dumps(r) for r in [
        rec(now - 30, "ERROR", "e1"),
        rec(now - 30, "ERROR", "e2"),
        rec(now - 90, "CRITICAL", "c1"),
        rec(now - 30, "INFO", "ignored"),
        rec(now - 7200, "ERROR", "outside-window"),
        rec(0, "ERROR", "no-ts"),
    ]) + "\n")
    body = client.get("/api/dashboard/activity").json()
    buckets = body["error_buckets"]
    assert sum(b["count"] for b in buckets) == 3
    assert all(b["ts"] % 60 == 0 for b in buckets)
    assert all(b["ts"] >= now - 3600 for b in buckets)
    # same-minute errors aggregate into one bucket
    by_ts = {b["ts"]: b["count"] for b in buckets}
    m_recent = int((now - 30) // 60) * 60
    assert by_ts.get(m_recent) == 2


# ---------------------------------------------------------------------------
# /api/dashboard/memory — repo learnings + feedback tail
# ---------------------------------------------------------------------------

@pytest.fixture()
def memory_repo(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(repo / "repo_memory"))
    return repo


def test_memory_empty_store(client, memory_repo):
    body = client.get("/api/dashboard/memory").json()
    assert body["repos"] == []
    assert body["feedback_tail"] == []


def test_memory_learnings_whitelisted_and_bounded(client, memory_repo):
    mem = memory_repo / "repo_memory"
    learnings = mem / "learnings"
    learnings.mkdir(parents=True)
    long_text = "x" * 500
    # 31 early fillers + a corrupt line push the interesting records out of
    # iter_jsonl's tail-20 window on the left; 18 late fillers keep the last
    # 20 lines all-dict so the per-repo cap of 20 is actually exercised.
    records = (
        [{"ts": f"2026-02-01T00:{i // 60:02d}:{i % 60:02d}Z",
          "reply_text": f"r{i}"} for i in range(31)]
        + ["garbage line",
           {"ts": "2026-02-02T00:00:00Z", "pr": 1, "path": "a.py",
            "reply_text": "old", "sentiment": "negative", "author": "ann",
            "kind": "false_positive", "secret_field": "dropped"},
           {"ts": "2026-02-03T00:00:00Z", "pr": 2, "path": "b.py",
            "reply_text": long_text, "sentiment": "positive", "author": "bob",
            "summary": "s", "nested": {"x": 1}}]
        + [{"ts": f"2026-02-04T00:{i // 60:02d}:{i % 60:02d}Z",
            "reply_text": f"n{i}"} for i in range(18)])
    (learnings / "acme__widgets.jsonl").write_text(
        "\n".join(json.dumps(r) if isinstance(r, dict) else r
                  for r in records) + "\n")
    # second repo sorts older -> still included
    (learnings / "other__lib.jsonl").write_text(json.dumps(
        {"ts": "2026-01-01T00:00:00Z", "reply_text": "hi"}) + "\n")
    # feedback verdict store under a per-repo dir
    fdir = mem / "acme_widgets"
    fdir.mkdir()
    (fdir / "feedback.jsonl").write_text("\n".join([
        json.dumps({"timestamp": 100.0, "verdict": "FALSE_POSITIVE",
                    "finding": "old finding", "pr_url": "u1",
                    "validation": {"distilled_invariant": "inv1",
                                   "reasoning": "drop me"},
                    "extra": "dropped"}),
        json.dumps({"timestamp": 200.0, "verdict": "VALID",
                    "finding": "newer finding"}),
    ]) + "\n")

    body = client.get("/api/dashboard/memory").json()
    repos = {r["repo"]: r for r in body["repos"]}
    assert set(repos) == {"acme/widgets", "other/lib"}
    w = repos["acme/widgets"]
    assert w["count"] == 20                     # capped at _MEMORY_MAX_LEARNINGS
    assert len(w["learnings"]) == 20
    learn = w["learnings"]
    assert learn[0]["reply_text"] == "n17"      # newest first
    capped = learn[18]                          # the x*500 record, 2nd oldest
    assert capped["reply_text"] == "x" * 300    # text capped at 300
    assert "nested" not in capped
    oldest = learn[-1]                          # oldest kept record
    assert oldest["kind"] == "false_positive"
    assert set(oldest) <= {"ts", "pr", "path", "reply_text", "sentiment",
                           "author", "summary", "kind"}
    assert "secret_field" not in oldest

    fb = body["feedback_tail"]
    assert [f["verdict"] for f in fb] == ["VALID", "FALSE_POSITIVE"]
    assert fb[1]["distilled_invariant"] == "inv1"
    assert "reasoning" not in fb[1] and "extra" not in fb[1]
    assert fb[1]["repo"] == "acme_widgets"      # raw <owner>_<repo> dir name


def test_memory_repos_capped(client, memory_repo, monkeypatch):
    mem = memory_repo / "repo_memory" / "learnings"
    mem.mkdir(parents=True)
    for i in range(dashboard._MEMORY_MAX_REPOS + 3):
        (mem / f"owner{i}__repo{i}.jsonl").write_text(
            json.dumps({"ts": f"2026-02-01T00:00:{i:02d}Z",
                        "reply_text": f"r{i}"}) + "\n")
    body = client.get("/api/dashboard/memory").json()
    assert len(body["repos"]) == dashboard._MEMORY_MAX_REPOS


def test_settings_shape(client):
    r = client.get("/api/dashboard/settings")
    assert r.status_code == 200
    body = r.json()
    assert "groups" in body and body["groups"]
    sections = {g["section"] for g in body["groups"]}
    assert {"model", "github", "openai", "review", "skills"} <= sections
    for g in body["groups"]:
        assert g["fields"]
        for f in g["fields"]:
            assert "key" in f and "value" in f
    keys = {f["key"] for g in body["groups"] for f in g["fields"]}
    assert "model" in keys and "ai_timeout" in keys
    assert "enable_large_pr_chunking" in keys


def test_settings_no_secret_leak(client):
    r = client.get("/api/dashboard/settings")
    assert r.status_code == 200
    blob = json.dumps(r.json())
    for bad in ("private_key", "webhook_secret", "user_token", "PRIVATE KEY",
                "BEGIN RSA", "ghp_", "sk-", "api_key"):
        assert bad not in blob, f"secret marker {bad!r} leaked"


# ---------------------------------------------------------------------------
# /api/dashboard/runs + /api/dashboard/analytics (review_runs.jsonl)
# ---------------------------------------------------------------------------

def _write_runs(repo: Path, lines: list[str]):
    path = repo / "repo_memory" / "review_runs.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path


def _run_line(**kw):
    base = {
        "ts": "2026-02-01T10:00:00+00:00",
        "repo": "acme/widgets",
        "pr": "42",
        "level": "full",
        "trigger": "push",
        "outcome": "success",
        "findings_count": 3,
        "p1_count": 1,
        "p2_count": 1,
        "p3_count": 1,
        "duration_s": 12.5,
        "model": "openai/gpt-x",
        "error": None,
    }
    base.update(kw)
    return json.dumps(base)


def test_runs_missing_file(client):
    r = client.get("/api/dashboard/runs")
    assert r.status_code == 200
    assert r.json() == []


def test_runs_empty_and_malformed(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, ["", "   ", "not json {", "[1,2,3]", '"str"',
                       _run_line(pr="7")])
    body = client.get("/api/dashboard/runs").json()
    assert len(body) == 1
    assert body[0]["pr"] == "7"
    assert body[0]["p1_count"] == 1
    assert body[0]["duration_s"] == 12.5


def test_runs_newest_first_and_bad_numbers(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1", ts="2026-02-01T00:00:00Z"),
        _run_line(pr="2", ts="2026-02-02T00:00:00Z", p1_count="oops",
                  duration_s="NaN-ish", findings_count=None),
        _run_line(pr="3", ts="2026-02-03T00:00:00Z"),
    ])
    body = client.get("/api/dashboard/runs").json()
    assert [r["pr"] for r in body] == ["3", "2", "1"]
    bad = body[1]
    assert bad["p1_count"] is None
    assert bad["duration_s"] is None
    assert bad["findings_count"] is None


def test_runs_filters_and_limit(client):
    repo = dashboard._REPO_ROOT
    lines = [
        _run_line(pr="1", repo="acme/widgets", outcome="success"),
        _run_line(pr="2", repo="acme/widgets", outcome="failure",
                  error="boom"),
        _run_line(pr="3", repo="other/lib", outcome="success"),
        _run_line(pr="4", repo="ACME/WIDGETS", outcome="success"),
    ]
    _write_runs(repo, lines)
    all_runs = client.get("/api/dashboard/runs").json()
    assert len(all_runs) == 4

    by_repo = client.get("/api/dashboard/runs", params={"repo": "acme/widgets"}).json()
    assert {r["pr"] for r in by_repo} == {"1", "2", "4"}

    by_pr = client.get("/api/dashboard/runs", params={"pr": "3"}).json()
    assert len(by_pr) == 1 and by_pr[0]["repo"] == "other/lib"

    by_outcome = client.get("/api/dashboard/runs",
                            params={"outcome": "failure"}).json()
    assert len(by_outcome) == 1 and by_outcome[0]["error"] == "boom"

    limited = client.get("/api/dashboard/runs", params={"limit": 2}).json()
    assert len(limited) == 2
    # limit is clamped, never errors
    clamped = client.get("/api/dashboard/runs", params={"limit": 9999}).json()
    assert len(clamped) == 4


def test_runs_findings_passthrough_and_sanitized(client):
    repo = dashboard._REPO_ROOT
    good = {"severity": "P1", "file": "a/b.py", "line": 12,
            "title": "null deref", "finding_id": "f-1"}
    bad_items = ["junk", {"severity": "P2", "title": "x" * 600,
                          "extra": "dropped", "line": {"bad": "dict"}},
                 {"file": "c.py", "title": "kept"}]
    _write_runs(repo, [
        _run_line(pr="1", findings=[good] + bad_items +
                  [{"title": f"f{i}"} for i in range(25)]),
        _run_line(pr="2", findings="not-a-list"),
        _run_line(pr="3"),
    ])
    body = client.get("/api/dashboard/runs").json()
    by_pr = {r["pr"]: r for r in body}
    f1 = by_pr["1"]["findings"]
    assert f1[0] == {k: str(good[k]) for k in
                     ("severity", "file", "line", "title", "finding_id")}
    assert f1[1]["severity"] == "P2" and len(f1[1]["title"]) == 500
    assert "extra" not in f1[1] and "line" not in f1[1]
    assert f1[2] == {"file": "c.py", "title": "kept"}
    assert len(f1) <= 20  # capped (slice happens before dict filtering)
    assert all(set(f) <= {"severity", "file", "line", "title", "finding_id",
                          "content", "reasoning", "confidence", "end_line",
                          "suggestion"}
               for f in f1)
    assert by_pr["2"]["findings"] == []
    assert by_pr["3"]["findings"] == []
    # analytics ignores the findings array entirely
    an = client.get("/api/dashboard/analytics").json()
    assert an["reviews_total"] == 3


# ---------------------------------------------------------------------------
# Read caches: 5s endpoint TTL + (size, mtime_ns)-gated file parses
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _clear_dash_caches():
    dashboard._TTL_CACHE.clear()
    dashboard._FILE_CACHE.clear()
    yield
    dashboard._TTL_CACHE.clear()
    dashboard._FILE_CACHE.clear()


def test_runs_ttl_cache_separate_params(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [_run_line(pr="1", repo="acme/widgets"),
                       _run_line(pr="2", repo="other/lib")])
    calls = []
    orig = dashboard._read_review_runs

    def spy():
        calls.append(1)
        return orig()

    monkeypatch.setattr(dashboard, "_read_review_runs", spy)
    assert len(client.get("/api/dashboard/runs").json()) == 2
    assert len(client.get("/api/dashboard/runs").json()) == 2
    assert len(calls) == 1  # second call served from TTL cache
    # Different query params are separate cache entries -> handler re-runs
    # (the underlying file parse is still shared via the stat cache).
    assert len(client.get("/api/dashboard/runs",
                          params={"repo": "acme/widgets"}).json()) == 1
    assert len(calls) == 2
    assert len(client.get("/api/dashboard/runs",
                          params={"repo": "acme/widgets"}).json()) == 1
    assert len(calls) == 2  # repeat of the filtered query hits its own entry


def test_runs_file_cache_reparses_on_change(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    path = _write_runs(repo, [_run_line(pr="1")])
    # Disable the endpoint TTL so every request reaches the file cache.
    monkeypatch.setattr(dashboard, "_DASH_TTL", -1.0)
    parses = []
    orig_tail = dashboard._tail_lines

    def spy(p, max_lines):
        parses.append(1)
        return orig_tail(p, max_lines)

    monkeypatch.setattr(dashboard, "_tail_lines", spy)
    assert client.get("/api/dashboard/runs").json()[0]["pr"] == "1"
    assert client.get("/api/dashboard/runs").json()[0]["pr"] == "1"
    assert len(parses) == 1  # unchanged file -> no re-read/re-parse
    # Simulate TTL expiry, then append a run: (size, mtime) change forces
    # a reparse and the new record is visible immediately.
    dashboard._TTL_CACHE.clear()
    with path.open("a") as f:
        f.write(_run_line(pr="2") + "\n")
    body = client.get("/api/dashboard/runs").json()
    assert len(parses) == 2
    assert body[0]["pr"] == "2"  # newest first


def test_activity_file_cache_reparses_on_change(client, monkeypatch, tmp_path):
    log = tmp_path / "pr-agent.log"
    monkeypatch.setattr(dashboard, "_log_path", lambda: str(log))
    monkeypatch.setattr(dashboard, "_DASH_TTL", -1.0)
    parses = []
    orig = dashboard._parse_log_events_tail

    def spy(path, limit):
        parses.append(1)
        return orig(path, limit)

    monkeypatch.setattr(dashboard, "_parse_log_events_tail", spy)
    log.write_text("")
    assert client.get("/api/dashboard/activity").json()["events"] == []
    assert client.get("/api/dashboard/activity").json()["events"] == []
    assert len(parses) == 1
    rec = {"text": "x", "record": {
        "time": {"repr": "2026-02-01 10:00:00", "timestamp": 1.0},
        "level": {"name": "ERROR"}, "message": "boom",
        "extra": {}, "function": "fn"}}
    with log.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    body = client.get("/api/dashboard/activity").json()
    assert len(parses) == 2
    assert body["events"][0]["message"] == "boom"
    assert body["counts"]["ERROR"] == 1


def test_dashboard_errors_not_cached(client, monkeypatch):
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(dashboard, "_read_review_runs", boom)
    app = FastAPI()
    app.include_router(dashboard.router)
    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/api/dashboard/runs").status_code == 500
    assert c.get("/api/dashboard/runs").status_code == 500
    assert len(calls) == 2  # failure is retried, never cached
    # Once the failure clears, the endpoint recovers immediately.
    monkeypatch.setattr(dashboard, "_read_review_runs",
                        lambda: [dashboard._normalize_run(
                            json.loads(_run_line(pr="9")))])
    body = c.get("/api/dashboard/runs").json()
    assert body[0]["pr"] == "9"


def test_analytics_empty_store(client):
    body = client.get("/api/dashboard/analytics").json()
    assert body["reviews_total"] == 0
    assert body["success_rate"] is None
    assert body["findings_by_severity"] == {"p1": 0, "p2": 0, "p3": 0}
    assert body["avg_duration_s"] is None
    assert len(body["reviews_per_day"]) == 14
    assert all(d["count"] == 0 for d in body["reviews_per_day"])
    assert body["top_repos"] == []
    assert body["model_usage"] == {}


def test_analytics_math(client):
    repo = dashboard._REPO_ROOT
    today = time.strftime("%Y-%m-%d", time.gmtime())
    _write_runs(repo, [
        _run_line(repo="acme/a", model="m1", outcome="success",
                  p1_count=1, p2_count=2, p3_count=0, duration_s=10.0,
                  ts=f"{today}T01:00:00Z"),
        _run_line(repo="acme/a", model="m1", outcome="failure",
                  p1_count=0, p2_count=1, p3_count=4, duration_s=30.0,
                  ts=f"{today}T02:00:00Z"),
        _run_line(repo="acme/b", model="m2", outcome="success",
                  findings_count=9, p1_count="bad", duration_s=None,
                  ts="2020-01-01T00:00:00Z"),  # outside 14d window
        "garbage line",
    ])
    body = client.get("/api/dashboard/analytics").json()
    assert body["reviews_total"] == 3
    assert body["successes"] == 2
    assert body["success_rate"] == round(2 / 3, 4)
    assert body["findings_by_severity"] == {"p1": 1, "p2": 4, "p3": 5}
    assert body["findings_total"] == 10
    assert body["avg_duration_s"] == 20.0
    assert body["top_repos"][0] == {"repo": "acme/a", "count": 2}
    assert body["model_usage"] == {"m1": 2, "m2": 1}
    per_day = {d["date"]: d["count"] for d in body["reviews_per_day"]}
    assert per_day[today] == 2
    assert sum(per_day.values()) == 2  # 2020 run outside window


def test_analytics_per_repo_aggregation(client):
    repo = dashboard._REPO_ROOT
    today = time.strftime("%Y-%m-%d", time.gmtime())
    _write_runs(repo, [
        _run_line(repo="acme/a", outcome="success", p0_count=1, p1_count=2,
                  p2_count=0, p3_count=1, duration_s=10.0,
                  ts=f"{today}T01:00:00Z"),
        _run_line(repo="acme/a", outcome="failure", p0_count=0, p1_count=1,
                  p2_count=3, p3_count=0, duration_s=30.0,
                  ts=f"{today}T05:00:00Z"),
        _run_line(repo="acme/b", outcome="success", duration_s=None,
                  p1_count=0, p2_count=0, p3_count=0,
                  ts=f"{today}T03:00:00Z"),
        _run_line(repo="", outcome="success"),  # skipped: empty repo
    ])
    body = client.get("/api/dashboard/analytics").json()
    per_repo = {r["repo"]: r for r in body["per_repo"]}
    assert set(per_repo) == {"acme/a", "acme/b"}
    a = per_repo["acme/a"]
    assert a["reviews"] == 2 and a["successes"] == 1
    assert a["success_rate"] == 0.5
    assert a["avg_duration_s"] == 20.0
    assert a["findings_total"] == 8
    assert (a["p0"], a["p1"], a["p2"], a["p3"]) == (1, 3, 3, 1)
    assert a["last_seen"] == f"{today}T05:00:00Z"
    b = per_repo["acme/b"]
    assert b["reviews"] == 1 and b["success_rate"] == 1.0
    assert b["avg_duration_s"] is None and b["findings_total"] == 0
    # sorted by reviews desc
    assert [r["repo"] for r in body["per_repo"]] == ["acme/a", "acme/b"]


def test_analytics_per_model_failures(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(model="m1", outcome="success"),
        _run_line(model="m1", outcome="failure"),
        _run_line(model="m1", outcome="error"),   # non-success counts as failure
        _run_line(model="m2", outcome="success"),
        _run_line(model="", outcome="success"),   # skipped: empty model
    ])
    body = client.get("/api/dashboard/analytics").json()
    per_model = {m["model"]: m for m in body["per_model"]}
    assert set(per_model) == {"m1", "m2"}
    assert per_model["m1"]["calls"] == 3
    assert per_model["m1"]["failures"] == 2
    assert per_model["m2"]["calls"] == 1
    assert per_model["m2"]["failures"] == 0
    assert [m["model"] for m in body["per_model"]] == ["m1", "m2"]


def test_analytics_top_errors_truncation_and_order(client):
    repo = dashboard._REPO_ROOT
    long_err = "x" * 200
    _write_runs(repo, [
        _run_line(outcome="failure", error="boom"),
        _run_line(outcome="failure", error="boom"),
        _run_line(outcome="failure", error="bang"),
        _run_line(outcome="failure", error=long_err),
        _run_line(outcome="success", error=None),
        _run_line(outcome="success", error="   "),  # blank -> skipped
    ])
    body = client.get("/api/dashboard/analytics").json()
    top = body["top_errors"]
    assert top[0] == {"error": "boom", "count": 2}
    assert top[1]["error"] == "bang" and top[1]["count"] == 1
    truncated = [e for e in top if e["error"].startswith("xxx")]
    assert len(truncated) == 1 and len(truncated[0]["error"]) == 160
    assert all(len(e["error"]) <= 160 for e in top)


def test_analytics_findings_by_file_worst_severity(client):
    repo = dashboard._REPO_ROOT
    findings_run1 = [
        {"severity": "P2", "file": "src/a.py", "line": 1, "title": "t"},
        {"severity": "P0", "file": "src/a.py", "line": 2, "title": "t"},
        {"severity": "P1", "file": "src/b.py", "line": 3, "title": "t"},
        {"severity": "P3", "file": "", "line": 4, "title": "t"},  # -> (unknown)
    ]
    findings_run2 = [
        {"severity": "P1", "file": "src/a.py", "line": 5, "title": "t"},
        {"severity": "bogus", "file": "src/c.py", "line": 6, "title": "t"},
    ]
    _write_runs(repo, [
        _run_line(pr="1", findings=findings_run1),
        _run_line(pr="2", findings=findings_run2),
        _run_line(pr="3", findings="not-a-list"),
    ])
    body = client.get("/api/dashboard/analytics").json()
    by_file = {f["file"]: f for f in body["findings_by_file"]}
    assert by_file["src/a.py"]["count"] == 3
    assert by_file["src/a.py"]["worst_severity"] == "P0"
    assert by_file["src/b.py"]["worst_severity"] == "P1"
    assert by_file["(unknown)"]["count"] == 1
    assert by_file["(unknown)"]["worst_severity"] == "P3"
    assert by_file["src/c.py"]["worst_severity"] is None
    # sorted by count desc
    counts = [f["count"] for f in body["findings_by_file"]]
    assert counts == sorted(counts, reverse=True)


def test_analytics_new_tables_empty_store(client):
    body = client.get("/api/dashboard/analytics").json()
    for key in ("per_repo", "per_author", "per_model", "per_command",
                "per_outcome", "top_errors", "findings_by_file"):
        assert body[key] == [], key
    assert len(body["findings_trend"]) == 14
    assert all(d["count"] == 0 for d in body["findings_trend"])


def test_runs_author_and_score_passthrough(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1", author="octocat", score=4.2),
        _run_line(pr="2", author="  ", score="not-a-float"),
        _run_line(pr="3"),
    ])
    body = client.get("/api/dashboard/runs").json()
    by_pr = {r["pr"]: r for r in body}
    assert by_pr["1"]["author"] == "octocat"
    assert by_pr["1"]["score"] == 4.2
    assert by_pr["2"]["author"] == "  "  # raw passthrough; analytics strips
    assert by_pr["2"]["score"] is None
    assert by_pr["3"]["author"] is None and by_pr["3"]["score"] is None


def test_analytics_per_author_aggregation(client):
    repo = dashboard._REPO_ROOT
    today = time.strftime("%Y-%m-%d", time.gmtime())
    _write_runs(repo, [
        _run_line(pr="1", author="octocat", outcome="success",
                  p0_count=1, p1_count=2, p2_count=0, p3_count=1,
                  ts=f"{today}T01:00:00Z"),
        _run_line(pr="2", author="octocat", outcome="failure",
                  p1_count=1, p2_count=1, p3_count=0,
                  ts=f"{today}T05:00:00Z"),
        _run_line(pr="3", author="hubot", outcome="success",
                  p1_count=0, p2_count=3, p3_count=0,
                  ts=f"{today}T02:00:00Z"),
        _run_line(pr="4", author="", outcome="success"),   # skipped
        _run_line(pr="5", outcome="success"),              # skipped: absent
    ])
    body = client.get("/api/dashboard/analytics").json()
    per_author = {a["author"]: a for a in body["per_author"]}
    assert set(per_author) == {"octocat", "hubot"}
    octo = per_author["octocat"]
    assert octo["reviews"] == 2 and octo["successes"] == 1
    assert octo["findings_total"] == 6
    assert (octo["p0"], octo["p1"], octo["p2"], octo["p3"]) == (1, 3, 1, 1)
    assert octo["last_seen"] == f"{today}T05:00:00Z"
    hubot = per_author["hubot"]
    assert hubot["reviews"] == 1 and hubot["successes"] == 1
    assert hubot["findings_total"] == 3
    # sorted by reviews desc
    assert [a["author"] for a in body["per_author"]] == ["octocat", "hubot"]


def test_analytics_findings_trend_and_outcome_command(client):
    repo = dashboard._REPO_ROOT
    today = time.strftime("%Y-%m-%d", time.gmtime())
    _write_runs(repo, [
        _run_line(outcome="SUCCESS", command="review", p1_count=2,
                  p2_count=1, p3_count=0, ts=f"{today}T01:00:00Z"),
        _run_line(outcome="failure", command="review", p0_count=1,
                  p1_count=0, p2_count=0, p3_count=0,
                  ts=f"{today}T02:00:00Z"),
        _run_line(outcome="", command="", ts="2020-01-01T00:00:00Z"),
    ])
    body = client.get("/api/dashboard/analytics").json()
    trend = {d["date"]: d["count"] for d in body["findings_trend"]}
    assert trend[today] == 4  # 2+1 severity counts + 1 p0
    assert sum(trend.values()) == 4  # 2020 run outside window
    assert body["per_outcome"] == [
        {"outcome": "failure", "count": 1},
        {"outcome": "success", "count": 1},
        {"outcome": "unknown", "count": 1},
    ]
    assert body["per_command"] == [{"command": "review", "count": 2}]


def test_analytics_resolution_section(client):
    repo = dashboard._REPO_ROOT

    def close_line(pr, outcome):
        return _run_line(command="__close__", outcome=outcome, pr=pr,
                         findings_count=0, p0_count=0, p1_count=0,
                         p2_count=0, p3_count=0, duration_s=0.0)

    _write_runs(repo, [
        # pr 1: two successful reviews; newest wins the join (p3_count=4).
        _run_line(pr="1", outcome="success", p0_count=0, p1_count=1,
                  p2_count=0, p3_count=9, score=1.0, author="alice"),
        _run_line(pr="1", outcome="success", p0_count=0, p1_count=0,
                  p2_count=0, p3_count=4, score=4.0, author="alice"),
        # pr 2: one success, merged.
        _run_line(pr="2", outcome="success", p0_count=0, p1_count=0,
                  p2_count=0, p3_count=2, score=2.0, author="bob"),
        # pr 3: reviewed but closed unmerged.
        _run_line(pr="3", outcome="success", p0_count=0, p1_count=0,
                  p2_count=0, p3_count=7, score=3.5, author="carol"),
        # pr 4: merged with NO successful review — counted, not averaged.
        close_line("1", "merged"),
        close_line("1", "merged"),   # duplicate closure deduped
        close_line("2", "merged"),
        close_line("3", "closed"),
        close_line("4", "merged"),
    ])
    body = client.get("/api/dashboard/analytics").json()
    # Closure records are not reviews.
    assert body["reviews_total"] == 4
    assert body["successes"] == 4
    res = body["resolution"]
    assert res["merged_prs"] == 3      # pr 1 (deduped), 2, 4
    assert res["closed_prs"] == 1       # pr 3
    assert res["reviews_on_merged"] == 2  # pr 4 had no successful review
    # avg over pr1 (4 findings / score 4.0) and pr2 (2 / 2.0)
    assert res["avg_findings_on_merged"] == 3.0
    assert res["score_on_merged"] == 3.0
    per_author = {a["author"]: a for a in res["per_author"]}
    assert per_author["alice"]["merged_prs"] == 1
    assert per_author["alice"]["avg_findings"] == 4.0
    assert per_author["alice"]["avg_score"] == 4.0
    assert per_author["bob"]["avg_findings"] == 2.0
    # __close__ never leaks into command/outcome tables
    assert all(c["command"] != "__close__" for c in body["per_command"])
    assert all(o["outcome"] not in ("merged", "closed")
               for o in body["per_outcome"])


def test_analytics_resolution_empty_store(client):
    body = client.get("/api/dashboard/analytics").json()
    res = body["resolution"]
    assert res["merged_prs"] == 0
    assert res["closed_prs"] == 0
    assert res["reviews_on_merged"] == 0
    assert res["avg_findings_on_merged"] is None
    assert res["score_on_merged"] is None
    assert res["per_author"] == []


def test_runs_outdated_passthrough_and_analytics(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1", outdated={"rate": 0.5, "resolved": 2, "total": 4}),
        _run_line(pr="2", outdated={"rate": 1.0, "resolved": 3, "total": 3}),
        _run_line(pr="3"),  # older record without the field
        _run_line(pr="4", outdated={"rate": "bad", "resolved": "x",
                                    "total": None}),
        _run_line(pr="5", outdated="not-a-dict"),
    ])
    body = client.get("/api/dashboard/runs").json()
    by_pr = {r["pr"]: r for r in body}
    assert by_pr["1"]["outdated"] == {"rate": 0.5, "resolved": 2, "total": 4}
    assert by_pr["2"]["outdated"]["rate"] == 1.0
    assert by_pr["3"]["outdated"] is None
    assert by_pr["4"]["outdated"] is None  # unparseable -> dropped
    assert by_pr["5"]["outdated"] is None

    an = client.get("/api/dashboard/analytics").json()
    od = an["outdated"]
    assert od["runs"] == 2
    assert od["resolved"] == 5
    assert od["total"] == 7
    assert od["rate"] == round(5 / 7, 4)


def test_analytics_outdated_empty_store(client):
    body = client.get("/api/dashboard/analytics").json()
    od = body["outdated"]
    assert od["runs"] == 0
    assert od["resolved"] == 0
    assert od["total"] == 0
    assert od["rate"] is None


def test_runs_token_fields_passthrough(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1", prompt_tokens=1000, completion_tokens=200,
                  cache_read_tokens=400, cache_creation_tokens=10,
                  total_tokens=1200, cost_usd=0.05),
        _run_line(pr="2", prompt_tokens="oops", cost_usd="bad"),
        _run_line(pr="3"),
    ])
    body = client.get("/api/dashboard/runs").json()
    by_pr = {r["pr"]: r for r in body}
    assert by_pr["1"]["prompt_tokens"] == 1000
    assert by_pr["1"]["cache_read_tokens"] == 400
    assert by_pr["1"]["total_tokens"] == 1200
    assert by_pr["1"]["cost_usd"] == 0.05
    # Uncoercible values normalize to None like the other numeric fields.
    assert by_pr["2"]["prompt_tokens"] is None
    assert by_pr["2"]["cost_usd"] is None
    # Old records without the fields still work.
    assert by_pr["3"]["prompt_tokens"] is None
    assert by_pr["3"]["cost_usd"] is None


def test_analytics_tokens_section(client):
    repo = dashboard._REPO_ROOT
    today = time.strftime("%Y-%m-%d", time.gmtime())
    _write_runs(repo, [
        _run_line(pr="1", model="m1", ts=f"{today}T01:00:00Z",
                  prompt_tokens=1000, completion_tokens=200,
                  cache_read_tokens=400, cache_creation_tokens=50,
                  total_tokens=1200, cost_usd=0.10),
        _run_line(pr="2", model="m1", ts=f"{today}T02:00:00Z",
                  prompt_tokens=500, completion_tokens=100,
                  cache_read_tokens=100, total_tokens=600,
                  cost_usd=0.05),
        # Outside the 14-day per_day window but still counted in totals.
        _run_line(pr="3", model="m2", ts="2020-01-01T00:00:00Z",
                  prompt_tokens=100, completion_tokens=50,
                  total_tokens=150),
        _run_line(pr="4"),  # no token fields -> not a token run
    ])
    body = client.get("/api/dashboard/analytics").json()
    t = body["tokens"]
    assert t["runs"] == 3
    assert t["totals"] == {
        "prompt_tokens": 1600, "completion_tokens": 350,
        "cache_read_tokens": 500, "cache_creation_tokens": 50,
        "total_tokens": 1950, "cost_usd": 0.15,
    }
    assert t["cache_hit_rate"] == round(500 / 1600, 4)
    assert len(t["per_day"]) == 14
    per_day = {d["date"]: d for d in t["per_day"]}
    assert per_day[today]["prompt_tokens"] == 1500
    assert per_day[today]["completion_tokens"] == 300
    assert per_day[today]["cache_read_tokens"] == 500
    assert per_day[today]["total_tokens"] == 1800
    assert per_day[today]["cost_usd"] == 0.15
    # A day with token runs but no cost data omits the key.
    assert all("cost_usd" not in d
               for d in t["per_day"] if d["date"] != today)
    by_model = {m["model"]: m for m in t["per_model"]}
    assert by_model["m1"]["runs"] == 2
    assert by_model["m1"]["prompt_tokens"] == 1500
    assert by_model["m1"]["cost_usd"] == 0.15
    assert by_model["m2"]["runs"] == 1
    assert by_model["m2"]["total_tokens"] == 150
    assert "cost_usd" not in by_model["m2"]


def test_analytics_tokens_empty_and_no_cost(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1"),
        _run_line(pr="2", prompt_tokens=100, completion_tokens=20,
                  total_tokens=120),  # tokens but no cost anywhere
    ])
    body = client.get("/api/dashboard/analytics").json()
    t = body["tokens"]
    assert t["runs"] == 1
    assert t["totals"]["prompt_tokens"] == 100
    assert "cost_usd" not in t["totals"]
    assert all("cost_usd" not in d for d in t["per_day"])
    # prompt_tokens > 0 but cache_read is 0 -> rate is 0.0, still computable.
    assert t["cache_hit_rate"] == 0.0


def test_analytics_tokens_empty_store(client):
    body = client.get("/api/dashboard/analytics").json()
    assert body["tokens"] == {}


# ---------------------------------------------------------------------------
# /api/dashboard/eval/run + /api/dashboard/eval/jobs
# ---------------------------------------------------------------------------

class _FakeProc:
    def __init__(self, pid=12345, rc=None):
        self.pid = pid
        self._rc = rc

    def poll(self):
        return self._rc


@pytest.fixture()
def eval_jobs(monkeypatch):
    dashboard._EVAL_JOBS.clear()
    yield dashboard._EVAL_JOBS
    dashboard._EVAL_JOBS.clear()


def test_eval_run_spawns_detached(client, eval_jobs, monkeypatch, tmp_path):
    spawned = {}

    def fake_popen(argv, **kwargs):
        spawned["argv"] = argv
        spawned["kwargs"] = kwargs
        return _FakeProc(pid=4321)

    monkeypatch.setattr(dashboard.subprocess, "Popen", fake_popen)
    r = client.post("/api/dashboard/eval/run")
    assert r.status_code == 202
    body = r.json()
    assert body["pid"] == 4321 and body["job_id"].startswith("eval-")
    argv = spawned["argv"]
    assert argv[1].replace("\\", "/").endswith("evals/runner.py")
    assert "--no-llm" in argv
    assert spawned["kwargs"].get("shell") in (None, False)  # never shell=True
    assert spawned["kwargs"].get("start_new_session") is True
    assert spawned["kwargs"].get("stdin") == dashboard.subprocess.DEVNULL
    job = eval_jobs[body["job_id"]]
    assert job["pid"] == 4321


def test_eval_run_concurrency_limit(client, eval_jobs, monkeypatch):
    monkeypatch.setattr(dashboard.subprocess, "Popen",
                        lambda *a, **k: _FakeProc(pid=1))
    for _ in range(dashboard._EVAL_MAX_CONCURRENT):
        assert client.post("/api/dashboard/eval/run").status_code == 202
    r = client.post("/api/dashboard/eval/run")
    assert r.status_code == 429
    assert "error" in r.json()


def test_eval_run_recovers_after_exit(client, eval_jobs, monkeypatch):
    procs = iter([_FakeProc(pid=1, rc=None), _FakeProc(pid=2, rc=None),
                  _FakeProc(pid=3, rc=None), _FakeProc(pid=4, rc=0)])
    monkeypatch.setattr(dashboard.subprocess, "Popen",
                        lambda *a, **k: next(procs))
    for _ in range(dashboard._EVAL_MAX_CONCURRENT):
        client.post("/api/dashboard/eval/run")
    # Simulate first job finishing.
    first = next(iter(eval_jobs.values()))
    first["proc"]._rc = 0
    r = client.post("/api/dashboard/eval/run")
    assert r.status_code == 202


def test_eval_jobs_endpoint(client, eval_jobs, monkeypatch):
    monkeypatch.setattr(dashboard.subprocess, "Popen",
                        lambda *a, **k: _FakeProc(pid=777, rc=0))
    client.post("/api/dashboard/eval/run")
    body = client.get("/api/dashboard/eval/jobs").json()
    assert len(body["jobs"]) == 1
    job = body["jobs"][0]
    assert job["pid"] == 777
    assert job["status"] == "exited"
    assert job["returncode"] == 0
    assert "proc" not in job  # internal handle never serialized


def test_eval_jobs_empty(client, eval_jobs):
    body = client.get("/api/dashboard/eval/jobs").json()
    assert body["jobs"] == []


# ---------------------------------------------------------------------------
# /api/dashboard/settings/schema + POST /api/dashboard/settings (P0-10)
# ---------------------------------------------------------------------------

def test_settings_schema_shape(client):
    r = client.get("/api/dashboard/settings/schema")
    assert r.status_code == 200
    body = r.json()
    assert body["writable"] is True
    assert "write_deferred_reason" not in body
    sections = {g["section"] for g in body["groups"]}
    assert {"model", "github", "openai", "review", "skills"} <= sections
    for g in body["groups"]:
        for f in g["fields"]:
            assert set(f) >= {"key", "type", "hint", "writable"}
            assert f["writable"] is True
            assert f["type"] in ("boolean", "number", "string", "list",
                                 "object", "unknown")
    keys = {f["key"] for g in body["groups"] for f in g["fields"]}
    assert "model" in keys and "num_max_findings" in keys
    # Every whitelisted field carries a human-readable label distinct from
    # its raw config key.
    for g in body["groups"]:
        for f in g["fields"]:
            assert isinstance(f.get("label"), str) and f["label"].strip()
            assert f["label"] != f["key"]
    # Schema must never expose secret-shaped keys.
    blob = json.dumps(body)
    for bad in ("private_key", "webhook_secret", "user_token", "api_key"):
        assert bad not in blob


@pytest.fixture()
def settings_repo(client, tmp_path, monkeypatch):
    """Point the override file at the fixture's temp repo_memory."""
    repo = dashboard._REPO_ROOT
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(repo / "repo_memory"))
    return repo


def test_settings_post_persists_and_applies(client, settings_repo):
    from pr_agent.config_loader import get_settings
    s = get_settings(use_context=False)
    before_config = dict(s.get("config") or {})
    before_review = dict(s.get("pr_reviewer") or {})
    try:
        r = client.post("/api/dashboard/settings", json={
            "settings": {"ai_timeout": "45", "num_max_findings": 9}})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["applied"]["ai_timeout"] == 45  # coerced str -> int
        assert body["applied"]["num_max_findings"] == 9
        path = settings_repo / "repo_memory" / "dashboard_overrides.toml"
        assert path.is_file()
        data = tomllib.loads(path.read_text())
        assert data["config"]["ai_timeout"] == 45
        assert data["pr_reviewer"]["num_max_findings"] == 9
        # Live-applied to the running (global) settings.
        assert s.get("config.ai_timeout") == 45
        assert s.get("pr_reviewer.num_max_findings") == 9
        # GET reflects the effective value + overridden marker.
        view = client.get("/api/dashboard/settings").json()
        fields = {f["key"]: f for g in view["groups"] for f in g["fields"]}
        assert fields["ai_timeout"]["value"] == 45
        assert fields["ai_timeout"]["overridden"] is True
        assert fields["model"]["overridden"] is False
    finally:
        s.set("config", before_config)
        s.set("pr_reviewer", before_review)


def test_settings_post_flat_body(client, settings_repo):
    from pr_agent.config_loader import get_settings
    s = get_settings(use_context=False)
    before = dict(s.get("config") or {})
    try:
        r = client.post("/api/dashboard/settings",
                        json={"log_level": "WARNING"})
        assert r.status_code == 200, r.text
        assert r.json()["applied"] == {"log_level": "WARNING"}
    finally:
        s.set("config", before)


def test_settings_post_rejects_unknown_and_secret(client, settings_repo):
    r = client.post("/api/dashboard/settings",
                    json={"settings": {"not_a_key": 1}})
    assert r.status_code == 400
    assert "not_a_key" in r.json()["unknown_keys"]

    for bad in ("openai.key", "api_key", "user_token", "private_key"):
        r = client.post("/api/dashboard/settings", json={bad: "x"})
        assert r.status_code == 400, bad
    # Nothing was persisted for rejected writes.
    path = settings_repo / "repo_memory" / "dashboard_overrides.toml"
    assert not path.exists()


def test_settings_post_rejects_bad_type(client, settings_repo):
    r = client.post("/api/dashboard/settings",
                    json={"settings": {"ai_timeout": "not-a-number"}})
    assert r.status_code == 400
    assert "ai_timeout" in r.json()["error"]


def test_settings_post_bad_envelope(client, settings_repo):
    assert client.post("/api/dashboard/settings",
                       json={"settings": "nope"}).status_code == 400
    assert client.post("/api/dashboard/settings", json={}).status_code == 400
    assert client.post("/api/dashboard/settings",
                       content="not json").status_code == 400


# ---------------------------------------------------------------------------
# Settings grouping + runs-file tail edge cases (review fixes)
# ---------------------------------------------------------------------------

def test_settings_max_skills_tokens_only_in_skills_group(client):
    """max_skills_tokens is owned by [skills]; it must not also render under
    the CONFIG group where it would display/write the wrong section."""
    body = client.get("/api/dashboard/settings").json()
    hits = [(g["section"], f["key"]) for g in body["groups"]
            for f in g["fields"] if f["key"] == "max_skills_tokens"]
    assert hits == [("skills", "max_skills_tokens")]


def _fixed_width_runs(path: Path, n: int = 10):
    path.write_bytes(b"".join(f"line{i:05d}\n".encode() for i in range(n)))


def test_tail_lines_boundary_seek_keeps_first_line(tmp_path, monkeypatch):
    # 10 lines x 10 bytes = 100 bytes; tail 50 -> offset 50 lands exactly on
    # a line boundary, so the first returned line is complete and must stay.
    monkeypatch.setattr(dashboard, "_RUNS_TAIL_BYTES", 50)
    path = tmp_path / "runs.jsonl"
    _fixed_width_runs(path)
    assert dashboard._tail_lines(path, 100) == [
        f"line{i:05d}" for i in range(5, 10)]


def test_tail_lines_midline_seek_drops_partial(tmp_path, monkeypatch):
    # tail 49 -> offset 51 lands inside "line00005"; the partial first line
    # is dropped and the tail starts at line00006.
    monkeypatch.setattr(dashboard, "_RUNS_TAIL_BYTES", 49)
    path = tmp_path / "runs.jsonl"
    _fixed_width_runs(path)
    assert dashboard._tail_lines(path, 100) == [
        f"line{i:05d}" for i in range(6, 10)]


def test_tail_lines_small_file_returns_everything(tmp_path):
    path = tmp_path / "runs.jsonl"
    _fixed_width_runs(path, n=3)
    assert dashboard._tail_lines(path, 100) == [
        f"line{i:05d}" for i in range(3)]


# ---------------------------------------------------------------------------
# /api/dashboard/pr — PR detail (metadata + patches + latest findings)
# ---------------------------------------------------------------------------

class _FakeRef:
    def __init__(self, ref):
        self.ref = ref


class _FakeUser:
    login = "octocat"


class _FakeFile:
    def __init__(self, filename, patch, status="modified",
                 additions=1, deletions=0):
        self.filename = filename
        self.patch = patch
        self.status = status
        self.additions = additions
        self.deletions = deletions


class _FakePull:
    title = "Fix the thing"
    state = "open"
    user = _FakeUser()
    additions = 10
    deletions = 4
    changed_files = 2
    html_url = "https://github.com/acme/widgets/pull/42"
    base = _FakeRef("main")
    head = _FakeRef("fix-branch")

    def __init__(self, files):
        self._files = files

    def get_files(self):
        return self._files


def _stub_github(monkeypatch, pull=None, exc=None):
    calls = []

    def fake_fetch(repo, pr_number):
        calls.append((repo, pr_number))
        if exc is not None:
            raise exc
        return ({
            "title": pull.title, "state": pull.state,
            "user": pull.user.login, "additions": pull.additions,
            "deletions": pull.deletions, "changed_files": pull.changed_files,
            "html_url": pull.html_url, "base_ref": pull.base.ref,
            "head_ref": pull.head.ref,
        }, dashboard._cap_file_patches(pull.get_files()))

    monkeypatch.setattr(dashboard, "_fetch_pr_detail", fake_fetch)
    return calls


def test_pr_detail_validation(client):
    for params in ({}, {"repo": "acme/widgets"}, {"pr": "1"},
                   {"repo": "bad repo/x", "pr": "1"},
                   {"repo": "acme/widgets", "pr": "abc"},
                   {"repo": "acme/widgets/extra", "pr": "1"},
                   {"repo": "", "pr": ""}):
        r = client.get("/api/dashboard/pr", params=params)
        assert r.status_code == 400, params


def test_pr_detail_shape_and_findings(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="42", repo="acme/widgets", outcome="failure",
                  findings=[{"title": "old-failure"}]),
        _run_line(pr="42", repo="acme/widgets", outcome="success",
                  findings=[{"severity": "P1", "file": "a.py", "line": "3",
                             "title": "null deref", "content": "body text",
                             "reasoning": "why", "confidence": "0.9",
                             "end_line": "9"}]),
        _run_line(pr="43", repo="acme/widgets", outcome="success",
                  findings=[{"title": "other-pr"}]),
    ])
    pull = _FakePull([_FakeFile("a.py", "@@ -1 +1 @@\n-x\n+y")])
    calls = _stub_github(monkeypatch, pull=pull)
    body = client.get("/api/dashboard/pr",
                      params={"repo": "ACME/Widgets", "pr": "42"}).json()
    assert calls == [("ACME/Widgets", 42)]
    assert body["error"] is None
    assert body["meta"]["title"] == "Fix the thing"
    assert body["meta"]["user"] == "octocat"
    assert body["meta"]["base_ref"] == "main"
    assert body["meta"]["head_ref"] == "fix-branch"
    assert body["files"] == [{
        "filename": "a.py", "status": "modified", "additions": 1,
        "deletions": 0, "patch": "@@ -1 +1 @@\n-x\n+y",
        "patch_truncated": False,
    }]
    findings = body["findings"]
    assert len(findings) == 1 and findings[0]["title"] == "null deref"
    assert findings[0]["content"] == "body text"
    assert findings[0]["confidence"] == "0.9"


def test_pr_detail_newest_success_with_findings_wins(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        # newest first after reversal: success w/o findings, then success w/
        _run_line(pr="7", repo="acme/widgets", outcome="success",
                  findings=[]),
        _run_line(pr="7", repo="acme/widgets", outcome="success",
                  findings=[{"title": "with-findings"}]),
        _run_line(pr="7", repo="acme/widgets", outcome="failure",
                  findings=[{"title": "failure-run"}]),
    ])
    _stub_github(monkeypatch, pull=_FakePull([]))
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "7"}).json()
    assert [f["title"] for f in body["findings"]] == ["with-findings"]


def test_pr_detail_score_from_latest_success(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="11", repo="acme/widgets", outcome="failure",
                  score=1.0),
        _run_line(pr="11", repo="acme/widgets", outcome="success",
                  score=2.2, findings=[{"title": "older"}]),
        # newest success: empty findings, higher score
        _run_line(pr="11", repo="acme/widgets", outcome="success",
                  score=4.4, findings=[]),
    ])
    _stub_github(monkeypatch, pull=_FakePull([]))
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "11"}).json()
    # score comes from the NEWEST success run regardless of findings.
    assert body["score"] == 4.4
    # findings still prefer the newest success that actually has findings.
    assert [f["title"] for f in body["findings"]] == ["older"]


def test_pr_detail_score_none_without_success(client, monkeypatch):
    _write_runs(dashboard._REPO_ROOT, [
        _run_line(pr="12", repo="acme/widgets", outcome="failure",
                  score=1.5),
    ])
    _stub_github(monkeypatch, pull=_FakePull([]))
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "12"}).json()
    assert body["score"] is None


def test_pr_detail_fail_soft_on_github_error(client, monkeypatch):
    _write_runs(dashboard._REPO_ROOT, [
        _run_line(pr="9", repo="acme/widgets", outcome="success",
                  findings=[{"title": "kept"}]),
    ])
    _stub_github(monkeypatch, exc=RuntimeError("api down"))
    r = client.get("/api/dashboard/pr",
                   params={"repo": "acme/widgets", "pr": "9"})
    assert r.status_code == 200
    body = r.json()
    assert body["meta"] is None and body["files"] == []
    assert "api down" in body["error"]
    assert [f["title"] for f in body["findings"]] == ["kept"]


def test_pr_detail_cache(client, monkeypatch):
    calls = _stub_github(monkeypatch, pull=_FakePull([]))
    params = {"repo": "acme/widgets", "pr": "5"}
    assert client.get("/api/dashboard/pr", params=params).status_code == 200
    assert client.get("/api/dashboard/pr", params=params).status_code == 200
    assert len(calls) == 1  # second hit served from the 60s TTL cache


class _FakeCompare:
    def __init__(self, files):
        self.files = files


class _FakeCompareFile:
    def __init__(self, filename, previous_filename=None):
        self.filename = filename
        self.previous_filename = previous_filename


class _FakeCompareRepo:
    def __init__(self, files):
        self._files = files

    def compare(self, base, head):
        return _FakeCompare(self._files)


def _stub_pr_head_sha(monkeypatch, head_sha):
    def fake_fetch(repo, pr_number):
        return ({
            "title": "t", "state": "open", "user": "u", "additions": 1,
            "deletions": 0, "changed_files": 1, "html_url": "u",
            "base_ref": "main", "head_ref": "b", "head_sha": head_sha,
        }, [])
    monkeypatch.setattr(dashboard, "_fetch_pr_detail", fake_fetch)


def _stub_compare(monkeypatch, files):
    class _GH:
        def get_repo(self, repo):
            return _FakeCompareRepo(files)
    monkeypatch.setattr(dashboard, "_github_client", _GH)


def _stale_pr_setup(monkeypatch, pr, touched):
    _write_runs(dashboard._REPO_ROOT, [
        _run_line(pr=pr, repo="acme/widgets", outcome="success",
                  head_sha="runsha0001",
                  findings=[{"file": "src/a.py", "title": "f"}]),
    ])
    _stub_pr_head_sha(monkeypatch, "headsha999")
    _stub_compare(monkeypatch, touched)


def test_pr_detail_stale_scope_findings(client, monkeypatch):
    _stale_pr_setup(monkeypatch, "21", [
        _FakeCompareFile("src/a.py"), _FakeCompareFile("src/b.py")])
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "21"}).json()
    assert body["stale"]["scope"] == "findings"
    assert body["stale"]["overlap"] == ["src/a.py"]
    assert body["stale"]["touched"] == 2


def test_pr_detail_stale_scope_none(client, monkeypatch):
    _stale_pr_setup(monkeypatch, "22", [
        _FakeCompareFile("src/b.py"), _FakeCompareFile("docs/c.md")])
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "22"}).json()
    assert body["stale"]["scope"] == "none"
    assert body["stale"]["overlap"] == []


def test_pr_detail_stale_scope_unknown_on_error(client, monkeypatch):
    _write_runs(dashboard._REPO_ROOT, [
        _run_line(pr="23", repo="acme/widgets", outcome="success",
                  head_sha="runsha0001",
                  findings=[{"file": "src/a.py", "title": "f"}]),
    ])
    _stub_pr_head_sha(monkeypatch, "headsha999")

    def _raise():
        raise RuntimeError("api down")
    monkeypatch.setattr(dashboard, "_github_client", _raise)
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "23"}).json()
    assert body["stale"]["scope"] == "unknown"


def test_pr_detail_stale_none_when_sha_matches(client, monkeypatch):
    _write_runs(dashboard._REPO_ROOT, [
        _run_line(pr="24", repo="acme/widgets", outcome="success",
                  head_sha="same-sha",
                  findings=[{"file": "src/a.py", "title": "f"}]),
    ])
    _stub_pr_head_sha(monkeypatch, "same-sha")
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "24"}).json()
    assert body["stale"] is None


def test_cap_file_patches_budget(monkeypatch):
    monkeypatch.setattr(dashboard, "_PR_DETAIL_PATCH_BUDGET", 100)
    files = [
        _FakeFile("a.py", "x" * 60),
        _FakeFile("b.py", "y" * 40),   # 60+40 <= 100 -> kept
        _FakeFile("c.py", "z" * 10),   # would exceed -> truncated
        _FakeFile("d.py", None),       # no patch -> stays empty, not truncated
        _FakeFile("e.py", "w" * 5),    # after exhaustion -> truncated
    ]
    out = dashboard._cap_file_patches(files)
    assert out[0]["patch"] == "x" * 60 and out[0]["patch_truncated"] is False
    assert out[1]["patch"] == "y" * 40 and out[1]["patch_truncated"] is False
    assert out[2]["patch"] == "" and out[2]["patch_truncated"] is True
    assert out[3]["patch"] == "" and out[3]["patch_truncated"] is False
    assert out[4]["patch"] == "" and out[4]["patch_truncated"] is True
    # stats always present
    assert all(set(f) == {"filename", "status", "additions", "deletions",
                          "patch", "patch_truncated"} for f in out)


def test_codebase_scan_shape(client, tmp_path, monkeypatch):
    src = tmp_path / "repo" / "pkg"
    src.mkdir(parents=True)
    (src / "app.py").write_text(
        "import pickle\n"
        "def f(x):\n"
        "    return eval(x)\n"
        "def g():\n"
        "    db.execute(f\"SELECT * FROM t WHERE id={1}\")\n"
        "# TODO: fix\n", encoding="utf-8")
    monkeypatch.setattr(dashboard, "_SCAN_CACHE",
                        {"ts": 0.0, "payload": None})
    r = client.get("/api/dashboard/scan")
    assert r.status_code == 200
    body = r.json()
    assert body["files_scanned"] >= 1
    assert body["findings_total"] >= 3
    rules = {f["rule"] for f in body["findings"]}
    assert {"eval-call", "sql-string-interp", "todo-fixme"} <= rules
    sev = {f["rule"]: f["severity"] for f in body["findings"]}
    assert sev["eval-call"] == "high"
    # second call served from cache
    r2 = client.get("/api/dashboard/scan")
    assert r2.json()["generated_at"] == body["generated_at"]


def test_wiki_repo_list(client):
    r = client.get("/api/dashboard/wiki")
    assert r.status_code == 200
    body = r.json()
    assert "repos" in body
    assert body["repos"][0]["local"] is True


def test_wiki_local_payload(client, tmp_path, monkeypatch):
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path / "mem"))
    r = client.get("/api/dashboard/wiki?repo=local")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["generated"] is False
    assert "file_count" in body["stats"]


def test_wiki_remote_requires_gitnexus(client):
    r = client.get("/api/dashboard/wiki?repo=owner/repo")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False
    assert body["reason"] == "gitnexus_required"


def test_wiki_parse_markdown():
    md = ("# My Repo\nintro paragraph that is definitely long enough to keep.\n\n"
          "## Architecture\nSome **bold** text and `code`.\n\n"
          "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
          "## Security\n- item one\n- item two\n")
    pages = dashboard._parse_wiki_markdown(md, "repo")
    assert [p["title"] for p in pages] == ["Overview", "Architecture", "Security"]
    assert "bold" in pages[1]["content"]
    assert pages[2]["content"].count("- item") == 2


def test_wiki_generate_persists(client, tmp_path, monkeypatch):
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path / "mem"))

    async def _no_llm(ctx, repo_name):
        return []

    monkeypatch.setattr(dashboard, "_wiki_llm_pages", _no_llm)
    r = client.post("/api/dashboard/wiki/generate", json={"repo": "local"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["generated"] is True
    assert body["pages"] and body["generator"] == "structural"
    # Saved doc is served on subsequent reads.
    r2 = client.get("/api/dashboard/wiki?repo=local")
    assert r2.json()["generated"] is True
    assert r2.json()["updated_at"] == body["updated_at"]
    # Repo list reflects the saved wiki.
    repos = client.get("/api/dashboard/wiki").json()["repos"]
    assert repos[0]["has_wiki"] is True
    assert repos[0]["wiki_pages"] == len(body["pages"])
    r3 = client.post("/api/dashboard/wiki/generate", json={"repo": "owner/x"})
    assert r3.json()["ok"] is False
    assert r3.json()["error"] == "gitnexus_required"


# ---------------------------------------------------------------------------
# Payload trims: ?findings=summary, ?compact=true, ?patches=summary,
# stat-keyed analytics cache
# ---------------------------------------------------------------------------

def test_runs_findings_summary_mode(client):
    repo = dashboard._REPO_ROOT
    f1 = {"severity": "P1", "file": "a.py", "line": 1, "title": "t",
          "category": "bug"}
    f2 = {"severity": "P2", "file": "b.py", "line": 2, "title": "u",
          "category": "style"}
    _write_runs(repo, [
        _run_line(pr="1", findings=[f1, f2], findings_count=7),
        _run_line(pr="2"),
    ])
    body = client.get("/api/dashboard/runs",
                      params={"findings": "summary"}).json()
    by_pr = {r["pr"]: r for r in body}
    s = by_pr["1"]
    assert s["findings"] == []
    assert s["findings_summary"]["total"] == 7  # findings_count wins
    assert s["findings_summary"]["by_severity"] == {"P1": 1, "P2": 1}
    assert s["findings_summary"]["by_category"] == {"bug": 1, "style": 1}
    assert by_pr["2"]["findings"] == []
    assert by_pr["2"]["findings_summary"] is None
    # default mode is unchanged — full finding objects still returned
    full = {r["pr"]: r for r in client.get("/api/dashboard/runs").json()}
    assert full["1"]["findings"][0]["title"] == "t"
    assert "findings_summary" not in full["1"]


def test_analytics_compact_omits_detail_tables(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [_run_line(pr="1", author="alice")])
    detail_keys = ("per_repo", "per_author", "per_model", "findings_by_file")
    full = client.get("/api/dashboard/analytics").json()
    for k in detail_keys:
        assert k in full
    compact = client.get("/api/dashboard/analytics",
                         params={"compact": "true"}).json()
    for k in detail_keys:
        assert k not in compact
    # KPIs + trends are identical between modes
    for k in ("reviews_total", "success_rate", "findings_by_severity",
              "findings_total", "avg_duration_s", "latency",
              "reviews_per_day", "findings_trend", "top_repos",
              "model_usage", "per_command", "per_outcome", "top_errors",
              "resolution", "tokens", "outdated", "acceptance_trend",
              "findings_by_category", "reactions"):
        assert compact[k] == full[k], k


def test_analytics_cache_keyed_on_file_stat(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    path = _write_runs(repo, [_run_line(pr="1")])
    calls = []
    orig = dashboard._read_review_runs

    def spy():
        calls.append(1)
        return orig()

    monkeypatch.setattr(dashboard, "_read_review_runs", spy)
    assert client.get("/api/dashboard/analytics").json()["reviews_total"] == 1
    assert client.get("/api/dashboard/analytics").json()["reviews_total"] == 1
    assert len(calls) == 1  # unchanged file -> cached payload past poll timing
    # Appending inside the TTL window changes (size, mtime_ns) -> new key.
    with path.open("a") as f:
        f.write(_run_line(pr="2") + "\n")
    assert client.get("/api/dashboard/analytics").json()["reviews_total"] == 2
    assert len(calls) == 2
    # compact is a separate cache entry
    assert client.get("/api/dashboard/analytics",
                      params={"compact": "true"}).json()["reviews_total"] == 2
    assert len(calls) == 3


def test_pr_detail_patches_summary(client, monkeypatch):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="42", repo="acme/widgets", outcome="success",
                  findings=[{"title": "f"}]),
    ])
    pull = _FakePull([_FakeFile("a.py", "@@ patch text @@", additions=3,
                                deletions=1)])
    _stub_github(monkeypatch, pull=pull)
    body = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "42",
                              "patches": "summary"}).json()
    assert body["files"] == [{
        "filename": "a.py", "status": "modified",
        "additions": 3, "deletions": 1,
    }]
    # default mode still carries patch text
    full = client.get("/api/dashboard/pr",
                      params={"repo": "acme/widgets", "pr": "42"}).json()
    assert full["files"][0]["patch"] == "@@ patch text @@"


def test_analytics_tokens_per_stage(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1", prompt_tokens=1, total_tokens=1,
                  stage_tokens={
                      "review": {"calls": 2, "prompt_tokens": 800,
                                 "completion_tokens": 200, "total_tokens": 1000,
                                 "cache_read_tokens": 300},
                      "verify": {"calls": 1, "prompt_tokens": 400,
                                 "completion_tokens": 100, "total_tokens": 500},
                  }),
        _run_line(pr="2", prompt_tokens=1, total_tokens=1,
                  stage_tokens={
                      "review": {"calls": 1, "prompt_tokens": 100,
                                 "completion_tokens": 50, "total_tokens": 150},
                  }),
        _run_line(pr="3", prompt_tokens=1, total_tokens=1),  # no stage_tokens
        _run_line(pr="4", prompt_tokens=1, total_tokens=1,
                  stage_tokens="not-a-dict"),  # ignored
        _run_line(pr="5", prompt_tokens=1, total_tokens=1,
                  stage_tokens={"bad": "nope", "ok": {"calls": 1,
                  "total_tokens": 10, "prompt_tokens": 10}}),
    ])
    body = client.get("/api/dashboard/analytics").json()
    stages = {s["stage"]: s for s in body["tokens"]["per_stage"]}
    assert stages["review"]["calls"] == 3
    assert stages["review"]["prompt_tokens"] == 900
    assert stages["review"]["total_tokens"] == 1150
    assert stages["verify"]["total_tokens"] == 500
    assert stages["ok"]["total_tokens"] == 10
    # Sorted by total_tokens desc.
    assert [s["stage"] for s in body["tokens"]["per_stage"]][0] == "review"


def test_analytics_tokens_per_stage_absent_for_old_records(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [_run_line(pr="1", prompt_tokens=10,
                                 completion_tokens=5, total_tokens=15)])
    body = client.get("/api/dashboard/analytics").json()
    assert "per_stage" not in body["tokens"]


def test_analytics_quality_gate_and_ratings(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [
        _run_line(pr="1", gate_status="passed",
                  ratings={"security": "A", "reliability": "B",
                           "maintainability": "C"}),
        _run_line(pr="2", gate_status="failed", gate_failed_count=2,
                  ratings={"security": "D", "reliability": "C"}),
        _run_line(pr="3", gate_status="skipped"),
        _run_line(pr="4"),  # no gate fields -> ignored
        _run_line(pr="5", gate_status="bogus",
                  ratings={"security": "Z", "reliability": "a"}),
        _run_line(pr="6", gate_status="passed",
                  ratings={"security": "A"}),
    ])
    body = client.get("/api/dashboard/analytics").json()
    q = body["quality"]
    assert q["evaluated"] == 3
    assert q["passed"] == 2
    assert q["failed"] == 1
    assert q["skipped"] == 1
    assert q["pass_rate"] == round(2 / 3, 4)
    assert q["ratings"]["security"] == {"A": 2, "D": 1}
    # "a" coerces to "A"; "Z" is dropped by the ratings sanitizer.
    assert q["ratings"]["reliability"] == {"A": 1, "B": 1, "C": 1}
    assert q["ratings"]["maintainability"] == {"C": 1}
    assert q["per_day"] and q["per_day"][0]["date"]


def test_analytics_quality_absent_without_gate_data(client):
    repo = dashboard._REPO_ROOT
    _write_runs(repo, [_run_line(pr="1")])
    body = client.get("/api/dashboard/analytics").json()
    assert body["quality"] is None
