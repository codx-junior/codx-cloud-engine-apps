apt-get update
apt-get install -y docker.io curl ca-certificates
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
DB_ROOT_PASS=$(openssl rand -hex 16)
DB_PASS=$(openssl rand -hex 16)
docker network inspect cj-ghost >/dev/null 2>&1 || docker network create cj-ghost
docker rm -f cj-ghost-db cj-ghost >/dev/null 2>&1 || true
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
cj_prepare_dir 'mariadb:11' '/var/lib/mysql' '/opt/cj-ghost/db' 'cj-ghost-db' '0'
cj_prepare_dir 'ghost:5' '/var/lib/ghost/content' '/opt/cj-ghost/content' 'cj-ghost-content' '1'

docker run -d --name cj-ghost-db --restart unless-stopped --network cj-ghost -e MARIADB_ROOT_PASSWORD="$DB_ROOT_PASS" -e MARIADB_DATABASE=ghost -e MARIADB_USER=ghost -e MARIADB_PASSWORD="$DB_PASS" -v /opt/cj-ghost/db:/var/lib/mysql mariadb:11
for _ in $(seq 1 90); do
  if docker exec cj-ghost-db mariadb-admin ping -h 127.0.0.1 -u root -p"$DB_ROOT_PASS" --silent >/dev/null 2>&1; then break; fi
  sleep 2
done
docker run -d --name cj-ghost --restart unless-stopped --network cj-ghost -p 80:2368 -e url="https://$CJ_HOSTNAME" -e database__client=mysql -e database__connection__host=cj-ghost-db -e database__connection__user=ghost -e database__connection__password="$DB_PASS" -e database__connection__database=ghost -v /opt/cj-ghost/content:/var/lib/ghost/content ghost:5
for _ in $(seq 1 120); do
  if curl -fsS http://127.0.0.1/ >/dev/null 2>&1; then break; fi
  sleep 2
done
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Owner account: open the URL and create the Ghost owner account on first visit.
Admin URL: https://$CJ_HOSTNAME/ghost/
Database: ghost
Database user: ghost
Database password: $DB_PASS
EOF
