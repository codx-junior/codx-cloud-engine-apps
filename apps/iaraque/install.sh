# Iaraque: Node.js 24 application behind nginx, with a local SQLite database.
# The application is fetched from its own repository so the app definition is
# self-contained and never depends on a host share mounted into the guest.

apt-get update
apt-get install -y nginx git curl ca-certificates gnupg tar
curl -fsSL https://deb.nodesource.com/setup_24.x | bash -
apt-get install -y nodejs

SOURCE_SHARE="${IARAQUE_SOURCE:-/shared/iaraque}"
SOURCE_REPO="${IARAQUE_REPO:-https://github.com/codx-junior/codx-junior-iaraque.git}"
SOURCE_DIR=/opt/iaraque-source
APP_DIR=/opt/iaraque
ENV_DIR=/etc/iaraque
ENV_FILE="$ENV_DIR/iaraque.env"
DATA_DIR=/var/lib/iaraque/data

echo "[iaraque] locating the application source"
if [ ! -f "$SOURCE_SHARE/package.json" ]; then
  mkdir -p /shared
  mount -t 9p -o trans=virtio,version=9p2000.L,cache=none,ro shared /shared 2>/dev/null || true
fi
for _ in $(seq 1 45); do
  if [ -f "$SOURCE_SHARE/package.json" ]; then break; fi
  sleep 2
done
if [ -f "$SOURCE_SHARE/package.json" ]; then
  SOURCE_PATH="$SOURCE_SHARE"
else
  echo "[iaraque] no host share found; cloning $SOURCE_REPO"
  rm -rf "$SOURCE_DIR"
  git clone --depth 1 "$SOURCE_REPO" "$SOURCE_DIR"
  SOURCE_PATH="$SOURCE_DIR"
fi
if [ -f "$SOURCE_PATH/.env" ]; then
  SOURCE_ENV_FILE=$(mktemp)
  cp "$SOURCE_PATH/.env" "$SOURCE_ENV_FILE"
else
  SOURCE_ENV_FILE=''
fi

install -d -m 0755 "$APP_DIR" "$ENV_DIR" "$DATA_DIR"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR"
tar -C "$SOURCE_PATH" \
  --exclude='./node_modules' \
  --exclude='./.git' \
  --exclude='./.npm-cache' \
  --exclude='./.docker' \
  --exclude='./.env' \
  --exclude='./data' \
  -cf - . | tar -C "$APP_DIR" -xf -
if [ "$SOURCE_PATH" = "$SOURCE_DIR" ]; then rm -rf "$SOURCE_DIR"; fi

if [ ! -s "$ENV_FILE" ]; then
  if [ -n "$SOURCE_ENV_FILE" ] && [ -s "$SOURCE_ENV_FILE" ]; then
    install -m 0600 -o root -g root "$SOURCE_ENV_FILE" "$ENV_FILE"
  else
    ADMIN_TOKEN=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
    cat > "$ENV_FILE" <<EOF
ADMIN_USER=equipo
ADMIN_TOKEN=$ADMIN_TOKEN
EOF
    chmod 0600 "$ENV_FILE"
  fi
fi
if [ -n "$SOURCE_ENV_FILE" ]; then rm -f "$SOURCE_ENV_FILE"; fi

echo "[iaraque] installing Node dependencies"
cd "$APP_DIR"
npm ci --omit=dev --no-audit --no-fund

if ! id iaraque >/dev/null 2>&1; then
  useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin iaraque
fi
chown -R iaraque:iaraque "$APP_DIR" /var/lib/iaraque

echo "[iaraque] creating the systemd service"
cat > /etc/systemd/system/iaraque.service <<'UNIT'
[Unit]
Description=Iaraque
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=iaraque
Group=iaraque
WorkingDirectory=/opt/iaraque
EnvironmentFile=/etc/iaraque/iaraque.env
Environment=NODE_ENV=production
Environment=HOST=127.0.0.1
Environment=PORT=3000
Environment=DATA_DIR=/var/lib/iaraque/data
ExecStart=/usr/bin/node src/server.js
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now iaraque

echo "[iaraque] configuring nginx"
cat > /etc/nginx/sites-available/iaraque <<'NGINX'
server {
  listen 80 default_server;
  listen [::]:80 default_server;
  server_name _;
  client_max_body_size 1m;

  location / {
    proxy_pass http://127.0.0.1:3000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
  }
}
NGINX
rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/iaraque /etc/nginx/sites-enabled/iaraque
nginx -t
systemctl enable --now nginx
systemctl reload nginx

echo "[iaraque] checking the application"
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:3000/healthz >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
curl -fsS http://127.0.0.1:3000/healthz

cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Application directory: /opt/iaraque
Service: iaraque
Database: /var/lib/iaraque/data/iaraque.sqlite
Admin: https://$CJ_HOSTNAME/admin (credentials in /etc/iaraque/iaraque.env)
EOF

echo "[iaraque] installation complete"
