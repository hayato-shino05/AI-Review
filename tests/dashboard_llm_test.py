"""Tests for ``GET/POST /api/dashboard/llm`` — LLM gateway connection.

The API key is written to ``<repo>/pr_agent/settings_prod/.secrets.toml``
under ``[openai]`` via a comment/section-preserving text edit; ``api_base``
rides the existing ``dashboard_overrides.toml`` mechanism. Secrets are never
echoed — only ``api_key_set`` and a last-4 ``api_key_hint``.
"""

import json
import tomllib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pr_agent import config_loader, config_utils
from pr_agent.servers import dashboard


class _FakeSettings:
    """Minimal Dynaconf-like object keyed by lowercase section name."""

    def __init__(self, data=None):
        self.data = {k.lower(): v for k, v in (data or {}).items()}

    def get(self, key, default=None):
        if "." in key:
            section, field = key.split(".", 1)
            sec = self.data.get(section.lower())
            if isinstance(sec, dict):
                for k, v in sec.items():
                    if k.lower() == field.lower():
                        return v
            return default
        return self.data.get(key.lower(), default)

    def set(self, key, value):
        self.data[key.lower()] = value


@pytest.fixture()
def llm_env(tmp_path, monkeypatch):
    """Isolated repo root + fake settings; returns (client, secrets_path)."""
    repo = tmp_path / "repo"
    secrets = repo / "pr_agent" / "settings_prod" / ".secrets.toml"
    secrets.parent.mkdir(parents=True)
    monkeypatch.setattr(dashboard, "_REPO_ROOT", repo)
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(repo / "repo_memory"))
    monkeypatch.delenv("OPENAI__KEY", raising=False)

    fake = _FakeSettings({"openai": {}})
    monkeypatch.setattr(
        config_loader, "get_settings", lambda use_context=True: fake)

    app = FastAPI()
    app.include_router(dashboard.router)
    return TestClient(app), secrets, fake


def _write_secrets(path, text):
    path.write_text(text, encoding="utf-8")


def test_get_llm_unset(llm_env):
    client, _secrets, _fake = llm_env
    r = client.get("/api/dashboard/llm")
    assert r.status_code == 200
    body = r.json()
    assert body["api_key_set"] is False
    assert body["api_key_hint"] is None
    assert body["source"] == "unset"
    assert "api_base" in body


def test_get_llm_never_returns_raw_key(llm_env):
    client, secrets, fake = llm_env
    sentinel = "sk-sentinel-SECRET-9876"
    _write_secrets(secrets, (
        "# comment stays\n"
        "[config]\nmodel = \"x\"\n\n"
        "[openai]\n"
        f"key = \"{sentinel}\"\n"
        "api_base = \"https://gw.example.com\"\n"))
    fake.data["openai"] = {"key": sentinel, "api_base": "https://gw.example.com"}
    r = client.get("/api/dashboard/llm")
    assert r.status_code == 200
    assert sentinel not in r.text
    body = r.json()
    assert body["api_key_set"] is True
    assert body["source"] == "secrets"
    assert body["api_key_hint"] == "…9876"
    assert body["api_base"] == "https://gw.example.com"


def test_get_llm_masks_api_base_userinfo(llm_env):
    client, _secrets, fake = llm_env
    fake.data["openai"] = {"api_base": "https://user:pw@gw.example.com/v1"}
    body = client.get("/api/dashboard/llm").json()
    assert body["api_base"] == "https://***@gw.example.com/v1"
    assert "user:pw" not in json.dumps(body)


def test_get_llm_env_source_wins(llm_env, monkeypatch):
    client, secrets, _fake = llm_env
    _write_secrets(secrets, '[openai]\nkey = "file-key-aaaa"\n')
    monkeypatch.setenv("OPENAI__KEY", "env-key-bbbb")
    body = client.get("/api/dashboard/llm").json()
    assert body["source"] == "env"
    assert body["api_key_hint"] == "…bbbb"
    assert "env-key-bbbb" not in json.dumps(body)


