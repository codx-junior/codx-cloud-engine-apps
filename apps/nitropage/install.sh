apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-nitropage >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
NP_AUTH_SALT=$(openssl rand -hex 16)
NP_AUTH_PASSWORD=$(openssl rand -hex 32)
docker rm -f cj-nitropage-db cj-nitropage >/dev/null 2>&1 || true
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
cj_prepare_dir 'postgres:17-alpine' '/var/lib/postgresql/data' '/opt/cj-nitropage/db' 'cj-nitropage-db' '0'

docker run -d --name cj-nitropage-db --network cj-nitropage --restart unless-stopped \
  -e POSTGRES_USER=nitropage \
  -e POSTGRES_PASSWORD="$DB_PASS" \
  -e POSTGRES_DB=nitropage \
  -v /opt/cj-nitropage/db:/var/lib/postgresql/data \
  postgres:17-alpine
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-nitropage-db pg_isready -U nitropage >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Nitropage database did not become ready" >&2; exit 1; fi
docker run -d --name cj-nitropage --network cj-nitropage --restart unless-stopped \
  -p 80:3000 \
  -e DATABASE_URL="postgresql://nitropage:$DB_PASS@cj-nitropage-db:5432/nitropage" \
  -e PORT=3000 \
  -e NP_AUTH_SALT="$NP_AUTH_SALT" \
  -e NP_AUTH_PASSWORD="$NP_AUTH_PASSWORD" \
  nitropage/nitropage:latest
ready=0
for _ in $(seq 1 90); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/admin || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Nitropage app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/admin
Setup: open the URL and create the first administration user in the form.
Then create your first project and use the visual editor to build a page.
Database password: $DB_PASS
EOF
