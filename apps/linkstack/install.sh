apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker rm -f cj-linkstack >/dev/null 2>&1 || true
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
cj_prepare_dir 'linkstackorg/linkstack:latest' '/htdocs' '/opt/cj-linkstack/htdocs' 'cj-linkstack-data' '1'

docker run -d --name cj-linkstack --restart unless-stopped \
  -p 80:80 \
  -v /opt/cj-linkstack/htdocs:/htdocs \
  -e HTTP_SERVER_NAME="$CJ_HOSTNAME" \
  -e HTTPS_SERVER_NAME="$CJ_HOSTNAME" \
  -e SERVER_ADMIN="admin@$CJ_HOSTNAME" \
  -e TZ=Etc/UTC \
  -e LOG_LEVEL=info \
  -e PHP_MEMORY_LIMIT=256M \
  -e UPLOAD_MAX_FILESIZE=16M \
  linkstackorg/linkstack:latest
ready=0
for _ in $(seq 1 90); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the LinkStack app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Setup: open the URL and complete the first-run setup to create the admin account and your profile.
Then add your links, social profiles and buttons from the admin panel.
EOF
