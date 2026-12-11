"""Dashboard JSON API + static SPA mount for the AI-Review ops UI.

Serves the vanilla-JS app under ``/dashboard`` and read-only JSON endpoints
under ``/api/dashboard/``. All endpoints are localhost-facing like ``/panel``;
nginx only proxies ``/api/v1/`` and ``/retrigger``, so this stays off the
public webhook surface.

This module is the aggregation point: it binds the shared state defined in
``dashboard_common`` into its own namespace, registers the sibling modules'
routes on ``dashboard.router``, and re-exports every helper those modules and
the tests reference. Sibling modules read state through ``dashboard.<name>``
at call time, which is what keeps ``monkeypatch.setattr(dashboard, ...)``
effective.
"""

from __future__ import annotations

import subprocess  # noqa: F401  (tests patch dashboard.subprocess.Popen)

from fastapi import APIRouter

router = APIRouter()

# State bindings. The definitions live in ``dashboard_common``; binding them
# here makes ``dashboard.<name>`` the single lookup point that the sibling
# modules and tests use.
from pr_agent.servers.dashboard_common import (  # noqa: E402,F401  (state re-exports)
    _ACTIVITY_LIMIT,
    _ACTIVITY_TAIL_BYTES,
    _ANALYTICS_TTL_S,
    _DASH_TTL,
    _FILE_CACHE,
    _LOG_CANDIDATES,
    _REPO_ROOT,
    _STARTED_AT,
    _TTL_CACHE,
    _TTL_CACHE_MAX,
    _file_cached,
    _log_path,
    _read_json,
    _ttl_get,
    _ttl_set,
)


# ---------------------------------------------------------------------------
# Eval/scan job stores. Owned here (single process) so the routes in the
# sibling modules and the tests share one object.
# ---------------------------------------------------------------------------

_EVAL_JOBS: dict[str, dict] = {}
_EVAL_MAX_CONCURRENT = 3
_EVAL_MAX_TRACKED = 50
_SCAN_CACHE = {"ts": 0.0, "payload": None}


# ---------------------------------------------------------------------------
# Route registration. Importing each sibling module runs its
# ``@dashboard.router.<method>`` decorators, so the aggregated API surface and
# route names stay identical. Import order is irrelevant to behaviour.
# ---------------------------------------------------------------------------

from pr_agent.servers import (  # noqa: E402,F401  (route registration)
    dashboard_activity,
    dashboard_analytics,
    dashboard_core,
    dashboard_eval,
    dashboard_llm,
    dashboard_memory,
    dashboard_runs,
    dashboard_scan,
    dashboard_settings,
)

# ---------------------------------------------------------------------------
# Re-exports. Everything below is referenced as ``dashboard.<name>`` by either
# a sibling module (resolved lazily through ``_dash``) or the tests. Rebinding
# any of these on this module is honoured by all callers.
# ---------------------------------------------------------------------------

from pr_agent.servers.dashboard_activity import (  # noqa: E402,F401
    _parse_log_events_tail,
)
from pr_agent.servers.dashboard_memory import (  # noqa: E402,F401
    _MEMORY_MAX_REPOS,
)
from pr_agent.servers.dashboard_runs import (  # noqa: E402,F401
    _RUN_TOKEN_FIELDS,
    _RUNS_TAIL_BYTES,
    _PR_DETAIL_PATCH_BUDGET,
    _cap_file_patches,
    _fetch_pr_detail,
    _github_client,
    _normalize_run,
    _read_review_runs,
    _tail_lines,
)
from pr_agent.servers.dashboard_scan import (  # noqa: E402,F401
    _parse_wiki_markdown,
    _wiki_llm_pages,
)
from pr_agent.servers.dashboard_settings import (  # noqa: E402,F401
    _SETTINGS_GROUPS,
    _coerce_setting_value,
)
