#!/usr/bin/env bash
# Deploy AI-Review to the production chroot service.
#
# The service runs inside `chroot /opt/devbox` via systemd
# (deploy/pr-agent.service, Restart=always). systemctl is unavailable inside
# the chroot, so the reliable restart is: kill the listener on :3000 and let
# the supervisor respawn it — the same mechanism observed in production.
#
# Usage (on the host, repo checkout at /opt/AI-Review):
#   deploy/deploy.sh            # pull latest main + restart + health check
#   deploy/deploy.sh --no-pull  # restart only
set -euo pipefail

REPO_DIR="${AI_REVIEW_DIR:-/opt/AI-Review}"
PORT="${PORT:-3000}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-60}"

cd "$REPO_DIR"

if [ "${1:-}" != "--no-pull" ]; then
  git fetch origin main
  git checkout main
  git pull --ff-only origin main
fi

# Kill the current listener; supervisor respawns within seconds.
pid="$(ss -tlnp 2>/dev/null | grep ":${PORT} " | grep -oP 'pid=\K[0-9]+' | head -1 || true)"
if [ -n "$pid" ]; then
  echo "stopping pid $pid on :$PORT"
  kill "$pid" || true
  for _ in $(seq 1 15); do
    sleep 1
    ss -tln | grep -q ":${PORT} " || break
  done
fi

# Wait for the respawned process to bind and answer.
deadline=$((SECONDS + HEALTH_TIMEOUT))
while [ $SECONDS -lt $deadline ]; do
  if curl -sf -o /dev/null --max-time 5 "http://localhost:${PORT}/" 2>/dev/null \
     || curl -s -o /dev/null -w '%{http_code}' --max-time 5 "http://localhost:${PORT}/" | grep -qE '200|404|405'; then
    echo "deploy OK — :$PORT responding"
    exit 0
  fi
  sleep 2
done

echo "deploy FAILED — :$PORT did not come back within ${HEALTH_TIMEOUT}s" >&2
exit 1
