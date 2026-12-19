apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-drupal >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
DB_ROOT=$(openssl rand -hex 16)
docker rm -f cj-drupal-db cj-drupal >/dev/null 2>&1 || true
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
cj_prepare_dir 'mysql:8.0' '/var/lib/mysql' '/opt/cj-drupal/db' 'cj-drupal-db' '0'
cj_prepare_dir 'drupal:11-apache' '/var/www/html/modules' '/opt/cj-drupal/modules' 'cj-drupal-modules' '1'
cj_prepare_dir 'drupal:11-apache' '/var/www/html/profiles' '/opt/cj-drupal/profiles' 'cj-drupal-profiles' '1'
cj_prepare_dir 'drupal:11-apache' '/var/www/html/themes' '/opt/cj-drupal/themes' 'cj-drupal-themes' '1'
cj_prepare_dir 'drupal:11-apache' '/var/www/html/sites' '/opt/cj-drupal/sites' 'cj-drupal-sites' '1'

docker run -d --name cj-drupal-db --network cj-drupal --restart unless-stopped \
  -e MYSQL_ROOT_PASSWORD="$DB_ROOT" \
  -e MYSQL_DATABASE=drupal \
  -e MYSQL_USER=drupal \
  -e MYSQL_PASSWORD="$DB_PASS" \
  -v /opt/cj-drupal/db:/var/lib/mysql \
  mysql:8.0
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-drupal-db mysqladmin ping -h 127.0.0.1 -u root -p"$DB_ROOT" --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Drupal database did not become ready" >&2; exit 1; fi
docker run -d --name cj-drupal --network cj-drupal --restart unless-stopped \
  -p 80:80 \
  -v /opt/cj-drupal/modules:/var/www/html/modules \
  -v /opt/cj-drupal/profiles:/var/www/html/profiles \
  -v /opt/cj-drupal/themes:/var/www/html/themes \
  -v /opt/cj-drupal/sites:/var/www/html/sites \
  drupal:11-apache
ready=0
for _ in $(seq 1 90); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Drupal app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Setup: open the URL and complete the Drupal setup wizard to create the site and admin account.
Database type: MySQL
Database host: cj-drupal-db
Database name: drupal
Database user: drupal
Database password: $DB_PASS
EOF