def test_post_llm_writes_key_and_preserves_file(llm_env):
    client, secrets, fake = llm_env
    _write_secrets(secrets, (
        "# header comment\n"
        "[config]\n"
        "model = \"keep-me\"  # inline comment\n\n"
        "[openai]\n"
        "api_base = \"https://old.example.com\"\n\n"
        "[github]\n"
        "app_id = 123\n"))
    new_key = "sk-new-key-4242"
    r = client.post("/api/dashboard/llm", json={"api_key": new_key})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert new_key not in r.text
    assert body["api_key_set"] is True
    assert body["api_key_hint"] == "…4242"

    parsed = tomllib.loads(secrets.read_text(encoding="utf-8"))
    assert parsed["openai"]["key"] == new_key
    assert parsed["openai"]["api_base"] == "https://old.example.com"
    assert parsed["config"]["model"] == "keep-me"
    assert parsed["github"]["app_id"] == 123
    # Unrelated lines/comments survive the text edit.
    text = secrets.read_text(encoding="utf-8")
    assert "# header comment" in text
    assert "# inline comment" in text
    # Live-applied into the running settings object.
    assert fake.data["openai"]["key"] == new_key


def test_post_llm_rejects_bad_api_base(llm_env):
    client, _secrets, _fake = llm_env
    for bad in ("javascript:alert(1)", "ftp://host/x",
                "https://user:pass@host/v1", "https://user@host/v1",
                "https://" + "a" * 600, "not a url", "http://"):
        r = client.post("/api/dashboard/llm", json={"api_base": bad})
        assert r.status_code == 400, bad
    # Valid base persists through dashboard_overrides.toml.
    r = client.post("/api/dashboard/llm",
                    json={"api_base": "https://gw.example.com/v1"})
    assert r.status_code == 200
    overrides = config_utils.load_override_file(config_utils.overrides_path())
    assert overrides["openai"]["api_base"] == "https://gw.example.com/v1"


def test_post_llm_clear_key(llm_env):
    client, secrets, fake = llm_env
    _write_secrets(secrets, (
        "[openai]\n"
        "key = \"sk-doomed-0000\"\n"
        "api_base = \"https://keep.example.com\"\n"))
    fake.data["openai"] = {"key": "sk-doomed-0000",
                           "api_base": "https://keep.example.com"}
    r = client.post("/api/dashboard/llm", json={"clear_api_key": True})
    assert r.status_code == 200
    body = r.json()
    assert body["api_key_set"] is False
    assert body["api_key_hint"] is None
    parsed = tomllib.loads(secrets.read_text(encoding="utf-8"))
    assert "key" not in parsed["openai"]
    assert parsed["openai"]["api_base"] == "https://keep.example.com"
    assert "key" not in fake.data["openai"]


def test_post_llm_validates_key_and_body(llm_env):
    client, secrets, _fake = llm_env
    assert client.post("/api/dashboard/llm", json={}).status_code == 400
    assert client.post("/api/dashboard/llm",
                       json={"api_key": "", "clear_api_key": True}
                       ).status_code == 400
    assert client.post("/api/dashboard/llm",
                       json={"api_key": "   "}).status_code == 400
    assert client.post("/api/dashboard/llm",
                       json={"api_key": "x" * 501}).status_code == 400
    assert client.post("/api/dashboard/llm",
                       json={"api_key": "bad\nkey"}).status_code == 400
    assert client.post("/api/dashboard/llm",
                       json={"api_key": 123}).status_code == 400
    assert not secrets.exists()


def test_post_llm_creates_missing_secrets_file(llm_env):
    client, secrets, _fake = llm_env
    r = client.post("/api/dashboard/llm", json={"api_key": "sk-fresh-1111"})
    assert r.status_code == 200
    assert secrets.is_file()
    parsed = tomllib.loads(secrets.read_text(encoding="utf-8"))
    assert parsed["openai"]["key"] == "sk-fresh-1111"
    assert "Managed by AI-Review dashboard" in secrets.read_text()


def test_post_llm_env_key_not_clobbered(llm_env, monkeypatch):
    client, secrets, fake = llm_env
    monkeypatch.setenv("OPENAI__KEY", "env-wins-9999")
    r = client.post("/api/dashboard/llm", json={"api_key": "file-loses-0000"})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "env"
    assert body["api_key_hint"] == "…9999"
    # File is still written (correct for next boot), but the live settings
    # object keeps the env value — no shadowing until restart.
    parsed = tomllib.loads(secrets.read_text(encoding="utf-8"))
    assert parsed["openai"]["key"] == "file-loses-0000"
    assert fake.data["openai"].get("key") != "file-loses-0000"
