"""Dashboard settings view + write-path (whitelisted, non-secret keys).

Routes register on the root ``dashboard.router`` (lazy ``_dash`` import) so the
aggregated API surface is unchanged.
"""

from __future__ import annotations

import time

from fastapi import Request
from fastapi.responses import JSONResponse

from pr_agent.servers import dashboard as _dash

# Whitelisted, non-secret settings surfaced on the Settings tab. Anything not
# listed here — openai.key, github.webhook_secret, github.user_token,
# github.private_key, and every other *_key/*_token/*_secret — is never read
# into the response. Values come from the merged Dynaconf settings, so
# .secrets.toml overrides are reflected but secrets themselves stay out.
_SETTINGS_GROUPS = [
    ("model", "CONFIG", [
        "model", "fallback_models", "model_weak", "ai_timeout",
        "http_request_timeout", "num_retries", "retry_same_model_on_timeout",
        "retry_same_model_on_length", "response_language", "log_level",
        "max_output_tokens", "custom_model_max_tokens",
        "publish_output", "publish_output_progress",
    ]),
    ("github", "GITHUB", [
        "deployment_type", "app_id", "installation_id",
    ]),
    ("openai", "OPENAI", [
        # api_base only — the API key itself is never exposed.
        "api_base",
    ]),
    ("review", "PR_REVIEWER", [
        "enable_large_pr_chunking", "max_number_of_calls",
        "semantic_chunking", "chunk_prior_findings_summary",
        "business_logic_pass_enabled", "business_logic_pass_model",
        "business_logic_pass_timeout_seconds",
        "business_logic_pass_repo_context_max_chars",
        "business_logic_pass_max_chunks",
        "finding_verification_enabled", "finding_verification_batch_size",
        "finding_verification_timeout_seconds",
        "finding_verification_total_timeout_seconds",
        "learnings_enabled", "learnings_max_chars",
        "inline_key_issues", "persistent_inline_comments",
        "num_max_findings", "enable_review_skip", "final_update_message",
        "enable_intro_text", "enable_help_text", "enable_review_coverage_footer",
        "require_risk_assessment", "require_merge_recommendation",
        "require_failure_modes", "review_dimensions_enabled",
    ]),
    ("skills", "SKILLS", [
        "enabled", "paths", "max_skills_tokens",
    ]),
]


def _safe_setting_value(v):
    """Return a JSON-safe scalar/list, redacting anything that looks secret."""
    if isinstance(v, str):
        if (len(v) > 300 or "PRIVATE KEY" in v or "BEGIN " in v
                or "SECRET" in v or "PASSWORD" in v or "API_KEY" in v):
            return "<redacted>"
        return v
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, tuple)):
        return [_safe_setting_value(x) for x in v[:50]]
    if isinstance(v, dict):
        from pr_agent.config_utils import is_secret_field_name
        return {str(k): ("<redacted>" if is_secret_field_name(k)
                         else _safe_setting_value(x))
                for k, x in list(v.items())[:50]}
    return str(v)[:300]


@_dash.router.get("/api/dashboard/settings")
async def settings_view():
    from pr_agent.config_loader import get_settings

    s = get_settings(use_context=False)
    try:
        from pr_agent import config_utils
        overrides = config_utils.load_override_file(config_utils.overrides_path())
    except Exception:
        overrides = {}
    groups = []
    for section, prefix, keys in _SETTINGS_GROUPS:
        fields = []
        section_overrides = overrides.get(prefix.lower()) or {}
        for key in keys:
            try:
                value = s.get(f"{prefix}.{key.upper()}")
            except Exception:
                value = None
            fields.append({
                "key": key,
                "value": _safe_setting_value(value),
                "overridden": key in section_overrides,
            })
        groups.append({"section": section, "fields": fields})
    return JSONResponse({"groups": groups, "time": time.time()})


# ---------------------------------------------------------------------------
# Settings write-path (P0-10).
#
# ``POST /api/dashboard/settings`` persists whitelisted, non-secret keys to
# ``repo_memory/dashboard_overrides.toml`` — a last-precedence layer that
# ``pr_agent.config_loader.apply_dashboard_overrides`` merges into Dynaconf
# at startup and the endpoint re-applies live via
# ``config_utils.merge_override_into_settings``. Because each request cycle
# deep-copies ``global_settings`` into the starlette context, writes take
# effect for NEW requests immediately; in-flight requests and module-level
# constants captured at import time (e.g. ``github_app._WEBHOOK_DELIVERY_TTL``)
# keep their old values until restart.
# ---------------------------------------------------------------------------

# Whitelist lookup: lowercase key -> (dynaconf prefix, canonical key, section).
_SETTINGS_KEY_MAP = {
    key.lower(): (prefix, key)
    for _label, prefix, keys in _SETTINGS_GROUPS
    for key in keys
}

_SETTING_TYPE_NAMES = {
    bool: "boolean",
    int: "number",
    float: "number",
    str: "string",
    list: "list",
    tuple: "list",
    dict: "object",
}

