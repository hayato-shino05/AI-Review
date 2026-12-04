"""Baseline timing for /api/dashboard/* endpoints via FastAPI TestClient.

Builds a synthetic repo_memory + log file, points dashboard at them, and times
each GET endpoint N times. Usage: venv/bin/python tmp/bench_dashboard.py
"""
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from pr_agent.servers import dashboard

N = 20


def main():
    tmp = Path(tempfile.mkdtemp(prefix="dashbench-"))
    repo = tmp / "repo"
    (repo / "repo_memory").mkdir(parents=True)
    (repo / "evals" / "history").mkdir(parents=True)
    (repo / "evals" / "specs").mkdir(parents=True)

    # ~500 review run lines (~512KB-ish tail window)
    runs_path = repo / "repo_memory" / "review_runs.jsonl"
    with runs_path.open("w") as f:
        for i in range(600):
            rec = {
                "ts": f"2026-02-{(i % 28) + 1:02d}T10:00:00+00:00",
                "repo": f"acme/repo-{i % 7}", "pr": str(i % 50),
                "level": "full", "trigger": "push",
                "outcome": "success" if i % 5 else "failure",
                "findings_count": i % 9, "p1_count": i % 3,
                "p2_count": i % 4, "p3_count": i % 2,
                "duration_s": 10.0 + (i % 60), "model": f"m{i % 3}",
                "error": None if i % 5 else "boom",
                "findings": [{"severity": "P1", "file": "a.py",
                              "line": i, "title": "t" * 50,
                              "finding_id": f"f{i}"}],
            }
            f.write(json.dumps(rec) + "\n")

    # log file with structlog-style JSON lines
    log_path = tmp / "pr-agent.log"
    with log_path.open("w") as f:
        for i in range(3000):
            rec = {"text": "x" * 40, "record": {
                "time": {"repr": "2026-02-01 10:00:00", "timestamp": 1.0},
                "level": {"name": "INFO" if i % 7 else "ERROR"},
                "message": f"event {i} " + "x" * 80,
                "extra": {"api_url": f"https://api.github.com/repos/acme/r/pulls/{i % 9}",
                          "repo": f"acme/r{i % 3}", "command": "review",
                          "request_id": str(i)},
                "function": "fn"}}
            f.write(json.dumps(rec) + "\n")

    dashboard._REPO_ROOT = repo
    dashboard._log_path = lambda: str(log_path)

    app = FastAPI()
    app.include_router(dashboard.router)
    client = TestClient(app)

    endpoints = [
        ("overview", "/api/dashboard/overview"),
        ("queue", "/api/dashboard/queue"),
        ("circuits", "/api/dashboard/circuits"),
        ("models", "/api/dashboard/models"),
        ("activity", "/api/dashboard/activity"),
        ("eval", "/api/dashboard/eval"),
        ("runs", "/api/dashboard/runs?limit=200"),
        ("runs-filtered", "/api/dashboard/runs?repo=acme/repo-1&limit=100"),
        ("analytics", "/api/dashboard/analytics"),
        ("eval-jobs", "/api/dashboard/eval/jobs"),
        ("settings", "/api/dashboard/settings"),
    ]

    print(f"{'endpoint':<16} {'mean_ms':>9} {'p95_ms':>9} {'min_ms':>8} {'max_ms':>8}")
    for name, path in endpoints:
        times = []
        for _ in range(N):
            t0 = time.perf_counter()
            r = client.get(path)
            times.append((time.perf_counter() - t0) * 1000)
            assert r.status_code == 200, (name, r.status_code)
        times.sort()
        mean = statistics.mean(times)
        p95 = times[int(0.95 * (len(times) - 1))]
        print(f"{name:<16} {mean:9.2f} {p95:9.2f} {times[0]:8.2f} {times[-1]:8.2f}")


if __name__ == "__main__":
    main()
