"""P0-5: SHINO_REQUIRE_APP_DEPLOYMENT fail-closed guard.

When the env flag is truthy, GithubProvider must refuse any
``deployment_type != 'app'`` before reaching the ``user_token`` fallback.
Default OFF keeps self-hosted user deployments working.
"""

import pytest
from github import Github

from pr_agent.config_loader import get_settings
from pr_agent.git_providers.github_provider import (
    GithubProvider,
    REQUIRE_APP_DEPLOYMENT_ENV,
)


@pytest.fixture
def deployment_type():
    settings = get_settings()
    previous = settings.get("GITHUB.DEPLOYMENT_TYPE")
    yield settings
    settings.set("GITHUB.DEPLOYMENT_TYPE", previous)


def _provider():
    # Bypass __init__ (which would build a real client); _get_github_client
    # is the unit under test and sets deployment_type itself.
    provider = object.__new__(GithubProvider)
    provider.installation_id = None
    provider.base_url = "https://api.github.com"
    return provider


def test_flag_on_user_deployment_fails_closed(deployment_type, monkeypatch):
    monkeypatch.setenv(REQUIRE_APP_DEPLOYMENT_ENV, "1")
    deployment_type.set("GITHUB.DEPLOYMENT_TYPE", "user")
    with pytest.raises(ValueError, match=REQUIRE_APP_DEPLOYMENT_ENV):
        _provider()._get_github_client()


@pytest.mark.parametrize("value", ["true", "YES", "on"])
def test_flag_truthy_variants_fail_closed(deployment_type, monkeypatch, value):
    monkeypatch.setenv(REQUIRE_APP_DEPLOYMENT_ENV, value)
    deployment_type.set("GITHUB.DEPLOYMENT_TYPE", "user")
    with pytest.raises(ValueError, match=REQUIRE_APP_DEPLOYMENT_ENV):
        _provider()._get_github_client()


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_flag_off_or_falsy_keeps_user_deployment(deployment_type, monkeypatch, value):
    monkeypatch.setenv(REQUIRE_APP_DEPLOYMENT_ENV, value)
    deployment_type.set("GITHUB.DEPLOYMENT_TYPE", "user")
    client = _provider()._get_github_client()
    # user_token from .secrets.toml is used — the guard must not interfere.
    assert isinstance(client, Github)


def test_flag_unset_keeps_user_deployment(deployment_type, monkeypatch):
    monkeypatch.delenv(REQUIRE_APP_DEPLOYMENT_ENV, raising=False)
    deployment_type.set("GITHUB.DEPLOYMENT_TYPE", "user")
    assert isinstance(_provider()._get_github_client(), Github)


def test_flag_on_app_deployment_never_consults_user_token(deployment_type, monkeypatch):
    monkeypatch.setenv(REQUIRE_APP_DEPLOYMENT_ENV, "1")
    deployment_type.set("GITHUB.DEPLOYMENT_TYPE", "app")
    # App path requires an installation id; the provider has none, so it must
    # fail on the app-auth branch — proving user_token was never reached.
    with pytest.raises(ValueError, match="installation ID"):
        _provider()._get_github_client()
