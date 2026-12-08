"""Tests for the dashboard settings override layer.

Covers ``pr_agent.config_utils`` (override file round-trip, secret-pattern
rejection, atomic 0600 writes, malformed-TOML tolerance), the loader-side
merge in ``config_loader.apply_dashboard_overrides``, and value coercion for
``POST /api/dashboard/settings``.
"""

import os
import stat
import tomllib

from pr_agent import config_utils
from pr_agent.config_loader import apply_dashboard_overrides, global_settings
from pr_agent.servers import dashboard


class _FakeSettings:
    """Minimal Dynaconf-like object: section -> dict."""

    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


# ---------------------------------------------------------------------------
# config_utils: file round-trip + permissions
# ---------------------------------------------------------------------------

def test_override_round_trip(tmp_path):
    path = tmp_path / "repo_memory" / "dashboard_overrides.toml"
    overrides = {
        "config": {"model": "openai/test-model", "ai_timeout": 42,
                   "publish_output": True},
        "pr_reviewer": {"num_max_findings": 7,
                        "fallback_note": None},  # None dropped (no TOML null)
        "skills": {"paths": ["a", "b"], "max_skills_tokens": 1234},
    }
    written = config_utils.write_override_file(overrides, path)
    assert written == path
    assert path.is_file()
    if os.name != "nt":  # POSIX mode bits are not enforceable on Windows
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    parsed = tomllib.loads(path.read_text())
    assert parsed["config"]["model"] == "openai/test-model"
    assert parsed["config"]["ai_timeout"] == 42
    assert parsed["config"]["publish_output"] is True
    assert parsed["pr_reviewer"]["num_max_findings"] == 7
    assert "fallback_note" not in parsed["pr_reviewer"]
    assert parsed["skills"]["paths"] == ["a", "b"]

    loaded = config_utils.load_override_file(path)
    assert loaded["config"]["ai_timeout"] == 42
    assert loaded["skills"]["paths"] == ["a", "b"]


def test_override_round_trip_string_escaping(tmp_path):
    path = tmp_path / "o.toml"
    tricky = 'va"l\\ue\n多字\ttab'
    config_utils.write_override_file({"config": {"model": tricky}}, path)
    assert config_utils.load_override_file(path)["config"]["model"] == tricky


def test_load_missing_and_malformed(tmp_path):
    assert config_utils.load_override_file(tmp_path / "nope.toml") == {}
    bad = tmp_path / "bad.toml"
    bad.write_text("this is = = not toml [[[")
    assert config_utils.load_override_file(bad) == {}
    bad.write_text("just a string")
    assert config_utils.load_override_file(bad) == {}
    # Non-table top-level sections are dropped.
    bad.write_text('[config]\nmodel = "x"\nscalar = 1\n')
    # 'scalar = 1' inside a table is a field, not a section — still parses.
    assert config_utils.load_override_file(bad)["config"]["model"] == "x"


# ---------------------------------------------------------------------------
# Secret-pattern rejection (loader merge + write path)
# ---------------------------------------------------------------------------

def test_secret_field_names():
    for bad in ("key", "api_key", "apikey", "private_key", "user_token",
                "access_token", "webhook_secret", "client_secret",
                "password", "passwd", "credentials", "credential",
                "private", "session_key", "auth_token_id", "OPENAI.KEY"):
        assert config_utils.is_secret_field_name(bad), bad
    for ok in ("model", "ai_timeout", "max_output_tokens",
               "max_skills_tokens", "custom_model_max_tokens",
               "inline_key_issues", "api_base", "app_id", "installation_id",
               "num_max_findings", "paths", "enabled", "fallback_models"):
        assert not config_utils.is_secret_field_name(ok), ok


def test_whitelist_keys_are_never_secret_shaped():
    """Every dashboard-whitelisted key must survive the secret filter."""
    for _label, prefix, keys in dashboard._SETTINGS_GROUPS:
        assert not config_utils.is_secret_field_name(prefix)
        for key in keys:
            assert not config_utils.is_secret_field_name(key), key


def test_merge_rejects_secret_fields():
    fake = _FakeSettings({
        "openai": {"key": "real-secret", "api_base": "https://x"},
        "config": {"model": "old"},
    })
    rejected = config_utils.merge_override_into_settings(fake, {
        "openai": {"key": "stolen", "api_base": "https://new"},
        "config": {"model": "new-model"},
        "credentials": {"user": "x"},
    })
    assert set(rejected) == {"openai.key", "credentials"}
    # Secret field untouched; non-secret fields applied.
    assert fake.data["openai"]["key"] == "real-secret"
    assert fake.data["openai"]["api_base"] == "https://new"
    assert fake.data["config"]["model"] == "new-model"
    assert "credentials" not in fake.data


