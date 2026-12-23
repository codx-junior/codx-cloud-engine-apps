apt-get update
apt-get install -y docker.io curl ca-certificates
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done

WORKER_TOKEN="${BROWSER_WORKER_TOKEN:-}"
if [ -z "$WORKER_TOKEN" ]; then
  echo "[cj-browser] BROWSER_WORKER_TOKEN is required" >&2
  exit 1
fi

BROWSER_IMAGE="${BROWSER_WORKER_IMAGE:-ghcr.io/codx-junior/browser-worker:latest}"
docker rm -f cj-browser-worker >/dev/null 2>&1 || true
docker run -d --name cj-browser-worker --restart unless-stopped \
  -p 80:8788 \
  -e BROWSER_WORKER_TOKEN="$WORKER_TOKEN" \
  -e BROWSER_CHROME_PATH=/usr/bin/chromium \
  "$BROWSER_IMAGE"

for _ in $(seq 1 120); do
  if curl -fsS http://127.0.0.1/health >/dev/null 2>&1; then break; fi
  sleep 2
done

cat > "$USAGE_FILE" <<USAGE
URL: https://$CJ_HOSTNAME/
Access: API only (token required)
USAGE
