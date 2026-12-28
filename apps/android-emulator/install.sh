#!/bin/bash
set -Eeuo pipefail

export DEBIAN_FRONTEND=noninteractive

CJ_HOSTNAME="${CJ_HOSTNAME:-$(hostname)}"
USAGE_FILE="${USAGE_FILE:-/var/lib/cj-android/usage.txt}"
CONF_DIR=/etc/cj-android
DATA_DIR=/opt/cj-android/data
CONTAINER_NAME=cj-android
IMAGE="${ANDROID_IMAGE:-budtmo/docker-android:emulator_14.0}"
DEVICE="${EMULATOR_DEVICE:-Samsung Galaxy S10}"
GPU="${EMULATOR_GPU:-swiftshader_indirect}"
DATA_PARTITION="${EMULATOR_DATA_PARTITION:-2048m}"
APPIUM_ENABLED="${APPIUM_ENABLED:-true}"
APPIUM_USER=appium
APPIUM_PASSWORD="${APPIUM_PASSWORD:-}"
VNC_PASSWORD="${VNC_PASSWORD:-}"

if [ ! -c /dev/kvm ]; then
  echo "This app needs /dev/kvm (nested virtualization) on the server." >&2
  exit 1
fi

if ! [[ "$IMAGE" =~ ^budtmo/docker-android:[A-Za-z0-9._-]+$ ]]; then
  echo "ANDROID_IMAGE must be a budtmo/docker-android image tag." >&2
  exit 1
fi

case "$GPU" in
  auto|guest|host|software|swiftshader_indirect|angle_indirect|off) ;;
  *)
    echo "EMULATOR_GPU must be one of auto, guest, host, software, swiftshader_indirect, angle_indirect or off." >&2
    exit 1
    ;;
esac

case "$APPIUM_ENABLED" in
  true|false) ;;
  *)
    echo "APPIUM_ENABLED must be true or false." >&2
    exit 1
    ;;
esac

if ! [[ "$DATA_PARTITION" =~ ^[0-9]+[mMgG]$ ]]; then
  echo "EMULATOR_DATA_PARTITION must be a size such as 2048m or 4g." >&2
  exit 1
fi

if [ -z "$VNC_PASSWORD" ]; then
  VNC_PASSWORD=$(head -c 64 /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-8)
fi
if ! [[ "$VNC_PASSWORD" =~ ^[A-Za-z0-9]{6,8}$ ]]; then
  echo "VNC_PASSWORD must be 6 to 8 letters or digits." >&2
  exit 1
fi

if [ -z "$APPIUM_PASSWORD" ]; then
  APPIUM_PASSWORD=$(head -c 64 /dev/urandom | od -An -tx1 | tr -d ' \n' | cut -c1-24)
fi
if ! [[ "$APPIUM_PASSWORD" =~ ^[A-Za-z0-9._~-]{8,64}$ ]]; then
  echo "APPIUM_PASSWORD must be 8 to 64 letters, digits or . _ ~ - characters." >&2
  exit 1
fi

apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates curl docker.io nginx openssl
systemctl enable --now docker

for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 2
done
if ! docker info >/dev/null 2>&1; then
  echo "Docker did not start." >&2
  systemctl status docker --no-pager >&2 || true
  exit 1
fi

install -d -m 755 "$CONF_DIR" /opt/cj-android /var/lib/cj-android
install -d -m 755 "$DATA_DIR"

# Docker-Android expects its home directory to contain the SDK and its own
# files. A named Docker volume is seeded from the image automatically, but the
# persistent app folder is a bind mount, so copy the image home into it once.
if [ ! -d "$DATA_DIR/docker-android" ] && [ ! -e "$DATA_DIR/.cj-android-seeded" ]; then
  docker pull "$IMAGE"
  seed_container=$(docker create "$IMAGE")
  docker cp "$seed_container:/home/androidusr/." "$DATA_DIR/"
  docker rm -f "$seed_container" >/dev/null
  touch "$DATA_DIR/.cj-android-seeded"
