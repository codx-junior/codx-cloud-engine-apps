apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
ADMIN_PASS=$(openssl rand -hex 12)
docker rm -f cj-pocketbase >/dev/null 2>&1 || true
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
cj_prepare_dir 'ghcr.io/muchobien/pocketbase:latest' '/pb_data' '/opt/cj-pocketbase/data' 'cj-pocketbase-data' '1'

docker run -d --name cj-pocketbase --restart unless-stopped \
  -p 80:8090 \
  -v /opt/cj-pocketbase/data:/pb_data \
  -e PB_HOST=0.0.0.0 \
  -e PB_PORT=8090 \
  -e PB_ADMIN_EMAIL="admin@$CJ_HOSTNAME" \
  -e PB_ADMIN_PASSWORD="$ADMIN_PASS" \
  ghcr.io/muchobien/pocketbase:latest
ready=0
for _ in $(seq 1 90); do
  if curl -fsS -o /dev/null http://127.0.0.1/api/health >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the PocketBase app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin URL: https://$CJ_HOSTNAME/_/
Admin email: admin@$CJ_HOSTNAME
Admin password: $ADMIN_PASS
Setup: create collections in the admin and connect mobile apps to https://$CJ_HOSTNAME/api/.
EOF
