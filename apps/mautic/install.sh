apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-mautic >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
DB_ROOT=$(openssl rand -hex 16)
docker rm -f cj-mautic-db cj-mautic cj-mautic-cron cj-mautic-worker >/dev/null 2>&1 || true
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
cj_prepare_dir 'mysql:8.0' '/var/lib/mysql' '/opt/cj-mautic/db' 'cj-mautic-db' '0'
cj_prepare_dir 'mautic/mautic:latest' '/var/www/html/config' '/opt/cj-mautic/config' 'cj-mautic-config' '1'
cj_prepare_dir 'mautic/mautic:latest' '/var/www/html/var/logs' '/opt/cj-mautic/logs' 'cj-mautic-logs' '1'
cj_prepare_dir 'mautic/mautic:latest' '/var/www/html/docroot/media/files' '/opt/cj-mautic/files' 'cj-mautic-files' '1'
cj_prepare_dir 'mautic/mautic:latest' '/var/www/html/docroot/media/images' '/opt/cj-mautic/images' 'cj-mautic-images' '1'

docker run -d --name cj-mautic-db --network cj-mautic --restart unless-stopped \
  -e MYSQL_ROOT_PASSWORD="$DB_ROOT" \
  -e MYSQL_DATABASE=mautic \
  -e MYSQL_USER=mautic \
  -e MYSQL_PASSWORD="$DB_PASS" \
  -v /opt/cj-mautic/db:/var/lib/mysql \
  mysql:8.0
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-mautic-db mysqladmin ping -h 127.0.0.1 -u root -p"$DB_ROOT" --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Mautic database did not become ready" >&2; exit 1; fi
docker run -d --name cj-mautic --network cj-mautic --restart unless-stopped \
  -p 80:80 \
  -v /opt/cj-mautic/config:/var/www/html/config \
  -v /opt/cj-mautic/logs:/var/www/html/var/logs \
  -v /opt/cj-mautic/files:/var/www/html/docroot/media/files \
  -v /opt/cj-mautic/images:/var/www/html/docroot/media/images \
  -e MAUTIC_DB_HOST=cj-mautic-db \
  -e MAUTIC_DB_PORT=3306 \
  -e MAUTIC_DB_DATABASE=mautic \
  -e MAUTIC_DB_USER=mautic \
  -e MAUTIC_DB_PASSWORD="$DB_PASS" \
  -e MAUTIC_URL="https://$CJ_HOSTNAME" \
  -e MAUTIC_MESSENGER_DSN_EMAIL=doctrine://default \
  -e MAUTIC_MESSENGER_DSN_HIT=doctrine://default \
  mautic/mautic:latest
ready=0
for _ in $(seq 1 180); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Mautic app did not start" >&2; exit 1; fi
docker run -d --name cj-mautic-cron --network cj-mautic --restart unless-stopped \
  --volumes-from cj-mautic \
  -e DOCKER_MAUTIC_ROLE=mautic_cron \
  -e MAUTIC_DB_HOST=cj-mautic-db \
  -e MAUTIC_DB_PORT=3306 \
  -e MAUTIC_DB_DATABASE=mautic \
  -e MAUTIC_DB_USER=mautic \
  -e MAUTIC_DB_PASSWORD="$DB_PASS" \
  -e MAUTIC_URL="https://$CJ_HOSTNAME" \
  -e MAUTIC_MESSENGER_DSN_EMAIL=doctrine://default \
  -e MAUTIC_MESSENGER_DSN_HIT=doctrine://default \
  mautic/mautic:latest
docker run -d --name cj-mautic-worker --network cj-mautic --restart unless-stopped \
  --volumes-from cj-mautic \
  -e DOCKER_MAUTIC_ROLE=mautic_worker \
  -e MAUTIC_DB_HOST=cj-mautic-db \
  -e MAUTIC_DB_PORT=3306 \
  -e MAUTIC_DB_DATABASE=mautic \
  -e MAUTIC_DB_USER=mautic \
  -e MAUTIC_DB_PASSWORD="$DB_PASS" \
  -e MAUTIC_URL="https://$CJ_HOSTNAME" \
  -e MAUTIC_MESSENGER_DSN_EMAIL=doctrine://default \
  -e MAUTIC_MESSENGER_DSN_HIT=doctrine://default \
  mautic/mautic:latest
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Setup: open the URL and complete the Mautic installation wizard to create the admin account.
Database host: cj-mautic-db
Database name: mautic
Database user: mautic
Database password: $DB_PASS
EOF
