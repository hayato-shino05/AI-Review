"""Dashboard LLM gateway connection endpoints (/api/dashboard/llm).

The API key lives only in ``pr_agent/settings_prod/.secrets.toml``; responses
expose ``api_key_set`` and a last-4 hint, never the key.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from fastapi import Request
from fastapi.responses import JSONResponse

from pr_agent.servers import dashboard as _dash

# ---------------------------------------------------------------------------
# LLM gateway connection (``/api/dashboard/llm``).
#
# ``api_base`` stays on the whitelisted settings path
# (``POST /api/dashboard/settings`` -> ``dashboard_overrides.toml``); this pair
# of endpoints exists because ``OPENAI.KEY`` is secret-shaped and can never
# travel through the overrides file. The key is written to the last-precedence
# secrets file ``pr_agent/settings_prod/.secrets.toml`` under ``[openai]``
# (``custom_merge_loader`` loads it after ``settings/.secrets.toml``, so it
# wins among file sources; the dynaconf env loader still beats both).
# Responses only ever expose ``api_key_set`` + a last-4 hint — never the key.
# ---------------------------------------------------------------------------

_LLM_SECRETS_REL = Path("pr_agent") / "settings_prod" / ".secrets.toml"
_LLM_KEY_MAX = 500
_LLM_BASE_MAX = 500
_OPENAI_SECTION_RE = re.compile(r"^\s*\[\s*openai\s*\]\s*(#.*)?$", re.IGNORECASE)
_TOML_SECTION_RE = re.compile(r"^\s*\[")
_OPENAI_KEY_LINE_RE = re.compile(r"^\s*key\s*=", re.IGNORECASE)


def _llm_secrets_path() -> Path:
    return _dash._REPO_ROOT / _LLM_SECRETS_REL


def _llm_key_env_override() -> str | None:
    """Return the env-provided OPENAI.KEY value, or None.

    ``envvar_prefix=False`` makes dynaconf's env loader map ``OPENAI__KEY``
    onto ``openai.key``; env vars outrank every file source.
    """
    for name, value in os.environ.items():
        if name.upper() == "OPENAI__KEY" and value:
            return value
    return None


def _read_secrets_openai_key(path: Path) -> str | None:
    """Return ``[openai].key`` from the secrets file, or None. Never raises."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return None
    section = data.get("openai")
    if not isinstance(section, dict):
        return None
    value = section.get("key")
    return value if isinstance(value, str) and value else None


def _secrets_text_with_key(text: str, api_key: str | None) -> str:
    """Return ``text`` with ``key`` set (str) or removed (None) under
    ``[openai]``, preserving every other section, key and comment line."""
    lines = text.splitlines()
    header_idx = next(
        (i for i, line in enumerate(lines) if _OPENAI_SECTION_RE.match(line)),
        None)
    if header_idx is None:
        out = list(lines)
        if out and out[-1].strip():
            out.append("")
        out.append("[openai]")
        if api_key is not None:
            out.append(f"key = {json.dumps(api_key, ensure_ascii=False)}")
        out.append("")
        return "\n".join(out) + "\n"
    end_idx = next(
        (i for i in range(header_idx + 1, len(lines))
         if _TOML_SECTION_RE.match(lines[i])),
        len(lines))
    key_idx = next(
        (i for i in range(header_idx + 1, end_idx)
         if _OPENAI_KEY_LINE_RE.match(lines[i])),
        None)
    if api_key is None:
        if key_idx is None:
            return text
        del lines[key_idx]
        return "\n".join(lines) + "\n"
    new_line = f"key = {json.dumps(api_key, ensure_ascii=False)}"
    if key_idx is not None:
        lines[key_idx] = new_line
    else:
        lines.insert(header_idx + 1, new_line)
    return "\n".join(lines) + "\n"