# Human-readable display names for every whitelisted key. Display-only — the
# raw ``key`` remains the config path and is still shown as secondary text.
_SETTING_LABELS = {
    # model (CONFIG)
    "model": "Primary model",
    "fallback_models": "Fallback models",
    "model_weak": "Weak model",
    "ai_timeout": "LLM timeout (s)",
    "http_request_timeout": "HTTP request timeout (s)",
    "num_retries": "Retries per LLM call",
    "retry_same_model_on_timeout": "Retry same model on timeout",
    "retry_same_model_on_length": "Retry same model on length",
    "response_language": "Response language",
    "log_level": "Log level",
    "max_output_tokens": "Max output tokens",
    "custom_model_max_tokens": "Custom model max tokens",
    "publish_output": "Publish output",
    "publish_output_progress": "Publish output progress",
    # github (GITHUB)
    "deployment_type": "Deployment type",
    "app_id": "GitHub App ID",
    "installation_id": "GitHub App installation ID",
    # openai (OPENAI)
    "api_base": "API base URL",
    # review (PR_REVIEWER)
    "enable_large_pr_chunking": "Large PR chunking",
    "max_number_of_calls": "Max LLM calls per review",
    "semantic_chunking": "Semantic chunking",
    "chunk_prior_findings_summary": "Prior-findings summary per chunk",
    "business_logic_pass_enabled": "Business-logic review pass",
    "business_logic_pass_model": "Business-logic pass model",
    "business_logic_pass_timeout_seconds": "Business-logic pass timeout (s)",
    "business_logic_pass_repo_context_max_chars": "Business-logic pass repo context (chars)",
    "business_logic_pass_max_chunks": "Business-logic pass max chunks",
    "finding_verification_enabled": "Finding verification",
    "finding_verification_batch_size": "Verification batch size",
    "finding_verification_timeout_seconds": "Verification timeout (s)",
    "finding_verification_total_timeout_seconds": "Verification total timeout (s)",
    "learnings_enabled": "Repo learnings",
    "learnings_max_chars": "Learnings max chars",
    "inline_key_issues": "Inline key issues",
    "persistent_inline_comments": "Persistent inline comments",
    "num_max_findings": "Max findings per review",
    "enable_review_skip": "Skip review when no changes",
    "final_update_message": "Final update message",
    "enable_intro_text": "Intro text",
    "enable_help_text": "Help text",
    "enable_review_coverage_footer": "Review coverage footer",
    "require_risk_assessment": "Require risk assessment",
    "require_merge_recommendation": "Require merge recommendation",
    "require_failure_modes": "Require failure modes",
    "review_dimensions_enabled": "Review dimensions",
    # skills (SKILLS)
    "enabled": "Skills enabled",
    "paths": "Skill paths",
    "max_skills_tokens": "Max skills tokens",
}


def _setting_label(key: str) -> str:
    """Display label for a whitelisted key; falls back to a humanized key."""
    label = _SETTING_LABELS.get(key)
    if label:
        return label
    humanized = " ".join(w.capitalize() for w in key.split("_") if w)
    return humanized or key


# Short hints for keys whose expected shape is not obvious from the name.
_SETTING_HINTS = {
    "model": "Primary model identifier sent to the LLM gateway.",
    "fallback_models": "Ordered fallback model list on primary failure.",
    "ai_timeout": "Per-call LLM timeout in seconds.",
    "num_retries": "Retries per LLM call before failing over.",
    "response_language": "Language for review output (e.g. en, ja, vi).",
    "log_level": "Log verbosity: DEBUG/INFO/WARNING/ERROR/CRITICAL.",
    "publish_output": "Where review output is published.",
    "deployment_type": "GitHub deployment flavor (e.g. app, user).",
    "api_base": "OpenAI-compatible API base URL (key is never exposed).",
    "enable_large_pr_chunking": "Split oversized PR diffs into chunks.",
    "max_number_of_calls": "Max LLM calls allowed for one review.",
    "semantic_chunking": "Group diff hunks semantically before review.",
    "business_logic_pass_enabled": "Run the extra business-logic review pass.",
    "finding_verification_enabled": "Verify findings against repo evidence.",
    "learnings_enabled": "Persist per-repo learnings across reviews.",
    "num_max_findings": "Cap on published findings per review.",
    "enabled": "Master switch for the skills subsystem.",
}


def _setting_value_type(v) -> str:
    if v is None:
        return "unknown"
    for py_type, name in _SETTING_TYPE_NAMES.items():
        if isinstance(v, py_type):
            return name
    return "string"


_SCALAR_TYPES = (str, int, float, bool)


