apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-listmonk >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
ADMIN_PASS=$(openssl rand -hex 12)
docker rm -f cj-listmonk-db cj-listmonk >/dev/null 2>&1 || true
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
cj_prepare_dir 'postgres:17-alpine' '/var/lib/postgresql/data' '/opt/cj-listmonk/db' 'cj-listmonk-db' '0'
cj_prepare_dir 'listmonk/listmonk:latest' '/listmonk/uploads' '/opt/cj-listmonk/uploads' 'cj-listmonk-uploads' '1'

docker run -d --name cj-listmonk-db --network cj-listmonk --restart unless-stopped \
  -e POSTGRES_USER=listmonk \
  -e POSTGRES_PASSWORD="$DB_PASS" \
  -e POSTGRES_DB=listmonk \
  -v /opt/cj-listmonk/db:/var/lib/postgresql/data \
  postgres:17-alpine
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-listmonk-db pg_isready -U listmonk >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the email marketing database did not become ready" >&2; exit 1; fi
docker run -d --name cj-listmonk --network cj-listmonk --restart unless-stopped \
  -p 80:9000 \
  -v /opt/cj-listmonk/uploads:/listmonk/uploads \
  -e LISTMONK_app__address=0.0.0.0:9000 \
  -e LISTMONK_db__user=listmonk \
  -e LISTMONK_db__password="$DB_PASS" \
  -e LISTMONK_db__database=listmonk \
  -e LISTMONK_db__host=cj-listmonk-db \
  -e LISTMONK_db__port=5432 \
  -e LISTMONK_db__ssl_mode=disable \
  -e LISTMONK_ADMIN_USER=admin \
  -e LISTMONK_ADMIN_PASSWORD="$ADMIN_PASS" \
  -e TZ=Etc/UTC \
  listmonk/listmonk:latest \
  sh -c './listmonk --install --idempotent --yes --config "" && ./listmonk --upgrade --yes --config "" && ./listmonk --config ""'
ready=0
for _ in $(seq 1 90); do
  if curl -fsS -o /dev/null http://127.0.0.1/admin >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the email marketing app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/admin
Admin username: admin
Admin password: $ADMIN_PASS
Setup: open Settings -> SMTP in the admin to connect your sending provider.
Database password: $DB_PASS
EOF