def _write_openai_key(path: Path, api_key: str | None) -> None:
    """Atomically write/remove ``[openai].key`` in the secrets TOML file.

    ``api_key=None`` removes the entry. The result is round-trip validated
    with ``tomllib`` before the atomic replace so a malformed edit can never
    reach disk.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except OSError as e:
        raise ValueError(f"cannot read secrets file: {e}") from e
    body = _secrets_text_with_key(text, api_key)
    if not text.strip():
        body = "# Managed by AI-Review dashboard.\n\n" + body
    tomllib.loads(body)  # raises TOMLDecodeError before anything is written
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _apply_llm_key_live(api_key: str | None) -> None:
    """Mirror the secrets-file key into the running Dynaconf settings.

    Skipped when an ``OPENAI__KEY`` env var is set: env outranks files, and a
    ``set()`` here would shadow the env value until restart. Best-effort —
    a failure only means the change applies on next process start.
    """
    if _llm_key_env_override() is not None:
        return
    try:
        from pr_agent.config_loader import get_settings
        s = get_settings(use_context=False)
        current = s.get("openai")
        merged = dict(current) if isinstance(current, dict) else {}
        if api_key is None:
            merged.pop("key", None)
        else:
            merged["key"] = api_key
        s.set("openai", merged)
    except Exception:
        pass


def _mask_url_userinfo(url):
    """Mask ``user:pass@`` in a URL; return non-strings/parse failures as-is."""
    if not isinstance(url, str) or not url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    netloc = parts.netloc or ""
    if "@" not in netloc:
        return url
    host_part = netloc.rsplit("@", 1)[-1]
    try:
        return urlunsplit((parts.scheme, "***@" + host_part,
                           parts.path, parts.query, parts.fragment))
    except ValueError:
        return url


def _validate_llm_api_base(raw):
    """Return ``(value, None)`` or ``(None, error)`` for an api_base input."""
    if not isinstance(raw, str):
        return None, "api_base must be a string"
    value = raw.strip()
    if len(value) > _LLM_BASE_MAX:
        return None, f"api_base must be at most {_LLM_BASE_MAX} characters"
    if not value:
        return "", None  # empty clears the dashboard override
    if any(ch.isspace() for ch in value):
        return None, "api_base must not contain whitespace"
    try:
        parts = urlsplit(value)
    except ValueError:
        return None, "api_base is not a valid URL"
    if parts.scheme.lower() not in ("http", "https"):
        return None, "api_base must be an http(s) URL"
    if not parts.netloc:
        return None, "api_base must include a host"
    if parts.username is not None or parts.password is not None \
            or "@" in parts.netloc:
        return None, "api_base must not contain credentials"
    return value, None


def _validate_llm_api_key(raw):
    """Return ``(value, None)`` or ``(None, error)`` for an api_key input."""
    if not isinstance(raw, str):
        return None, "api_key must be a string"
    value = raw.strip()
    if not value:
        return None, "api_key must be non-empty"
    if len(value) > _LLM_KEY_MAX:
        return None, f"api_key must be at most {_LLM_KEY_MAX} characters"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None, "api_key must not contain control characters"
    return value, None


def _llm_key_hint(key) -> str | None:
    """Last-4 hint for display; never exposes a short key in full."""
    if not isinstance(key, str) or not key:
        return None
    return "…" + key[-4:] if len(key) > 4 else "…"


def _llm_payload() -> dict:
    """Build the GET /llm payload. Never includes the raw key."""
    from pr_agent.config_loader import get_settings

    s = get_settings(use_context=False)
    try:
        api_base = s.get("OPENAI.API_BASE")
    except Exception:
        api_base = None
    try:
        eff_key = s.get("OPENAI.KEY")
    except Exception:
        eff_key = None
    if not isinstance(eff_key, str) or not eff_key:
        eff_key = None

    env_key = _llm_key_env_override()
    file_key = _read_secrets_openai_key(_llm_secrets_path())
    hint_source = env_key or file_key or eff_key

    if env_key is not None:
        source = "env"
    elif file_key is not None or eff_key is not None:
        # File-backed or provider-supplied (e.g. AWS secrets manager) key —
        # the secrets file is the dashboard's canonical store either way.
        source = "secrets"
    else:
        source = "unset"

    return {
        "api_base": _mask_url_userinfo(api_base),
        "api_key_set": bool(eff_key or env_key or file_key),
        "api_key_hint": _llm_key_hint(hint_source),
        "source": source,
        "time": time.time(),
    }


@_dash.router.get("/api/dashboard/llm")
async def llm_config_view():
    return JSONResponse(_llm_payload())


@_dash.router.post("/api/dashboard/llm")
async def llm_config_write(request: Request):
    """Update the LLM gateway connection.

    ``api_key`` (str) writes ``[openai].key`` to the secrets file;
    ``clear_api_key: true`` removes it; ``api_base`` (optional str) is routed
    through the existing ``dashboard_overrides.toml`` mechanism — the same
    file and live-merge path as ``POST /api/dashboard/settings``. The key is
    never echoed back; only ``api_key_set``/``api_key_hint`` are returned.
    """
    from pr_agent import config_utils
    from pr_agent.config_loader import get_settings

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "request body must be valid JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "request body must be a JSON object"},
                            status_code=400)

    has_base = "api_base" in body
    has_key = "api_key" in body
    clear_key = body.get("clear_api_key") is True
    if has_key and clear_key:
        return JSONResponse(
            {"error": "api_key and clear_api_key are mutually exclusive"},
            status_code=400)
    if not has_base and not has_key and not clear_key:
        return JSONResponse({"error": "nothing to update"}, status_code=400)

    api_base = None
    if has_base:
        api_base, reason = _validate_llm_api_base(body.get("api_base"))
        if reason is not None:
            return JSONResponse({"error": reason}, status_code=400)

    api_key = None
    if has_key:
        api_key, reason = _validate_llm_api_key(body.get("api_key"))
        if reason is not None:
            return JSONResponse({"error": reason}, status_code=400)

    s = get_settings(use_context=False)
    actions = []
    try:
        if has_key or clear_key:
            _write_openai_key(_llm_secrets_path(), api_key)
            _apply_llm_key_live(None if clear_key else api_key)
            actions.append("key=cleared" if clear_key else "key=rotated")
        if has_base:
            path = config_utils.overrides_path()
            overrides = config_utils.load_override_file(path)
            openai_sec = overrides.setdefault("openai", {})
            if api_base:
                openai_sec["api_base"] = api_base
            else:
                openai_sec.pop("api_base", None)
            config_utils.write_override_file(overrides, path)
            config_utils.merge_override_into_settings(s, overrides)
            actions.append(f"api_base={api_base or '<cleared>'}")
    except (OSError, ValueError, tomllib.TOMLDecodeError) as e:
        return JSONResponse({"error": f"failed to persist LLM config: {e}"},
                            status_code=500)

    try:
        from pr_agent.log import get_logger
        get_logger().info("llm config updated: " + ", ".join(actions))
    except Exception:
        pass

    payload = _llm_payload()
    payload["ok"] = True
    return JSONResponse(payload)
