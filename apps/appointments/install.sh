apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-appointments >/dev/null 2>&1 || true
DB_PASS=$(openssl rand -hex 16)
docker rm -f cj-appointments-db cj-appointments >/dev/null 2>&1 || true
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
cj_prepare_dir 'mysql:8.0' '/var/lib/mysql' '/opt/cj-appointments/db' 'cj-appointments-db' '0'

docker run -d --name cj-appointments-db --network cj-appointments --restart unless-stopped \
  -e MYSQL_ROOT_PASSWORD="$DB_PASS" \
  -e MYSQL_DATABASE=easyappointments \
  -e MYSQL_USER=easyappointments \
  -e MYSQL_PASSWORD="$DB_PASS" \
  -v /opt/cj-appointments/db:/var/lib/mysql \
  mysql:8.0
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-appointments-db mysqladmin ping -h 127.0.0.1 -u root -p"$DB_PASS" --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the appointments database did not become ready" >&2; exit 1; fi
docker run -d --name cj-appointments --network cj-appointments --restart unless-stopped \
  -p 80:80 \
  -e BASE_URL="https://$CJ_HOSTNAME" \
  -e DEBUG_MODE=FALSE \
  -e DB_HOST=cj-appointments-db \
  -e DB_NAME=easyappointments \
  -e DB_USERNAME=easyappointments \
  -e DB_PASSWORD="$DB_PASS" \
  alextselegidis/easyappointments:latest
ready=0
for _ in $(seq 1 90); do
  if curl -fsS -o /dev/null http://127.0.0.1/ >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the appointments app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Setup: open the URL to complete the Easy!Appointments setup wizard (admin account, services and working hours).
Database host: cj-appointments-db
Database name: easyappointments
Database user: easyappointments
Database password: $DB_PASS
EOF
