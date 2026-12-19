apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-kimai >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
DB_ROOT=$(openssl rand -hex 16)
ADMIN_PASS=$(openssl rand -hex 12)
APP_SECRET=$(openssl rand -hex 32)
TRUSTED_HOSTS="^$(printf '%s' "$CJ_HOSTNAME" | sed 's/[.]/\\./g')$"
docker rm -f cj-kimai-db cj-kimai >/dev/null 2>&1 || true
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
cj_prepare_dir 'mysql:8.3' '/var/lib/mysql' '/opt/cj-kimai/db' 'cj-kimai-db' '0'
cj_prepare_dir 'kimai/kimai2:apache' '/opt/kimai/var/data' '/opt/cj-kimai/data' 'cj-kimai-data' '1'
cj_prepare_dir 'kimai/kimai2:apache' '/opt/kimai/var/plugins' '/opt/cj-kimai/plugins' 'cj-kimai-plugins' '1'

docker run -d --name cj-kimai-db --network cj-kimai --restart unless-stopped \
  -e MYSQL_DATABASE=kimai \
  -e MYSQL_USER=kimai \
  -e MYSQL_PASSWORD="$DB_PASS" \
  -e MYSQL_ROOT_PASSWORD="$DB_ROOT" \
  -v /opt/cj-kimai/db:/var/lib/mysql \
  mysql:8.3 \
  --default-storage-engine innodb
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-kimai-db mysqladmin -uroot -p"$DB_ROOT" ping -h 127.0.0.1 --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the time tracking database did not become ready" >&2; exit 1; fi
docker run -d --name cj-kimai --network cj-kimai --restart unless-stopped \
  -p 80:8001 \
  -v /opt/cj-kimai/data:/opt/kimai/var/data \
  -v /opt/cj-kimai/plugins:/opt/kimai/var/plugins \
  -e APP_SECRET="$APP_SECRET" \
  -e TRUSTED_HOSTS="$TRUSTED_HOSTS" \
  -e ADMINMAIL="admin@$CJ_HOSTNAME" \
  -e ADMINPASS="$ADMIN_PASS" \
  -e "DATABASE_URL=mysql://kimai:$DB_PASS@cj-kimai-db/kimai?charset=utf8mb4&serverVersion=8.3.0" \
  kimai/kimai2:apache
ready=0
for _ in $(seq 1 120); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the time tracking app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin email: admin@$CJ_HOSTNAME
Admin password: $ADMIN_PASS
Database password: $DB_PASS
EOF