def _coerce_setting_value(key: str, raw, expected_type: str):
    """Coerce ``raw`` to the schema type of ``key``.

    Returns ``(value, None)`` on success or ``(None, reason)`` on failure.
    """
    if expected_type == "boolean":
        if isinstance(raw, bool):
            return raw, None
        if isinstance(raw, str):
            lowered = raw.strip().lower()
            if lowered in ("true", "1", "yes", "on"):
                return True, None
            if lowered in ("false", "0", "no", "off"):
                return False, None
        if isinstance(raw, (int, float)) and raw in (0, 1):
            return bool(raw), None
        return None, "expected a boolean"
    if expected_type == "number":
        if isinstance(raw, bool):
            return None, "expected a number"
        if isinstance(raw, (int, float)):
            return raw, None
        if isinstance(raw, str):
            text = raw.strip()
            try:
                return int(text), None
            except ValueError:
                pass
            try:
                return float(text), None
            except ValueError:
                pass
        return None, "expected a number"
    if expected_type == "string":
        if isinstance(raw, str):
            return raw, None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return str(raw), None
        return None, "expected a string"
    if expected_type == "list":
        if isinstance(raw, (list, tuple)):
            items = list(raw)
            if all(isinstance(v, _SCALAR_TYPES) for v in items):
                return items, None
            return None, "list items must be scalars"
        if isinstance(raw, str):
            return [p.strip() for p in raw.split(",") if p.strip()], None
        return None, "expected a list"
    # "unknown"/"object": accept JSON scalars and flat scalar lists as-is.
    if isinstance(raw, _SCALAR_TYPES):
        return raw, None
    if (isinstance(raw, list)
            and all(isinstance(v, _SCALAR_TYPES) for v in raw)):
        return raw, None
    return None, f"type '{expected_type}' is not writable"


@_dash.router.get("/api/dashboard/settings/schema")
async def settings_schema():
    """Expose the writable-key whitelist with types/hints for the editor."""
    values = {}
    try:
        from pr_agent.config_loader import get_settings
        s = get_settings(use_context=False)
        for _section, prefix, keys in _SETTINGS_GROUPS:
            for key in keys:
                try:
                    values[key] = s.get(f"{prefix}.{key.upper()}")
                except Exception:
                    values[key] = None
    except Exception:
        pass

    groups = []
    for section, _prefix, keys in _SETTINGS_GROUPS:
        fields = [{
            "key": key,
            "label": _setting_label(key),
            "type": _setting_value_type(values.get(key)),
            "hint": _SETTING_HINTS.get(key, ""),
            "writable": True,
        } for key in keys]
        groups.append({"section": section, "fields": fields})
    return JSONResponse({
        "groups": groups,
        "writable": True,
        "override_file": "repo_memory/dashboard_overrides.toml",
        "time": time.time(),
    })


@_dash.router.post("/api/dashboard/settings")
async def settings_write(request: Request):
    """Persist whitelisted settings to dashboard_overrides.toml and apply live.

    Accepts ``{"key": value, ...}`` or ``{"settings": {"key": value, ...}}``.
    Only keys in ``_SETTINGS_GROUPS`` are writable; secret-shaped names are
    rejected even if they somehow appear in the whitelist (defense in depth —
    ``config_utils.is_secret_field_name`` is the same check the loader merge
    applies). Writes are atomic with 0600 permissions.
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

    if "settings" in body:
        if not isinstance(body["settings"], dict):
            return JSONResponse({"error": "'settings' must be an object"},
                                status_code=400)
        payload = body["settings"]
    else:
        payload = body
    if not payload:
        return JSONResponse({"error": "no settings supplied"}, status_code=400)

    s = get_settings(use_context=False)
    unknown, rejected, coerced = [], [], {}
    for raw_key, raw_value in payload.items():
        if not isinstance(raw_key, str):
            unknown.append(str(raw_key))
            continue
        entry = _SETTINGS_KEY_MAP.get(raw_key.strip().lower())
        if entry is None:
            unknown.append(raw_key)
            continue
        prefix, canonical = entry
        field_name = canonical.lower()
        if config_utils.is_secret_field_name(field_name):
            rejected.append(raw_key)
            continue
        try:
            current = s.get(f"{prefix}.{canonical.upper()}")
        except Exception:
            current = None
        expected = _setting_value_type(current)
        value, reason = _coerce_setting_value(canonical, raw_value, expected)
        if reason is not None:
            return JSONResponse(
                {"error": f"invalid value for '{canonical}': {reason}"},
                status_code=400)
        section = prefix.lower()
        coerced.setdefault(section, {})[field_name] = value

    if unknown or rejected:
        return JSONResponse({
            "error": "rejected settings",
            "unknown_keys": unknown,
            "secret_keys": rejected,
        }, status_code=400)

    try:
        path = config_utils.overrides_path()
        existing = config_utils.load_override_file(path)
        for section, fields in coerced.items():
            existing.setdefault(section, {}).update(fields)
        written = config_utils.write_override_file(existing, path)
        # Live-apply to the running config: new request cycles deep-copy
        # global_settings, so this takes effect without a restart.
        config_utils.merge_override_into_settings(s, existing)
    except OSError as e:
        return JSONResponse({"error": f"failed to persist overrides: {e}"},
                            status_code=500)

    applied = {k: v for fields in coerced.values() for k, v in fields.items()}
    return JSONResponse({
        "applied": applied,
        "override_file": str(written),
        "hot_reload": ("applies to new requests immediately; in-flight "
                       "requests and import-time cached constants need restart"),
        "time": time.time(),
    })
