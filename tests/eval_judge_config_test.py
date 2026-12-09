"""Unit tests for evals/judge.py [openai] config resolution precedence."""

import pytest

from evals import judge


def _write_secrets(path, openai: dict | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if openai is None:
        path.write_text("[github]\nuser_token = 'x'\n", encoding="utf-8")
        return
    lines = ["[openai]"]
    for k, v in openai.items():
        lines.append(f'{k} = "{v}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def secrets_chain(tmp_path, monkeypatch):
    """Point judge.SECRETS_CANDIDATES at tmp files; clear env overrides."""
    root, settings, prod = (
        tmp_path / ".secrets.toml",
        tmp_path / "settings" / ".secrets.toml",
        tmp_path / "settings_prod" / ".secrets.toml",
    )
    monkeypatch.setattr(judge, "SECRETS_CANDIDATES", (root, settings, prod))
    monkeypatch.delenv("OPENAI__KEY", raising=False)
    monkeypatch.delenv("OPENAI__API_BASE", raising=False)
    return root, settings, prod


class TestLoadRouterConfig:
    def test_root_secrets_still_works(self, secrets_chain):
        root, _settings, _prod = secrets_chain
        _write_secrets(root, {"key": "root-key", "api_base": "http://root:1/v1"})
        url, key = judge._load_router_config()
        assert key == "root-key"
        assert url == "http://root:1/v1/chat/completions"

    def test_settings_prod_picked_up_when_root_lacks_openai(self, secrets_chain):
        root, _settings, prod = secrets_chain
        _write_secrets(root, None)
        _write_secrets(prod, {"key": "prod-key", "api_base": "http://prod:2/v1"})
        url, key = judge._load_router_config()
        assert key == "prod-key"
        assert url == "http://prod:2/v1/chat/completions"

    def test_later_file_wins_per_field(self, secrets_chain):
        root, settings, prod = secrets_chain
        _write_secrets(root, {"key": "root-key", "api_base": "http://root:1/v1"})
        _write_secrets(settings, {"key": "settings-key"})
        _write_secrets(prod, {"api_base": "http://prod:2/v1"})
        url, key = judge._load_router_config()
        # key from settings (prod has none), api_base from prod (last wins)
        assert key == "settings-key"
        assert url == "http://prod:2/v1/chat/completions"

    def test_env_vars_outrank_files(self, secrets_chain, monkeypatch):
        root, _settings, prod = secrets_chain
        _write_secrets(root, {"key": "root-key", "api_base": "http://root:1/v1"})
        _write_secrets(prod, {"key": "prod-key", "api_base": "http://prod:2/v1"})
        monkeypatch.setenv("OPENAI__KEY", "env-key")
        monkeypatch.setenv("OPENAI__API_BASE", "http://env:3/v1")
        url, key = judge._load_router_config()
        assert key == "env-key"
        assert url == "http://env:3/v1/chat/completions"

    def test_env_key_only_keeps_file_api_base(self, secrets_chain, monkeypatch):
        root, _settings, _prod = secrets_chain
        _write_secrets(root, {"key": "root-key", "api_base": "http://root:1/v1"})
        monkeypatch.setenv("OPENAI__KEY", "env-key")
        url, key = judge._load_router_config()
        assert key == "env-key"
        assert url == "http://root:1/v1/chat/completions"

    def test_no_key_anywhere_raises(self, secrets_chain):
        root, settings, prod = secrets_chain
        for p in (root, settings, prod):
            _write_secrets(p, None)
        with pytest.raises(RuntimeError, match="openai"):
            judge._load_router_config()

    def test_missing_files_tolerated(self, secrets_chain):
        # No files written at all -> still raises cleanly, not FileNotFoundError.
        with pytest.raises(RuntimeError):
            judge._load_router_config()

    def test_default_router_url_without_api_base(self, secrets_chain):
        root, _settings, _prod = secrets_chain
        _write_secrets(root, {"key": "k"})
        url, _key = judge._load_router_config()
        assert url == judge.DEFAULT_ROUTER_URL
