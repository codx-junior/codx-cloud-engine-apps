# Website (Vite + Python): a Vite development server and a FastAPI/Uvicorn API
# behind an nginx ingress, on one private Docker network. Only the ingress
# publishes port 80. The two mapped folders are source-only and read-only in
# the containers; runtime dependencies live in the generated app images.

apt-get update
apt-get install -y docker.io curl ca-certificates
if ! docker compose version >/dev/null 2>&1; then
  apt-get install -y docker-compose-v2 || apt-get install -y docker-compose-plugin || true
fi
if ! docker compose version >/dev/null 2>&1; then
  apt-get install -y docker-compose || true
fi
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker info >/dev/null 2>&1

if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  echo "Docker Compose is not available" >&2
  exit 1
fi
COMPOSE_LINE="${COMPOSE[*]}"

ROOT=/opt/cj-website
CLIENT=$ROOT/client
API=$ROOT/api
STACK=$ROOT/stack
mkdir -p "$CLIENT" "$API" "$STACK"

# Seed the built-in Hello World site only when a mapped folder is empty. Chat
# writes the normal starter through the volume API when it manages the site.
if [ -z "$(ls -A "$CLIENT" 2>/dev/null)" ]; then
  mkdir -p "$CLIENT/src"
  cat > "$CLIENT/index.html" <<'HTML'
<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Website</title>
  </head>
  <body>
    <main id="app">
      <h1>Hello from Python</h1>
      <p id="status">Loading…</p>
    </main>
    <script type="module" src="/src/main.js"></script>
  </body>
</html>
HTML
  cat > "$CLIENT/src/main.js" <<'JS'
const status = document.querySelector('#status')

async function load() {
  try {
    const response = await fetch('/api/hello')
    if (!response.ok) throw new Error(`API returned ${response.status}`)
    const data = await response.json()
    status.textContent = data.message || 'Hello from Python'
  } catch (error) {
    status.textContent = `API unavailable: ${error.message}`
  }
}

load()
JS
fi

if [ -z "$(ls -A "$API" 2>/dev/null)" ]; then
  cat > "$API/app.py" <<'PY'
from fastapi import FastAPI

app = FastAPI(title="Website API")


@app.get("/api/hello")
def hello() -> dict[str, str]:
    return {"message": "Hello from Python"}
PY
fi

# Runtime dependencies are owned by the app images and stay outside the mapped
# source folders: /opt/cj-website/node_modules and /opt/cj-website/venv.
cat > "$STACK/package.json" <<'JSON'
{
  "name": "cj-website-client",
  "private": true,
  "version": "1.0.0",
  "type": "module",
  "devDependencies": {
    "vite": "7.3.8"
  }
}
JSON

cat > "$STACK/vite.config.mjs" <<'JS'
import { defineConfig } from 'vite'

const host = process.env.CJ_HOSTNAME || 'localhost'
const protocol = process.env.CJ_WEBSITE_HMR_PROTOCOL || 'wss'
const clientPort = Number(process.env.CJ_WEBSITE_HMR_PORT || 443)

export default defineConfig({
  root: '/opt/cj-website/client',
  cacheDir: '/opt/cj-website/vite-cache',
  publicDir: '/opt/cj-website/client/public',
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    watch: {
      usePolling: true,
      interval: 1000,
    },
    allowedHosts: [host],
    hmr: {
      protocol,
      host,
      clientPort: Number.isInteger(clientPort) ? clientPort : 443,
    },
    fs: {
      strict: true,
      allow: [
        '/opt/cj-website/client',
        '/opt/cj-website/node_modules',
        '/opt/cj-website/vite-cache',
      ],
    },
  },
})
JS

cat > "$STACK/requirements.txt" <<'REQ'
fastapi==0.115.12
uvicorn[standard]==0.34.2
REQ

cat > "$STACK/nginx.conf" <<'NGINX'
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

map $http_x_forwarded_proto $forwarded_proto {
    default $http_x_forwarded_proto;
    ''      $scheme;
}

server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;

    client_max_body_size 25m;

    # Same-origin API: the browser calls /api/... and no CORS is needed.
    location /api/ {
        proxy_pass http://api:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $forwarded_proto;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 1h;
        proxy_buffering off;
    }

    # Vite development server, including its HMR WebSocket.
    location / {
        proxy_pass http://client:5173;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $forwarded_proto;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 1h;
        proxy_buffering off;
    }
}
NGINX