def test_merge_preserves_unrelated_section_fields():
    fake = _FakeSettings({"config": {"model": "m", "other": "keep"}})
    config_utils.merge_override_into_settings(fake, {"config": {"model": "m2"}})
    assert fake.data["config"] == {"model": "m2", "other": "keep"}


def test_write_drops_secret_fields(tmp_path):
    path = tmp_path / "o.toml"
    config_utils.write_override_file(
        {"openai": {"key": "sk-evil", "api_base": "ok"},
         "config": {"model": "m"}}, path)
    text = path.read_text()
    assert "sk-evil" not in text
    assert "api_base" in text
    loaded = config_utils.load_override_file(path)
    assert "key" not in loaded.get("openai", {})


# ---------------------------------------------------------------------------
# Loader integration: config_loader.apply_dashboard_overrides
# ---------------------------------------------------------------------------

def test_apply_overrides_to_global_settings(tmp_path, monkeypatch):
    """Override beats configuration.toml values; secrets stay untouched."""
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path))
    path = config_utils.overrides_path()
    assert path == tmp_path / "dashboard_overrides.toml"

    before_key = global_settings.get("openai.key")
    before_config = dict(global_settings.get("config") or {})
    before_openai = dict(global_settings.get("openai") or {})
    try:
        config_utils.write_override_file({
            "config": {"model": "OVERRIDE-SENTINEL-MODEL"},
            "openai": {"key": "EVIL-KEY", "api_base": "https://override"},
        }, path)
        apply_dashboard_overrides(global_settings)

        assert global_settings.get("config.model") == "OVERRIDE-SENTINEL-MODEL"
        assert global_settings.get("openai.api_base") == "https://override"
        # Secret-shaped keys are refused by the merge layer.
        assert global_settings.get("openai.key") == before_key
    finally:
        global_settings.set("config", before_config)
        global_settings.set("openai", before_openai)


def test_apply_missing_file_is_noop(monkeypatch, tmp_path):
    monkeypatch.setenv("AI_REVIEW_REPO_MEMORY", str(tmp_path))
    before = global_settings.get("config.model")
    apply_dashboard_overrides(global_settings)
    assert global_settings.get("config.model") == before


# ---------------------------------------------------------------------------
# POST /api/dashboard/settings coercion + endpoint behaviour
# ---------------------------------------------------------------------------

def test_coerce_boolean():
    for raw, want in ((True, True), (False, False), ("true", True),
                      ("FALSE", False), ("1", True), ("0", False), (1, True),
                      (0, False)):
        value, reason = dashboard._coerce_setting_value("k", raw, "boolean")
        assert reason is None and value is want, (raw, value, reason)
    for raw in ("maybe", 2, None, [1]):
        value, reason = dashboard._coerce_setting_value("k", raw, "boolean")
        assert reason is not None


def test_coerce_number():
    assert dashboard._coerce_setting_value("k", 5, "number") == (5, None)
    assert dashboard._coerce_setting_value("k", 5.5, "number") == (5.5, None)
    assert dashboard._coerce_setting_value("k", "42", "number") == (42, None)
    assert dashboard._coerce_setting_value("k", "4.5", "number") == (4.5, None)
    for raw in ("abc", True, None, [1]):
        assert dashboard._coerce_setting_value("k", raw, "number")[1]


def test_coerce_string():
    assert dashboard._coerce_setting_value("k", "x", "string") == ("x", None)
    assert dashboard._coerce_setting_value("k", 5, "string") == ("5", None)
    assert dashboard._coerce_setting_value("k", True, "string")[1]
    assert dashboard._coerce_setting_value("k", ["a"], "string")[1]


def test_coerce_list():
    assert dashboard._coerce_setting_value("k", ["a", "b"], "list") == (
        ["a", "b"], None)
    assert dashboard._coerce_setting_value("k", "a, b", "list") == (
        ["a", "b"], None)
    assert dashboard._coerce_setting_value("k", {"a": 1}, "list")[1]
    assert dashboard._coerce_setting_value("k", [{"a": 1}], "list")[1]


def test_coerce_unknown_accepts_scalars():
    assert dashboard._coerce_setting_value("k", "v", "unknown") == ("v", None)
    assert dashboard._coerce_setting_value("k", 3, "unknown") == (3, None)
    assert dashboard._coerce_setting_value("k", ["a"], "unknown") == (["a"], None)
    assert dashboard._coerce_setting_value("k", {"a": 1}, "unknown")[1]
