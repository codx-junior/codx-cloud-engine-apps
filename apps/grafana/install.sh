apt-get update
apt-get install -y docker.io curl ca-certificates
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
ADMIN_PASS=$(openssl rand -hex 12)
docker rm -f cj-grafana >/dev/null 2>&1 || true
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
cj_prepare_dir 'grafana/grafana-oss:latest' '/var/lib/grafana' '/opt/cj-grafana/data' 'cj-grafana-data' '1'

docker run -d --name cj-grafana --restart unless-stopped -p 80:3000 -e GF_SECURITY_ADMIN_USER=admin -e GF_SECURITY_ADMIN_PASSWORD="$ADMIN_PASS" -e GF_SERVER_ROOT_URL="https://$CJ_HOSTNAME/" -v /opt/cj-grafana/data:/var/lib/grafana grafana/grafana-oss:latest
for _ in $(seq 1 90); do
  if curl -fsS http://127.0.0.1/api/health >/dev/null 2>&1; then break; fi
  sleep 2
done
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Username: admin
Password: $ADMIN_PASS
EOF
