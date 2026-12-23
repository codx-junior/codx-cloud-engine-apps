#!/bin/sh
# Ticket worker engine app: Docker + the prebuilt ticket-worker image. The
# platform injects the worker token, its URL and the customer's AI gateway.
set -e

apt-get update
apt-get install -y docker.io curl ca-certificates
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done

WORKER_TOKEN="${TICKET_WORKER_TOKEN:-}"
WORKER_URL="${TICKET_WORKER_URL:-}"
if [ -z "$WORKER_TOKEN" ] || [ -z "$WORKER_URL" ]; then
  echo "[cj-ticket] TICKET_WORKER_TOKEN and TICKET_WORKER_URL are required" >&2
  exit 1
fi

TICKET_IMAGE="${TICKET_WORKER_IMAGE:-ghcr.io/codx-junior/ticket-worker:latest}"
mkdir -p /var/lib/ticket-worker/workspace /var/lib/ticket-worker/dsh-home

docker rm -f cj-ticket-worker >/dev/null 2>&1 || true
docker run -d --name cj-ticket-worker --restart unless-stopped \
  -p 80:8790 \
  -v /var/lib/ticket-worker/workspace:/var/lib/ticket-worker/workspace \
  -v /var/lib/ticket-worker/dsh-home:/var/lib/ticket-worker/dsh-home \
  -e TICKET_WORKER_TOKEN="$WORKER_TOKEN" \
  -e TICKET_WORKER_URL="$WORKER_URL" \
  -e CODX_JUNIOR_AI_URL="${CODX_JUNIOR_AI_URL:-}" \
  -e CODX_JUNIOR_AI_KEY="${CODX_JUNIOR_AI_KEY:-}" \
  -e CODX_JUNIOR_AI_MODEL="${CODX_JUNIOR_AI_MODEL:-}" \
  -e TICKET_WORKER_POLL_MS="${TICKET_WORKER_POLL_MS:-5000}" \
  "$TICKET_IMAGE"

for _ in $(seq 1 120); do
  if curl -fsS http://127.0.0.1/health >/dev/null 2>&1; then break; fi
  sleep 2
done

cat > "$USAGE_FILE" <<USAGE
URL: https://$CJ_HOSTNAME/
Access: API only (worker token required)
Worker: polls $WORKER_URL with the platform-issued token
Workspace: /var/lib/ticket-worker/workspace
USAGE
