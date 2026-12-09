# Hosting guide — VPS & Render.com

Research date: 2026-12-08. Scope: run `pr_agent.servers.github_app` (FastAPI + uvicorn/gunicorn) on a personal VPS (already works) and on Render.com.

## TL;DR

| | VPS (current) | Render |
|---|---|---|
| Deploy artifacts | `deploy/pr-agent.service` + `deploy/deploy.sh` (systemd + chroot + nginx) | `Dockerfile` + `render.yaml` (new, this PR) |
| Runtime cost | existing server | Starter $7/mo recommended (free tier spins down → kills in-flight reviews) |
| Persistence | local disk | Render persistent disk $0.25/GB, mount `/data` |
| LLM gateway | 9Router at `127.0.0.1:20128` | 9Router as 2nd Render service (private URL) **or** bypass to OpenRouter direct |
| Effort | done | ~1 day: secrets + disk + gateway decision |

## What the service needs at runtime

**Process**: `python -m pr_agent.servers.github_app` → uvicorn on `PR_AGENT_HOST`/`PORT` (defaults `0.0.0.0:3000`). Render injects `PORT`; the app reads it — no code change needed.

**Disk state** (all under `AI_REVIEW_REPO_MEMORY` + log path — both env-configurable):
- `repo_memory/` — review runs, circuit breaker, paused PRs, learnings, feedback, dashboard overrides, delta watermarks, eval jobs
- `pr-agent.log` + rotations — `AI_REVIEW_LOG_PATH`
- `evals/history/` — eval JSON (inside repo dir; ephemeral on PaaS is acceptable, or symlink under `/data`)

Losing these on restart = empty dashboard, lost learnings, re-learned circuit state. **Persistent disk is required for a real deployment.**

**External deps**:
- GitHub App credentials (`GITHUB.APP_ID`, `GITHUB.PRIVATE_KEY`, `GITHUB.WEBHOOK_SECRET` or `.secrets.toml`)
- LLM endpoint: `api_base` in secrets/config — today `http://127.0.0.1:20128/v1` (9Router). **Not hardcoded in code** — it's config. On Render either:
  - (a) deploy 9Router as a second private service and point `api_base` at its internal URL, or
  - (b) point LiteLLM/OpenRouter directly (simpler; loses 9Router's free-model routing/fallback chain).
- `git` binary — used by `existence_check` clone path; installed in Dockerfile.
- `libshino_native.so` — **prebuilt Linux x86-64 ELF is committed** (`pr_agent/algo/`); loads via ctypes with pure-Python fallback if missing/ wrong arch. No Rust toolchain needed at deploy time.

**Long-running work**: reviews execute as FastAPI `BackgroundTasks` after the webhook ACK — not bound by HTTP timeout, but bound by instance lifetime. Render paid instance never sleeps → safe. SSE endpoints (`/api/v1/logs/stream`, `/api/dashboard/events`) are supported by Render's proxy.

**Health check**: `GET /api/dashboard/overview` returns 200 with service vitals — used by `deploy/deploy.sh` today; configured as `healthCheckPath` in render.yaml.

## Render.com specifics (researched)

- **Runtime**: `runtime: docker` in `render.yaml` → builds repo-root `Dockerfile`. (Native Python would also work since the .so is prebuilt, but Docker gives parity with VPS + git binary control.)
- **Disk**: `disk:` block in render.yaml, `$0.25/GB/mo`, paid plans only, pins service to single instance (fine — reviews are already concurrency-capped at 3).
- **Timeouts**: HTTP responses up to 100 min; irrelevant since work is backgrounded.
- **Secrets**: env vars / env groups / secret files — never bake `.secrets.toml` into the image (`.dockerignore` excludes it).
- **Limits**: no UDP, no SMTP(25), inbound HTTP(S) only — none needed.
- **Free tier caveat**: spins down after 15 min idle → in-flight reviews die and webhooks queue until cold start (~30-60s). **Use Starter ($7/mo).**

## VPS (already working)

Current path stays untouched: `deploy/deploy.sh` + `deploy/pr-agent.service` + nginx on the chroot. The new `deploy/docker-compose.yml` is an optional parity path (same image as Render) — not required.

## Deploy checklist

### Render
1. Push branch → Render Dashboard → New → Blueprint → point at repo (reads `render.yaml`).
2. Set secrets as env vars (or attach `.secrets.toml` via secret file mounted into the container — simplest: keep using env var equivalents the config loader already supports).
3. Decide LLM path: 9Router private service vs direct OpenRouter.
4. Disk auto-provisions via blueprint; verify `AI_REVIEW_REPO_MEMORY=/data/repo_memory` resolves.
5. Point GitHub App webhook to `https://<service>.onrender.com/api/v1/github_webhooks`.

### VPS (docker path, optional)
```bash
docker compose -f deploy/docker-compose.yml up -d --build
# or keep existing systemd flow — unchanged
```

## Known gaps / non-goals

- `evals/runner.py` inside the container can run (`--no-llm` fine; real eval needs the LLM endpoint reachable — works if api_base points somewhere reachable).
- Log rotation daemon works but Render also captures stdout — both can coexist; set `AI_REVIEW_LOG_PATH=/data/pr-agent.log` to keep the file-based dashboard Stream tab working.
- Multi-instance scaling is NOT supported with the disk mount (Render restriction) — acceptable: single-tenant app, `max_concurrent_reviews=3`.

## Dashboard static assets (nginx)

`/dashboard` is served by FastAPI `StaticFiles` with no compression or cache
headers. If the dashboard sits behind nginx, add a location block to gzip the
JS/CSS and cache immutable-ish assets (the SPA is not fingerprinted, so keep
HTML no-cache and use short cache + `must-revalidate` for the rest):

```nginx
location /dashboard/ {
    proxy_pass http://127.0.0.1:3000;
    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;
    gzip_min_length 1024;
    location ~* \.(js|css|svg|woff2?)$ {
        proxy_pass http://127.0.0.1:3000;
        add_header Cache-Control "public, max-age=300, must-revalidate";
    }
    location = /dashboard/ {
        proxy_pass http://127.0.0.1:3000;
        add_header Cache-Control "no-cache";
    }
}
```

API responses under `/api/dashboard/` are already TTL-cached server-side;
do not add long browser caching there.
