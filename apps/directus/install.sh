apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-directus >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
ADMIN_PASS=$(openssl rand -hex 12)
SECRET=$(openssl rand -hex 32)
docker rm -f cj-directus-db cj-directus >/dev/null 2>&1 || true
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
cj_prepare_dir 'postgres:16-alpine' '/var/lib/postgresql/data' '/opt/cj-directus/db' 'cj-directus-db' '0'
cj_prepare_dir 'directus/directus:11' '/directus/uploads' '/opt/cj-directus/uploads' 'cj-directus-uploads' '1'
cj_prepare_dir 'directus/directus:11' '/directus/extensions' '/opt/cj-directus/extensions' 'cj-directus-extensions' '1'

docker run -d --name cj-directus-db --network cj-directus --restart unless-stopped \
  -e POSTGRES_DB=directus \
  -e POSTGRES_USER=directus \
  -e POSTGRES_PASSWORD="$DB_PASS" \
  -v /opt/cj-directus/db:/var/lib/postgresql/data \
  postgres:16-alpine
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-directus-db pg_isready -U directus -d directus >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Directus database did not become ready" >&2; exit 1; fi
docker run -d --name cj-directus --network cj-directus --restart unless-stopped \
  -p 80:8055 \
  -v /opt/cj-directus/uploads:/directus/uploads \
  -v /opt/cj-directus/extensions:/directus/extensions \
  -e SECRET="$SECRET" \
  -e DB_CLIENT=pg \
  -e DB_HOST=cj-directus-db \
  -e DB_PORT=5432 \
  -e DB_DATABASE=directus \
  -e DB_USER=directus \
  -e DB_PASSWORD="$DB_PASS" \
  -e ADMIN_EMAIL="admin@$CJ_HOSTNAME" \
  -e ADMIN_PASSWORD="$ADMIN_PASS" \
  -e PUBLIC_URL="https://$CJ_HOSTNAME" \
  directus/directus:11
ready=0
for _ in $(seq 1 120); do
  if curl -fsS -o /dev/null http://127.0.0.1/server/ping >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Directus app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin email: admin@$CJ_HOSTNAME
Admin password: $ADMIN_PASS
Setup: create collections in the Directus Studio. REST and GraphQL APIs are available under https://$CJ_HOSTNAME/items and /graphql.
Database password: $DB_PASS
EOF
