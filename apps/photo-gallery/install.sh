apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network inspect cj-photo-gallery >/dev/null 2>&1 || docker network create cj-photo-gallery
DB_PASS=$(openssl rand -hex 16)
DB_ROOT_PASS=$(openssl rand -hex 16)
ADMIN_PASS=$(openssl rand -hex 12)
APP_KEY="base64:$(openssl rand -base64 32)"
docker rm -f cj-photo-gallery-db cj-photo-gallery >/dev/null 2>&1 || true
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
cj_prepare_dir 'mariadb:11' '/var/lib/mysql' '/opt/cj-photo-gallery/db' 'cj-photo-gallery-db' '0'
cj_prepare_dir 'lycheeorg/lychee:latest' '/app/public/uploads' '/opt/cj-photo-gallery/uploads' 'cj-photo-gallery-uploads' '1'
cj_prepare_dir 'lycheeorg/lychee:latest' '/app/storage/app' '/opt/cj-photo-gallery/storage' 'cj-photo-gallery-storage' '1'

docker run -d --name cj-photo-gallery-db --network cj-photo-gallery --restart unless-stopped \
  -e MARIADB_ROOT_PASSWORD="$DB_ROOT_PASS" \
  -e MARIADB_DATABASE=lychee \
  -e MARIADB_USER=lychee \
  -e MARIADB_PASSWORD="$DB_PASS" \
  -v /opt/cj-photo-gallery/db:/var/lib/mysql \
  mariadb:11
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-photo-gallery-db mariadb-admin ping -h 127.0.0.1 -u root -p"$DB_ROOT_PASS" --silent >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the photo gallery database did not become ready" >&2; exit 1; fi
docker run -d --name cj-photo-gallery --network cj-photo-gallery --restart unless-stopped \
  -p 80:8000 \
  -v /opt/cj-photo-gallery/uploads:/app/public/uploads \
  -v /opt/cj-photo-gallery/storage:/app/storage/app \
  -e APP_NAME="Photo Gallery" \
  -e APP_URL="https://$CJ_HOSTNAME" \
  -e APP_KEY="$APP_KEY" \
  -e DB_CONNECTION=mysql \
  -e DB_HOST=cj-photo-gallery-db \
  -e DB_PORT=3306 \
  -e DB_DATABASE=lychee \
  -e DB_USERNAME=lychee \
  -e DB_PASSWORD="$DB_PASS" \
  -e ADMIN_USER=admin \
  -e ADMIN_PASSWORD="$ADMIN_PASS" \
  -e TIMEZONE=Etc/UTC \
  lycheeorg/lychee:latest
ready=0
for _ in $(seq 1 120); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
  case "$code" in
    200|301|302|303|307|308)
      ready=1
      break
      ;;
  esac
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the photo gallery app did not start" >&2; exit 1; fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin URL: https://$CJ_HOSTNAME/
Admin username: admin
Admin password: $ADMIN_PASS
Setup: sign in, create your first album and upload your photos. Share the gallery address with friends and family.
Database password: $DB_PASS
EOF