cat > "$STACK/Dockerfile.ingress" <<'DOCKER'
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
DOCKER

cat > "$STACK/Dockerfile.client" <<'DOCKER'
FROM node:22-bookworm-slim
ENV NODE_ENV=development
WORKDIR /opt/cj-website
COPY package.json vite.config.mjs ./
RUN npm install --no-audit --no-fund
EXPOSE 5173
CMD ["/opt/cj-website/node_modules/.bin/vite", "--config", "/opt/cj-website/vite.config.mjs"]
DOCKER

cat > "$STACK/Dockerfile.api" <<'DOCKER'
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /opt/cj-website
COPY requirements.txt ./
RUN python3 -m venv /opt/cj-website/venv \
 && /opt/cj-website/venv/bin/pip install --no-cache-dir -r requirements.txt
EXPOSE 8000
CMD ["/opt/cj-website/venv/bin/uvicorn", "app:app", "--app-dir", "/opt/cj-website/api", "--host", "0.0.0.0", "--port", "8000", "--reload", "--reload-dir", "/opt/cj-website/api"]
DOCKER

cat > "$STACK/compose.yaml" <<'COMPOSE'
name: cj-website

services:
  ingress:
    build:
      context: .
      dockerfile: Dockerfile.ingress
    image: cj-website-ingress:latest
    container_name: cj-website-ingress
    restart: unless-stopped
    depends_on:
      client:
        condition: service_started
      api:
        condition: service_started
    ports:
      - "80:80"
    networks:
      - website

  client:
    build:
      context: .
      dockerfile: Dockerfile.client
    image: cj-website-client:latest
    container_name: cj-website-client
    restart: unless-stopped
    environment:
      CJ_HOSTNAME: ${CJ_HOSTNAME:-localhost}
      CJ_WEBSITE_HMR_PROTOCOL: ${CJ_WEBSITE_HMR_PROTOCOL:-wss}
      CJ_WEBSITE_HMR_PORT: ${CJ_WEBSITE_HMR_PORT:-443}
    volumes:
      - /opt/cj-website/client:/opt/cj-website/client:ro
    networks:
      - website

  api:
    build:
      context: .
      dockerfile: Dockerfile.api
    image: cj-website-api:latest
    container_name: cj-website-api
    restart: unless-stopped
    environment:
      CJ_HOSTNAME: ${CJ_HOSTNAME:-localhost}
      PYTHONDONTWRITEBYTECODE: "1"
      PYTHONUNBUFFERED: "1"
      WATCHFILES_FORCE_POLLING: "true"
    volumes:
      - /opt/cj-website/api:/opt/cj-website/api:ro
    networks:
      - website

networks:
  website:
    name: cj-website
COMPOSE

printf 'CJ_HOSTNAME=%s\nCJ_WEBSITE_HMR_PROTOCOL=wss\nCJ_WEBSITE_HMR_PORT=443\n' "$CJ_HOSTNAME" > "$STACK/.env"

cat > "$STACK/start.sh" <<START
#!/bin/bash
set -euo pipefail
cd "$STACK"
exec $COMPOSE_LINE up -d --remove-orphans
START
cat > "$STACK/stop.sh" <<STOP
#!/bin/bash
set -euo pipefail
cd "$STACK"
exec $COMPOSE_LINE down
STOP
chmod 755 "$STACK/start.sh" "$STACK/stop.sh"

cat > "$STACK/smoke-test.sh" <<'SMOKE'
#!/bin/bash
# Acceptance test for the public site shape and the Vite HMR WebSocket.
# Usage: smoke-test.sh [base-url] [public-hostname]
#   SKIP_API=1 or SKIP_FRONTEND=1 skip the seed-page checks.
set -euo pipefail

