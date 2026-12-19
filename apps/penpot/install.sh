apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-penpot >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
SECRET_KEY=$(openssl rand -base64 64 | tr -d '\n')
FLAGS="disable-email-verification enable-smtp enable-prepl-server disable-secure-session-cookies enable-mcp"
docker rm -f cj-penpot-postgres cj-penpot-valkey cj-penpot-mailpit cj-penpot-backend cj-penpot-admin-console cj-penpot-exporter cj-penpot-mcp cj-penpot-frontend >/dev/null 2>&1 || true
# Declared folders (app.json) persist important data on the host instead of
# inside Docker named volumes. If a server volume or host share is mapped to
# one of these paths, the engine mounts it before this script runs.
cj_prepare_dir() {
  image="$1"; source="$2"; target="$3"; legacy="$4"; seed="$5"
  mkdir -p "$target"
  if [ -n "$(ls -A "$target" 2>/dev/null)" ]; then return 0; fi
  if [ -n "$legacy" ] && docker volume inspect "$legacy" >/dev/null 2>&1; then
    docker run --rm --entrypoint sh -v "$legacy:/from:ro" -v "$target:/to" "$image" -c 'cp -a /from/. /to/' >/dev/null 2>&1 || true
  fi
  if [ "$seed" = "1" ] && [ -z "$(ls -A "$target" 2>/dev/null)" ]; then
    docker run --rm --entrypoint sh "$image" -c "if [ -d '$source' ]; then tar -C '$source' -cf - .; fi" 2>/dev/null | tar -C "$target" -xf - 2>/dev/null || true
  fi
}
cj_prepare_dir 'postgres:15' '/var/lib/postgresql/data' '/opt/cj-penpot/postgres' 'cj-penpot-postgres' '0'
cj_prepare_dir 'penpotapp/backend:2.18' '/opt/data/assets' '/opt/cj-penpot/assets' 'cj-penpot-assets' '1'

docker run -d --name cj-penpot-postgres --network cj-penpot --restart unless-stopped \
  -e POSTGRES_INITDB_ARGS=--data-checksums \
  -e POSTGRES_DB=penpot \
  -e POSTGRES_USER=penpot \
  -e POSTGRES_PASSWORD="$DB_PASS" \
  -v /opt/cj-penpot/postgres:/var/lib/postgresql/data \
  postgres:15
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-penpot-postgres pg_isready -U penpot >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Penpot database did not become ready" >&2; exit 1; fi
docker run -d --name cj-penpot-valkey --network cj-penpot --restart unless-stopped \
  -e VALKEY_EXTRA_FLAGS="--maxmemory 128mb --maxmemory-policy volatile-lfu" \
  valkey/valkey:8.1
docker run -d --name cj-penpot-mailpit --network cj-penpot --restart unless-stopped \
  axllent/mailpit:v1
docker run -d --name cj-penpot-backend --network cj-penpot --restart unless-stopped \
  -v /opt/cj-penpot/assets:/opt/data/assets \
  -e PENPOT_FLAGS="$FLAGS" \
  -e PENPOT_HTTP_SERVER_MAX_BODY_SIZE=367001600 \
  -e PENPOT_HTTP_SERVER_MAX_MULTIPART_BODY_SIZE=367001600 \
  -e PENPOT_PUBLIC_URI="https://$CJ_HOSTNAME" \
  -e PENPOT_SECRET_KEY="$SECRET_KEY" \
  -e PENPOT_DATABASE_URI="postgresql://cj-penpot-postgres/penpot" \
  -e PENPOT_DATABASE_USERNAME=penpot \
  -e PENPOT_DATABASE_PASSWORD="$DB_PASS" \
  -e PENPOT_ADMIN_CONSOLE_URI=http://cj-penpot-admin-console:3000 \
  -e PENPOT_REDIS_URI=redis://cj-penpot-valkey/0 \
  -e PENPOT_OBJECTS_STORAGE_BACKEND=fs \
  -e PENPOT_OBJECTS_STORAGE_FS_DIRECTORY=/opt/data/assets \
  -e PENPOT_TELEMETRY_ENABLED=false \
  -e PENPOT_SMTP_DEFAULT_FROM="no-reply@$CJ_HOSTNAME" \
  -e PENPOT_SMTP_DEFAULT_REPLY_TO="no-reply@$CJ_HOSTNAME" \
  -e PENPOT_SMTP_HOST=cj-penpot-mailpit \
  -e PENPOT_SMTP_PORT=1025 \
  -e PENPOT_SMTP_TLS=false \
  -e PENPOT_SMTP_SSL=false \
  penpotapp/backend:2.18
docker run -d --name cj-penpot-admin-console --network cj-penpot --restart unless-stopped \
  -e PENPOT_PUBLIC_URI="https://$CJ_HOSTNAME" \
  -e PENPOT_SECRET_KEY="$SECRET_KEY" \
  -e PENPOT_DATABASE_URI="postgresql://cj-penpot-postgres/penpot" \
  -e PENPOT_DATABASE_USERNAME=penpot \
  -e PENPOT_DATABASE_PASSWORD="$DB_PASS" \
  -e PENPOT_INTERNAL_URI=http://cj-penpot-frontend:8080 \
  penpotapp/admin-console:2.18
docker run -d --name cj-penpot-exporter --network cj-penpot --restart unless-stopped \
  -e PENPOT_FLAGS="$FLAGS" \
  -e PENPOT_SECRET_KEY="$SECRET_KEY" \
  -e PENPOT_PUBLIC_URI="https://$CJ_HOSTNAME" \
  -e PENPOT_INTERNAL_URI=http://cj-penpot-frontend:8080 \
  -e PENPOT_REDIS_URI=redis://cj-penpot-valkey/0 \
  penpotapp/exporter:2.18
docker run -d --name cj-penpot-mcp --network cj-penpot --restart unless-stopped \
  penpotapp/mcp:2.18
docker run -d --name cj-penpot-frontend --network cj-penpot --restart unless-stopped \
  -p 80:8080 \
  -v /opt/cj-penpot/assets:/opt/data/assets \
  -e PENPOT_FLAGS="$FLAGS" \
  -e PENPOT_HTTP_SERVER_MAX_BODY_SIZE=367001600 \
  -e PENPOT_HTTP_SERVER_MAX_MULTIPART_BODY_SIZE=367001600 \
  -e PENPOT_PUBLIC_URI="https://$CJ_HOSTNAME" \
  -e PENPOT_ADMIN_CONSOLE_URI=http://cj-penpot-admin-console:3000 \
  penpotapp/frontend:2.18
ready=0
for _ in $(seq 1 180); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Penpot app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Setup: open the URL and register the first account. Public registration is enabled by default.
Then create a team and start designing from the Penpot dashboard.
EOF
