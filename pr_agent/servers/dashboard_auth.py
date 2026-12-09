"""Cookie-session auth for the ops dashboard.

Replaces HTTP Basic Auth (browser popup, lost sessions) with a signed
HttpOnly cookie issued by a real login page. Enabled only when a password
is configured — env ``AI_REVIEW_DASHBOARD_PASSWORD`` or
``dashboard.auth_password`` in settings (``.secrets.toml``). When unset the
dashboard stays open, preserving dev/test behavior.

Protected surface: ``/dashboard`` (SPA) and ``/api/dashboard/*``.
``/api/v1/*`` webhooks and ``/retrigger`` live outside those prefixes and
keep their own auth (signature verification / RETRIGGER_TOKEN).
"""

import hashlib
import hmac
import os
import time
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from pr_agent.config_loader import global_settings

COOKIE_NAME = "ai_review_session"
SESSION_TTL_S = 7 * 24 * 3600
_AUTH_PREFIX = "/api/dashboard/auth/"
_DASH_PREFIX = "/dashboard"
_LOGIN_PAGE = "login.html"

router = APIRouter()


def _password() -> str:
    pw = os.environ.get("AI_REVIEW_DASHBOARD_PASSWORD", "").strip()
    if pw:
        return pw
    try:
        return str(global_settings.get("dashboard.auth_password") or "").strip()
    except Exception:
        return ""


def _secret(password: str) -> bytes:
    return hashlib.sha256(b"ai-review-dashboard|" + password.encode("utf-8")).digest()


def _sign(exp: int, password: str) -> str:
    return hmac.new(_secret(password), str(exp).encode(), hashlib.sha256).hexdigest()


def _issue_token(password: str) -> str:
    exp = int(time.time()) + SESSION_TTL_S
    return f"{exp}.{_sign(exp, password)}"


def _token_valid(token: str, password: str) -> bool:
    try:
        exp_s, sig = token.rsplit(".", 1)
        exp = int(exp_s)
    except (ValueError, AttributeError):
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(sig, _sign(exp, password))


def _authenticated(request: Request) -> bool:
    pw = _password()
    if not pw:
        return True
    token = request.cookies.get(COOKIE_NAME, "")
    return bool(token) and _token_valid(token, pw)


@router.post("/api/dashboard/auth/login")
async def auth_login(request: Request):
    pw = _password()
    if not pw:
        return JSONResponse({"ok": True, "auth": "disabled"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    given = str((body or {}).get("password") or "")
    if not hmac.compare_digest(given, pw):
        return JSONResponse({"ok": False, "error": "invalid password"}, status_code=401)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        COOKIE_NAME, _issue_token(pw), max_age=SESSION_TTL_S,
        httponly=True, samesite="lax", path="/",
        # Secure only when actually behind HTTPS — the VPS serves plain HTTP.
        secure=request.url.scheme == "https" or
        request.headers.get("x-forwarded-proto") == "https",
    )
    return resp


@router.post("/api/dashboard/auth/logout")
async def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@router.get("/api/dashboard/auth/check")
async def auth_check(request: Request):
    return {"authenticated": _authenticated(request), "auth": "enabled" if _password() else "disabled"}


class DashboardAuthMiddleware(BaseHTTPMiddleware):
    """Gate ``/dashboard`` + ``/api/dashboard/*`` behind the session cookie.

    API paths get a JSON 401 the SPA can turn into a login redirect; page
    paths get a relative redirect to ``login.html`` (resolves correctly
    under any deploy prefix since the SPA is single-route).
    """

    def __init__(self, app: ASGIApp):
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        is_api = path.startswith("/api/dashboard")
        is_page = path == _DASH_PREFIX or path.startswith(_DASH_PREFIX + "/")
        if not (is_api or is_page) or path.startswith(_AUTH_PREFIX):
            return await call_next(request)
        if path == _DASH_PREFIX + "/" + _LOGIN_PAGE:
            return await call_next(request)
        if not _password() or _authenticated(request):
            return await call_next(request)
        if is_api:
            return JSONResponse({"error": "authentication required"}, status_code=401)
        # Relative redirect: from /dashboard → dashboard/login.html,
        # from /dashboard/… → login.html. Both land on the login page.
        target = "dashboard/" + _LOGIN_PAGE if path == _DASH_PREFIX else _LOGIN_PAGE
        return RedirectResponse(url=quote(target), status_code=302)