STACK=/opt/cj-website/stack
if [ -f "$STACK/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$STACK/.env"
  set +a
fi

BASE="${1:-http://127.0.0.1}"
HOST="${2:-${CJ_HOSTNAME:-localhost}}"

if [ "${SKIP_FRONTEND:-0}" != "1" ]; then
  echo "Frontend: $BASE/"
  page=$(curl -fsS --max-time 10 -H "Host: $HOST" "$BASE/")
  printf '%s' "$page" | grep -q 'id="app"'
fi

if [ "${SKIP_API:-0}" != "1" ]; then
  echo "API: $BASE/api/hello"
  api=$(curl -fsS --max-time 10 -H "Host: $HOST" "$BASE/api/hello")
  printf '%s' "$api" | grep -q 'Hello from Python'
fi

echo "HMR token: $BASE/@vite/client"
client=$(curl -fsS --max-time 10 -H "Host: $HOST" "$BASE/@vite/client")
token=$(printf '%s' "$client" | grep -o 'const wsToken = "[^"]*"' | head -n1 | sed 's/.*"\([^"]*\)"/\1/')
if [ -z "$token" ]; then
  echo "HMR: no WebSocket token was served by Vite" >&2
  exit 1
fi

key=$(head -c 16 /dev/urandom | base64 | tr -d '\r\n')
code=$(curl -sS -o /dev/null -w '%{http_code}' --http1.1 --max-time 5 \
  -H "Host: $HOST" -H "Origin: https://$HOST" \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: $key" \
  -H "Sec-WebSocket-Protocol: vite-hmr" \
  "$BASE/?token=$token" || true)
if [ "$code" != "101" ]; then
  echo "HMR: WebSocket upgrade returned $code (expected 101 via the ingress/edge)" >&2
  exit 1
fi
echo "HMR WebSocket upgrade: 101 Switching Protocols"
echo "OK: website, API and Vite HMR are reachable through $BASE"
SMOKE
chmod 755 "$STACK/smoke-test.sh"

docker info >/dev/null 2>&1
"${COMPOSE[@]}" -f "$STACK/compose.yaml" build
"${COMPOSE[@]}" -f "$STACK/compose.yaml" up -d --remove-orphans

cat > /etc/systemd/system/cj-website.service <<UNIT
[Unit]
Description=Website (Vite + Python)
After=network-online.target docker.service cj-shares.service
Wants=network-online.target docker.service cj-shares.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$STACK
ExecStart=$STACK/start.sh
ExecStop=$STACK/stop.sh
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now cj-website.service

# Wait for Vite behind nginx, then prove the HMR WebSocket upgrade works through
# the ingress and, when the public hostname is already live, through the edge.
ready=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 2 -H "Host: $CJ_HOSTNAME" http://127.0.0.1/@vite/client >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [ "$ready" != 1 ]; then
  echo "Vite did not answer behind the nginx ingress" >&2
  "${COMPOSE[@]}" -f "$STACK/compose.yaml" ps || true
  exit 1
fi

if ! SKIP_API=1 SKIP_FRONTEND=1 bash "$STACK/smoke-test.sh" http://127.0.0.1 "$CJ_HOSTNAME"; then
  echo "Ingress WebSocket/HMR acceptance test failed" >&2
  exit 1
fi

if curl -fsS --max-time 5 "https://$CJ_HOSTNAME/" >/dev/null 2>&1; then
  if ! SKIP_API=1 SKIP_FRONTEND=1 bash "$STACK/smoke-test.sh" "https://$CJ_HOSTNAME" "$CJ_HOSTNAME"; then
    echo "Public edge WebSocket/HMR acceptance test failed" >&2
    exit 1
  fi
else
  echo "Public URL is not reachable from the guest yet; run the edge acceptance test after DNS/TLS is live:"
  echo "  SKIP_API=1 SKIP_FRONTEND=1 bash $STACK/smoke-test.sh https://$CJ_HOSTNAME $CJ_HOSTNAME"
fi

cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Frontend source: $CLIENT (mapped folder, mounted read-only)
API source: $API (mapped folder, mounted read-only)
Runtime stack: $STACK (generated; do not edit)
Service: cj-website.service
Stack: ingress nginx :80 -> Vite :5173 and FastAPI/Uvicorn :8000 (one private Docker network)
Smoke test: bash $STACK/smoke-test.sh
Public HMR acceptance test: SKIP_API=1 SKIP_FRONTEND=1 bash $STACK/smoke-test.sh https://$CJ_HOSTNAME $CJ_HOSTNAME

Notes:
- Vite runs in development mode and is not a production web server. It is
  intentionally limited to the dependencies baked into the app images.
- Both source folders are read-only in the containers. Chat writes through the
  volume API; runtime caches and virtual environments stay outside them.
- One Website app per server: this app publishes guest port 80.
EOF
