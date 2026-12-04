#!/usr/bin/env bash
# Deploy AI-Review to the production chroot service.
#
# The service runs inside `chroot /opt/devbox` via systemd
# (deploy/pr-agent.service, Restart=always). systemctl is unavailable inside
# the chroot, so the reliable restart is: SIGTERM the listener on :3000 and
# let the supervisor respawn it — the same mechanism observed in production.
#
# SIGTERM is graceful: uvicorn stops accepting but in-flight reviews keep
# running until they finish (observed: multi-minute LLM reviews). We wait for
# the old pid to exit (DRAIN_TIMEOUT) before expecting the respawned listener.
#
# Usage (on the host, repo checkout at /opt/AI-Review):
#   deploy/deploy.sh            # pull latest main + restart + health check
#   deploy/deploy.sh --no-pull  # restart only
set -euo pipefail

REPO_DIR="${AI_REVIEW_DIR:-/opt/AI-Review}"
PORT="${PORT:-3000}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-60}"
DRAIN_TIMEOUT="${DRAIN_TIMEOUT:-600}"

cd "$REPO_DIR"

if [ "${1:-}" != "--no-pull" ]; then
  git fetch origin main
  git checkout main
  git pull --ff-only origin main
fi

pid="$(ss -tlnp 2>/dev/null | grep ":${PORT} " | grep -oP 'pid=\K[0-9]+' | head -1 || true)"
if [ -n "$pid" ]; then
  echo "SIGTERM pid $pid on :$PORT (drain up to ${DRAIN_TIMEOUT}s)"
  kill "$pid" || true
  waited=0
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt "$DRAIN_TIMEOUT" ]; do
    sleep 5; waited=$((waited + 5))
  done
  if kill -0 "$pid" 2>/dev/null; then
    echo "old pid still alive after ${DRAIN_TIMEOUT}s — SIGKILL" >&2
    kill -9 "$pid" || true
  fi
fi

# Wait for the respawned process to bind and answer.
deadline=$((SECONDS + HEALTH_TIMEOUT))
while [ $SECONDS -lt $deadline ]; do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://localhost:${PORT}/api/dashboard/overview" 2>/dev/null || true)"
  if [ "$code" = "200" ]; then
    echo "deploy OK — :$PORT responding (dashboard API verified)"
    exit 0
  fi
  sleep 2
done

echo "deploy FAILED — :$PORT did not come back within ${HEALTH_TIMEOUT}s" >&2
exit 1
