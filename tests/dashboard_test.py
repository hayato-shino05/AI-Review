"""Smoke tests for the ops dashboard JSON API."""

import json
import time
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
