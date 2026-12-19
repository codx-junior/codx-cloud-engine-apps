apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-crm >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
DB_ROOT=$(openssl rand -hex 16)
ADMIN_PASS=$(openssl rand -hex 12)
docker rm -f cj-crm-db cj-crm cj-crm-daemon >/dev/null 2>&1 || true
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
cj_prepare_dir 'mariadb:latest' '/var/lib/mysql' '/opt/cj-crm/db' 'cj-crm-db' '0'
cj_prepare_dir 'espocrm:latest' '/var/www/html/data' '/opt/cj-crm/data' 'cj-crm-data' '1'
cj_prepare_dir 'espocrm:latest' '/var/www/html/custom' '/opt/cj-crm/custom' 'cj-crm-custom' '1'
cj_prepare_dir 'espocrm:latest' '/var/www/html/client/custom' '/opt/cj-crm/client-custom' 'cj-crm-custom-client' '1'

docker run -d --name cj-crm-db --network cj-crm --restart unless-stopped \
  -e MARIADB_ROOT_PASSWORD="$DB_ROOT" \
  -e MARIADB_DATABASE=espocrm \
  -e MARIADB_USER=espocrm \
  -e MARIADB_PASSWORD="$DB_PASS" \
  -v /opt/cj-crm/db:/var/lib/mysql \
  mariadb:latest
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-crm-db mariadb-admin ping -h 127.0.0.1 -u root -p"$DB_ROOT" --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the CRM database did not become ready" >&2; exit 1; fi
docker run -d --name cj-crm --network cj-crm --restart unless-stopped \
  -p 80:80 \
  -e ESPOCRM_DATABASE_HOST=cj-crm-db \
  -e ESPOCRM_DATABASE_USER=espocrm \
  -e ESPOCRM_DATABASE_PASSWORD="$DB_PASS" \
  -e ESPOCRM_ADMIN_USERNAME=admin \
  -e ESPOCRM_ADMIN_PASSWORD="$ADMIN_PASS" \
  -e ESPOCRM_SITE_URL="https://$CJ_HOSTNAME" \
  -v /opt/cj-crm/data:/var/www/html/data \
  -v /opt/cj-crm/custom:/var/www/html/custom \
  -v /opt/cj-crm/client-custom:/var/www/html/client/custom \
  espocrm:latest
ready=0
for _ in $(seq 1 90); do
  if docker exec cj-crm bin/command app-check >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
docker run -d --name cj-crm-daemon --network cj-crm --restart unless-stopped \
  --volumes-from cj-crm \
  --entrypoint docker-daemon.sh \
  espocrm:latest
if [ "$ready" -ne 1 ]; then echo "the CRM app did not become ready" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin username: admin
Admin password: $ADMIN_PASS
Database password: $DB_PASS
EOF
