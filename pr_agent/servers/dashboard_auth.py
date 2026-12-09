"""Cookie-session auth shared by the ops dashboard and nginx-fronted services.

Two credential modes, checked in order:

1. **htpasswd** — ``AI_REVIEW_HTPASSWD`` env or ``auth.htpasswd_path`` in
   settings points at an Apache htpasswd file (e.g. the same
   ``.cliproxy.htpasswd`` nginx uses). Login requires username+password;
   apr1-MD5 hashes verify via the stdlib ``crypt`` module. One credential
   store can then front multiple services through nginx ``auth_request``.
2. **password** — ``AI_REVIEW_DASHBOARD_PASSWORD`` env or
   ``dashboard.auth_password`` in settings; password-only login.

When neither is configured the dashboard stays open (dev/test default).

Gated surface: ``/dashboard`` + ``/api/dashboard/*`` (app middleware) and
any nginx location using ``auth_request`` against ``/auth/check``.
``/api/v1/*`` webhooks and ``/retrigger`` keep their own auth.
"""

import hashlib
import hmac
import os
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from pr_agent.config_loader import global_settings

COOKIE_NAME = "ai_review_session"
SESSION_TTL_S = 7 * 24 * 3600
_AUTH_PREFIX = "/api/dashboard/auth/"
_DASH_PREFIX = "/dashboard"
_LOGIN_PAGE = "login.html"
_WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"

router = APIRouter()


def _htpasswd_path() -> str:
    p = os.environ.get("AI_REVIEW_HTPASSWD", "").strip()
    if p:
        return p
    try:
        return str(global_settings.get("auth.htpasswd_path") or "").strip()
    except Exception:
        return ""


def _password() -> str:
    pw = os.environ.get("AI_REVIEW_DASHBOARD_PASSWORD", "").strip()
    if pw:
        return pw
    try:
        return str(global_settings.get("dashboard.auth_password") or "").strip()
    except Exception:
        return ""


def auth_mode() -> str:
    """'htpasswd' | 'password' | 'disabled'."""
    if _htpasswd_path():
        return "htpasswd"
    if _password():
        return "password"
    return "disabled"


def _secret_material() -> bytes:
    env_secret = os.environ.get("AI_REVIEW_DASHBOARD_SECRET", "").strip()
    if env_secret:
        return env_secret.encode()
    hp = _htpasswd_path()
    if hp:
        try:
            return hashlib.sha256(b"ai-review-auth|" + Path(hp).read_bytes()).digest()
        except OSError:
            pass
    pw = _password()
    if pw:
        return b"ai-review-dashboard|" + pw.encode("utf-8")
    return b"ai-review-dashboard|open"


def _sign(exp: int) -> str:
    return hmac.new(_secret_material(), str(exp).encode(), hashlib.sha256).hexdigest()


def _issue_token() -> str:
    exp = int(time.time()) + SESSION_TTL_S
    return f"{exp}.{_sign(exp)}"


def _token_valid(token: str) -> bool:
    try:
        exp_s, sig = token.rsplit(".", 1)
        exp = int(exp_s)
    except (ValueError, AttributeError):
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(sig, _sign(exp))


def _authenticated(request: Request) -> bool:
    if auth_mode() == "disabled":
        return True
    token = request.cookies.get(COOKIE_NAME, "")
    return bool(token) and _token_valid(token)


# ---------- htpasswd verification ----------

_htpasswd_cache: dict = {"path": "", "mtime": 0.0, "entries": {}}


def _htpasswd_entries() -> dict:
    """username -> hash, cached on file mtime."""
    path = _htpasswd_path()
    try:
        st = os.stat(path)
    except OSError:
        return {}
    if _htpasswd_cache["path"] == path and _htpasswd_cache["mtime"] == st.st_mtime:
        return _htpasswd_cache["entries"]
    entries: dict[str, str] = {}
    try:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            user, _, h = line.partition(":")
            entries[user.strip()] = h.strip()
    except OSError:
        pass
    _htpasswd_cache.update({"path": path, "mtime": st.st_mtime, "entries": entries})
    return entries


def _verify_htpasswd(username: str, password: str) -> bool:
    """Verify against htpasswd entries; supports apr1/bcrypt/sha via crypt."""
    h = _htpasswd_entries().get(username)
    if not h:
        return False
    try:
        import crypt
        return hmac.compare_digest(crypt.crypt(password, h), h)
    except (ImportError, ValueError, OSError):
        return False


# ---------- endpoints ----------

async def _login(request: Request):
    mode = auth_mode()
    if mode == "disabled":
        return JSONResponse({"ok": True, "auth": "disabled"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    body = body or {}
    ok = False
    if mode == "htpasswd":
        user = str(body.get("username") or "")
        pw = str(body.get("password") or "")
        ok = bool(user) and _verify_htpasswd(user, pw)
    else:
        given = str(body.get("password") or "")
        ok = hmac.compare_digest(given, _password())
    if not ok:
        return JSONResponse({"ok": False, "error": "invalid credentials"}, status_code=401)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(
        COOKIE_NAME, _issue_token(), max_age=SESSION_TTL_S,
        httponly=True, samesite="lax", path="/",
        secure=request.url.scheme == "https" or
        request.headers.get("x-forwarded-proto") == "https",
    )
    return resp


@router.post("/api/dashboard/auth/login")
@router.post("/auth/login")
async def auth_login(request: Request):
    return await _login(request)


@router.post("/api/dashboard/auth/logout")
@router.post("/auth/logout")
async def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@router.get("/api/dashboard/auth/check")
async def auth_check(request: Request):
    return {"authenticated": _authenticated(request), "auth": auth_mode()}


@router.get("/auth/check")
async def auth_check_nginx(request: Request):
    """nginx ``auth_request`` target: 2xx = allow, 401 = deny."""
    if _authenticated(request):
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": False}, status_code=401)


@router.get("/login")
async def login_page():
    page = _WEB_DIR / _LOGIN_PAGE
    if not page.is_file():
        return JSONResponse({"error": "login page missing"}, status_code=404)
    return FileResponse(page)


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
        if auth_mode() == "disabled" or _authenticated(request):
            return await call_next(request)
        if is_api:
            return JSONResponse({"error": "authentication required"}, status_code=401)
        # Relative redirect: from /dashboard → dashboard/login.html,
        # from /dashboard/… → login.html. Both land on the login page.
        target = "dashboard/" + _LOGIN_PAGE if path == _DASH_PREFIX else _LOGIN_PAGE
        return RedirectResponse(url=quote(target), status_code=302)
