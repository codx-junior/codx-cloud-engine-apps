apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-akaunting >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
DB_ROOT=$(openssl rand -hex 16)
ADMIN_PASS=$(openssl rand -hex 12)
docker rm -f cj-akaunting-db cj-akaunting >/dev/null 2>&1 || true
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
cj_prepare_dir 'mariadb:latest' '/var/lib/mysql' '/opt/cj-akaunting/db' 'cj-akaunting-db' '0'
cj_prepare_dir 'akaunting/akaunting:latest' '/var/www/html' '/opt/cj-akaunting/html' 'cj-akaunting-data' '1'

docker run -d --name cj-akaunting-db --network cj-akaunting --restart unless-stopped \
  -e MARIADB_ROOT_PASSWORD="$DB_ROOT" \
  -e MARIADB_DATABASE=akaunting \
  -e MARIADB_USER=akaunting \
  -e MARIADB_PASSWORD="$DB_PASS" \
  -v /opt/cj-akaunting/db:/var/lib/mysql \
  mariadb:latest
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-akaunting-db mariadb-admin ping -h 127.0.0.1 -u root -p"$DB_ROOT" --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Akaunting database did not become ready" >&2; exit 1; fi
docker run -d --name cj-akaunting --network cj-akaunting --restart unless-stopped \
  -p 80:80 \
  -v /opt/cj-akaunting/html:/var/www/html \
  -e AKAUNTING_SETUP=true \
  -e APP_URL="https://$CJ_HOSTNAME" \
  -e LOCALE=en-US \
  -e DB_HOST=cj-akaunting-db \
  -e DB_PORT=3306 \
  -e DB_NAME=akaunting \
  -e DB_USERNAME=akaunting \
  -e DB_PASSWORD="$DB_PASS" \
  -e DB_PREFIX=cj_ \
  -e COMPANY_NAME="My Company" \
  -e COMPANY_EMAIL="admin@$CJ_HOSTNAME" \
  -e ADMIN_EMAIL="admin@$CJ_HOSTNAME" \
  -e ADMIN_PASSWORD="$ADMIN_PASS" \
  akaunting/akaunting:latest
ready=0
for _ in $(seq 1 120); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Akaunting setup did not finish" >&2; exit 1; fi
# The setup flag must not be used again after the first installation.
docker rm -f cj-akaunting >/dev/null 2>&1 || true
docker run -d --name cj-akaunting --network cj-akaunting --restart unless-stopped \
  -p 80:80 \
  -v /opt/cj-akaunting/html:/var/www/html \
  -e APP_URL="https://$CJ_HOSTNAME" \
  -e LOCALE=en-US \
  -e DB_HOST=cj-akaunting-db \
  -e DB_PORT=3306 \
  -e DB_NAME=akaunting \
  -e DB_USERNAME=akaunting \
  -e DB_PASSWORD="$DB_PASS" \
  -e DB_PREFIX=cj_ \
  akaunting/akaunting:latest
ready=0
for _ in $(seq 1 90); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Akaunting app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin email: admin@$CJ_HOSTNAME
Admin password: $ADMIN_PASS
Database password: $DB_PASS
EOF