else
  docker pull "$IMAGE"
fi
chown -R 1300:1301 "$DATA_DIR"

umask 077
printf '%s:%s\n' "$APPIUM_USER" "$(openssl passwd -apr1 "$APPIUM_PASSWORD")" > "$CONF_DIR/htpasswd"
chown root:www-data "$CONF_DIR/htpasswd"
chmod 640 "$CONF_DIR/htpasswd"
cat > "$CONF_DIR/app.env" <<EOF
VNC_PASSWORD='$VNC_PASSWORD'
APPIUM_USER='$APPIUM_USER'
APPIUM_PASSWORD='$APPIUM_PASSWORD'
ANDROID_IMAGE='$IMAGE'
EMULATOR_DEVICE='$DEVICE'
EMULATOR_GPU='$GPU'
EOF
umask 022

docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
docker run -d \
  --name "$CONTAINER_NAME" \
  --restart unless-stopped \
  --device /dev/kvm \
  -p 127.0.0.1:6080:6080 \
  -p 127.0.0.1:4723:4723 \
  -p 127.0.0.1:5555:5555 \
  -e VNC_PASSWORD="$VNC_PASSWORD" \
  -e WEB_VNC=true \
  -e APPIUM="$APPIUM_ENABLED" \
  -e EMULATOR_DEVICE="$DEVICE" \
  -e EMULATOR_GPU="$GPU" \
  -e EMULATOR_DATA_PARTITION="$DATA_PARTITION" \
  -v "$DATA_DIR:/home/androidusr" \
  "$IMAGE" >/dev/null

cat > /etc/nginx/sites-available/cj-android <<'NGINX'
map $http_upgrade $cj_android_connection_upgrade {
    default upgrade;
    '' close;
}

server {
    listen 80;
    listen [::]:80;
    server_name _;

    client_max_body_size 512m;

    # Appium's WebDriver API. The emulator's own noVNC screen is protected by
    # its VNC password; this API is protected by HTTP basic auth as well.
    location /appium/ {
        auth_basic "Android Appium";
        auth_basic_user_file /etc/cj-android/htpasswd;
        proxy_pass http://127.0.0.1:4723/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
    }

    location / {
        proxy_pass http://127.0.0.1:6080;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $cj_android_connection_upgrade;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 7d;
    }
}
NGINX

rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/cj-android /etc/nginx/sites-enabled/cj-android
nginx -t
systemctl enable nginx
systemctl restart nginx

screen_ready=0
for _ in $(seq 1 120); do
  if curl -fsS -o /dev/null http://127.0.0.1:6080/ 2>/dev/null; then
    screen_ready=1
    break
  fi
  sleep 2
done
if [ "$screen_ready" -ne 1 ]; then
  echo "The emulator screen did not become reachable." >&2
  docker logs --tail 120 "$CONTAINER_NAME" >&2 || true
  exit 1
fi

booted=0
for _ in $(seq 1 300); do
  if [ "$(docker exec "$CONTAINER_NAME" adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; then
    booted=1
    break
  fi
  sleep 2
done

AP_PASSWORD_LINE="Appium: disabled"
if [ "$APPIUM_ENABLED" = "true" ]; then
  AP_PASSWORD_LINE="Appium: https://$CJ_HOSTNAME/appium/ (HTTP basic auth: $APPIUM_USER / $APPIUM_PASSWORD)"
fi

cat > "$USAGE_FILE" <<EOF
Screen: https://$CJ_HOSTNAME/?autoconnect=true&password=$VNC_PASSWORD
VNC password: $VNC_PASSWORD
$AP_PASSWORD_LINE
ADB: inside the server, docker exec -it $CONTAINER_NAME adb devices (the container also exposes 127.0.0.1:5555)
Android image: $IMAGE
Device: $DEVICE
CPU renderer: $GPU
Emulator data: $DATA_DIR
First boot completed: $([ "$booted" = 1 ] && echo yes || echo no)
EOF
