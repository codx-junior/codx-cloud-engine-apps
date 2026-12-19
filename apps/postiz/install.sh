apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
sysctl -w vm.max_map_count=262144 >/dev/null 2>&1 || true
docker network create cj-postiz >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
TEMPORAL_PASS=$(openssl rand -hex 16)
JWT_SECRET=$(openssl rand -hex 32)
mkdir -p /opt/cj-postiz/dynamicconfig
cat > /opt/cj-postiz/dynamicconfig/development-sql.yaml <<'YAML'
limit.maxIDLength:
  - value: 255
    constraints: {}
system.forceSearchAttributesCacheRefreshOnRead:
  - value: true
    constraints: {}
YAML
docker rm -f cj-postiz-db cj-postiz-redis cj-postiz-temporal-db cj-postiz-es cj-postiz-temporal cj-postiz >/dev/null 2>&1 || true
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
cj_prepare_dir 'postgres:17-alpine' '/var/lib/postgresql/data' '/opt/cj-postiz/db' 'cj-postiz-db' '0'
cj_prepare_dir 'redis:7.2' '/data' '/opt/cj-postiz/redis' 'cj-postiz-redis' '0'
cj_prepare_dir 'postgres:16' '/var/lib/postgresql/data' '/opt/cj-postiz/temporal-db' 'cj-postiz-temporal-db' '0'
cj_prepare_dir 'elasticsearch:7.17.27' '/usr/share/elasticsearch/data' '/opt/cj-postiz/es' 'cj-postiz-es' '0'
cj_prepare_dir 'ghcr.io/gitroomhq/postiz-app:latest' '/config' '/opt/cj-postiz/config' 'cj-postiz-config' '1'
cj_prepare_dir 'ghcr.io/gitroomhq/postiz-app:latest' '/uploads' '/opt/cj-postiz/uploads' 'cj-postiz-uploads' '1'

docker run -d --name cj-postiz-db --network cj-postiz --restart unless-stopped \
  -e POSTGRES_PASSWORD="$DB_PASS" \
  -e POSTGRES_USER=postiz-user \
  -e POSTGRES_DB=postiz-db-local \
  -v /opt/cj-postiz/db:/var/lib/postgresql/data \
  postgres:17-alpine
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-postiz-db pg_isready -U postiz-user -d postiz-db-local >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Postiz database did not become ready" >&2; exit 1; fi
docker run -d --name cj-postiz-redis --network cj-postiz --restart unless-stopped \
  -v /opt/cj-postiz/redis:/data \
  redis:7.2
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-postiz-redis redis-cli ping >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Postiz Redis did not become ready" >&2; exit 1; fi
docker run -d --name cj-postiz-temporal-db --network cj-postiz --restart unless-stopped \
  -e POSTGRES_PASSWORD="$TEMPORAL_PASS" \
  -e POSTGRES_USER=temporal \
  -v /opt/cj-postiz/temporal-db:/var/lib/postgresql/data \
  postgres:16
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-postiz-temporal-db pg_isready -U temporal >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Temporal database did not become ready" >&2; exit 1; fi
docker run -d --name cj-postiz-es --network cj-postiz --restart unless-stopped \
  -e discovery.type=single-node \
  -e ES_JAVA_OPTS="-Xms256m -Xmx256m" \
  -e xpack.security.enabled=false \
  -v /opt/cj-postiz/es:/usr/share/elasticsearch/data \
  elasticsearch:7.17.27
sleep 15
docker run -d --name cj-postiz-temporal --network cj-postiz --restart unless-stopped \
  -v /opt/cj-postiz/dynamicconfig:/etc/temporal/config/dynamicconfig:ro \
  -e DB=postgres12 \
  -e DB_PORT=5432 \
  -e POSTGRES_USER=temporal \
  -e POSTGRES_PWD="$TEMPORAL_PASS" \
  -e POSTGRES_SEEDS=cj-postiz-temporal-db \
  -e DYNAMIC_CONFIG_FILE_PATH=config/dynamicconfig/development-sql.yaml \
  -e ENABLE_ES=true \
  -e ES_SEEDS=cj-postiz-es \
  -e ES_VERSION=v7 \
  -e TEMPORAL_NAMESPACE=default \
  temporalio/auto-setup:1.28.1
ready=0
for _ in $(seq 1 180); do
  if docker exec cj-postiz-temporal bash -c 'exec 3<>/dev/tcp/127.0.0.1/7233' >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Postiz workflow engine did not become ready" >&2; exit 1; fi
docker run -d --name cj-postiz --network cj-postiz --restart unless-stopped \
  -p 80:5000 \
  -v /opt/cj-postiz/config:/config \
  -v /opt/cj-postiz/uploads:/uploads \
  -e MAIN_URL="https://$CJ_HOSTNAME" \
  -e FRONTEND_URL="https://$CJ_HOSTNAME" \
  -e NEXT_PUBLIC_BACKEND_URL="https://$CJ_HOSTNAME/api" \
  -e JWT_SECRET="$JWT_SECRET" \
  -e DATABASE_URL="postgresql://postiz-user:$DB_PASS@cj-postiz-db:5432/postiz-db-local" \
  -e REDIS_URL="redis://cj-postiz-redis:6379" \
  -e BACKEND_INTERNAL_URL=http://localhost:3000 \
  -e TEMPORAL_ADDRESS=cj-postiz-temporal:7233 \
  -e IS_GENERAL=true \
  -e DISABLE_REGISTRATION=false \
  -e STORAGE_PROVIDER=local \
  -e UPLOAD_DIRECTORY=/uploads \
  -e NEXT_PUBLIC_UPLOAD_DIRECTORY=/uploads \
  -e NX_ADD_PLUGINS=false \
  ghcr.io/gitroomhq/postiz-app:latest
ready=0
for _ in $(seq 1 180); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Postiz app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Setup: open the URL and create your account. Connect social accounts from the Integrations screen.
Database password: $DB_PASS
EOF
