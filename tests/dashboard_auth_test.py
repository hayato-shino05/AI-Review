"""Dashboard cookie-session auth: token sign/verify, login/logout/check
endpoints, and the path-gating middleware."""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pr_agent.servers import dashboard_auth as da


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AI_REVIEW_DASHBOARD_PASSWORD", "s3cret")
    app = FastAPI()
    app.include_router(da.router)

    @app.get("/api/dashboard/ping")
    async def ping():
        return {"ok": True}

    @app.get("/dashboard/")
    async def page():
        return {"page": True}

    @app.get("/api/v1/webhook")
    async def webhook():
        return {"open": True}

    app.add_middleware(da.DashboardAuthMiddleware)
    return TestClient(app)


def test_token_roundtrip_and_tamper():
    tok = da._issue_token("pw")
    assert da._token_valid(tok, "pw")
    assert not da._token_valid(tok, "other")
    assert not da._token_valid(tok + "x", "pw")
    assert not da._token_valid("garbage", "pw")


def test_token_expired():
    exp = int(time.time()) - 10
    tok = f"{exp}.{da._sign(exp, 'pw')}"
    assert not da._token_valid(tok, "pw")


def test_api_requires_auth(client):
    r = client.get("/api/dashboard/ping")
    assert r.status_code == 401
    assert r.json()["error"] == "authentication required"


def test_page_redirects_to_login(client):
    r = client.get("/dashboard/", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].endswith("login.html")


def test_login_sets_cookie_and_grants_access(client):
    r = client.post("/api/dashboard/auth/login", json={"password": "wrong"})
    assert r.status_code == 401
    r = client.post("/api/dashboard/auth/login", json={"password": "s3cret"})
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert da.COOKIE_NAME in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    r = client.get("/api/dashboard/ping")
    assert r.status_code == 200
    r = client.get("/dashboard/")
    assert r.status_code == 200


def test_logout_clears_session(client):
    client.post("/api/dashboard/auth/login", json={"password": "s3cret"})
    client.post("/api/dashboard/auth/logout")
    assert client.get("/api/dashboard/ping").status_code == 401


def test_webhook_prefix_untouched(client):
    assert client.get("/api/v1/webhook").status_code == 200


def test_login_page_exempt(client):
    r = client.get("/dashboard/login.html")
    assert r.status_code != 302 or "login.html" not in r.headers.get("location", "")


def test_auth_disabled_without_password(monkeypatch):
    monkeypatch.delenv("AI_REVIEW_DASHBOARD_PASSWORD", raising=False)
    app = FastAPI()
    app.add_middleware(da.DashboardAuthMiddleware)

    @app.get("/api/dashboard/ping")
    async def ping():
        return {"ok": True}

    c = TestClient(app)
    # No password configured and no settings override → open.
    if da._password():
        pytest.skip("settings provide a dashboard password in this env")
    assert c.get("/api/dashboard/ping").status_code == 200
