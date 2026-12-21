#!/bin/bash
set -Eeuo pipefail

APP_HOME=/opt/cj-photo-editor
APP_CODE="$APP_HOME/app"
VENV="$APP_HOME/venv"
MODEL_DIR="$APP_HOME/models"
MODEL_FILE="$MODEL_DIR/face_detection_yunet_2023mar.onnx"
YUNET_URL="https://media.githubusercontent.com/media/opencv/opencv_zoo/f12e12798e8314f7c074a6656816c048dcc95b7a/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
YUNET_SHA256="8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
FACE_LANDMARKER_FILE="$MODEL_DIR/face_landmarker.task"
FACE_LANDMARKER_URL="https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
FACE_LANDMARKER_SHA256="64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"
DATA_DIR=/var/lib/cj-photo-editor
CONF_DIR=/etc/cj-photo-editor
SERVICE_USER=cj-photo-editor
SERVICE_NAME=cj-photo-editor

export DEBIAN_FRONTEND=noninteractive

if [ -z "${AI_API_KEY:-}" ]; then
  echo "AI_API_KEY is required for the EditScript planner." >&2
  exit 1
fi

apt-get update
apt-get install -y python3 python3-venv nginx apache2-utils curl ca-certificates openssl \
  libegl1 libgles2 libgl1 libglib2.0-0t64 libgomp1

systemctl stop "$SERVICE_NAME" 2>/dev/null || true

id -u "$SERVICE_USER" >/dev/null 2>&1 || useradd \
  --system \
  --home-dir "$DATA_DIR" \
  --shell /usr/sbin/nologin \
  "$SERVICE_USER"

install -d -m 755 "$APP_HOME" "$APP_CODE" "$MODEL_DIR"
install -d -m 755 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR"
chown -R "$SERVICE_USER:$SERVICE_USER" "$DATA_DIR"

rm -rf "$APP_CODE"
install -d -m 755 "$APP_CODE"

# The application source is embedded as a base64 tar archive so the app
# definition remains self-contained for the engine's cloud-init deployment.
base64 -d <<'PAYLOAD' | tar -xz -C "$APP_CODE"
__PAYLOAD__
PAYLOAD

# YuNet is an optional, small face detector. If the download fails the service
# starts normally and falls back to OpenCV's bundled Haar cascades.
MODEL_TMP="$MODEL_FILE.tmp"
if curl -fsSL --retry 4 --retry-delay 2 --max-time 120 -o "$MODEL_TMP" "$YUNET_URL" \
  && echo "$YUNET_SHA256  $MODEL_TMP" | sha256sum -c - >/dev/null 2>&1; then
  mv "$MODEL_TMP" "$MODEL_FILE"
  chmod 644 "$MODEL_FILE"
else
  rm -f "$MODEL_TMP"
  echo "WARNING: YuNet model download failed; face detection will use the Haar fallback." >&2
fi

MODEL_TMP="$FACE_LANDMARKER_FILE.tmp"
if curl -fsSL --retry 4 --retry-delay 2 --max-time 180 -o "$MODEL_TMP" "$FACE_LANDMARKER_URL" \
  && echo "$FACE_LANDMARKER_SHA256  $MODEL_TMP" | sha256sum -c - >/dev/null 2>&1; then
  mv "$MODEL_TMP" "$FACE_LANDMARKER_FILE"
  chmod 644 "$FACE_LANDMARKER_FILE"
else
  rm -f "$MODEL_TMP"
  echo "WARNING: MediaPipe face-landmark model download failed; face makeup will be unavailable." >&2
fi

python3 -m venv "$VENV"
"$VENV/bin/pip" install --no-cache-dir --quiet --upgrade pip
"$VENV/bin/pip" install --no-cache-dir --quiet -r "$APP_CODE/requirements.txt"
"$VENV/bin/pip" install --no-cache-dir --quiet --no-deps -r "$APP_CODE/requirements-mediapipe.txt"

install -d -m 700 "$CONF_DIR"
umask 077
{
  printf 'PHOTO_EDITOR_DATA_DIR=%s\n' "$DATA_DIR"
  printf 'PHOTO_EDITOR_YUNET_MODEL=%s\n' "$MODEL_FILE"
  printf 'PHOTO_EDITOR_FACE_LANDMARKER_MODEL=%s\n' "$FACE_LANDMARKER_FILE"
  printf 'AI_BASE_URL=%s\n' "${AI_BASE_URL:-https://api.deepseek.com/v1}"
  printf 'AI_API_KEY=%s\n' "$AI_API_KEY"
  printf 'AI_MODEL=%s\n' "${AI_MODEL:-deepseek-flash}"
  printf 'AI_VISION=%s\n' "${AI_VISION:-1}"
  printf 'AI_TIMEOUT=%s\n' "${AI_TIMEOUT:-60}"
} > "$CONF_DIR/ai.env"
chmod 600 "$CONF_DIR/ai.env"
umask 022

cat > /etc/systemd/system/cj-photo-editor.service <<UNIT
[Unit]
Description=Codx Photo Editor (Phase 2)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$APP_CODE
EnvironmentFile=$CONF_DIR/ai.env
Environment=CJ_APP_VERSION=$CJ_APP_VERSION
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=$VENV/bin/gunicorn --workers 2 --bind 127.0.0.1:8000 --timeout 240 --access-logfile - --error-logfile - app:app
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT

EDITOR_USER=editor
EDITOR_PASSWORD="$(openssl rand -hex 16)"
htpasswd -bc /etc/nginx/.htpasswd-cj-photo-editor "$EDITOR_USER" "$EDITOR_PASSWORD" >/dev/null
chgrp www-data /etc/nginx/.htpasswd-cj-photo-editor
chmod 640 /etc/nginx/.htpasswd-cj-photo-editor

cat > /etc/nginx/sites-available/cj-photo-editor <<'NGINX'
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;
    server_tokens off;
    client_max_body_size 28m;

    auth_basic "Codx Photo Editor";
    auth_basic_user_file /etc/nginx/.htpasswd-cj-photo-editor;

    location = /healthz {
        auth_basic off;
        proxy_pass http://127.0.0.1:8000/healthz;
        proxy_set_header Host $host;
    }

    location = /docs {
        auth_basic off;
        proxy_pass http://127.0.0.1:8000/docs;
        proxy_set_header Host $host;
    }

    location = /docs/ {
        auth_basic off;
        proxy_pass http://127.0.0.1:8000/docs/;
        proxy_set_header Host $host;
    }

    location = /openapi.json {
        auth_basic off;
        proxy_pass http://127.0.0.1:8000/openapi.json;
        proxy_set_header Host $host;
    }

    location = /static/docs.css {
        auth_basic off;
        proxy_pass http://127.0.0.1:8000/static/docs.css;
        proxy_set_header Host $host;
    }

    location = /static/favicon.svg {
        auth_basic off;
        proxy_pass http://127.0.0.1:8000/static/favicon.svg;
        proxy_set_header Host $host;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
NGINX

ln -sf /etc/nginx/sites-available/cj-photo-editor /etc/nginx/sites-enabled/cj-photo-editor
rm -f /etc/nginx/sites-enabled/default
nginx -t

systemctl daemon-reload
systemctl enable --now "$SERVICE_NAME"
systemctl enable --now nginx
systemctl reload nginx

READY=0
for _ in $(seq 1 90); do
  if curl -fsS --max-time 2 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done
if [ "$READY" -ne 1 ]; then
  echo "Photo Editor service did not become ready." >&2
  journalctl -u "$SERVICE_NAME" -n 120 --no-pager >&2 || true
  exit 1
fi

cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Username: $EDITOR_USER
Password: $EDITOR_PASSWORD
API: POST https://$CJ_HOSTNAME/api/v1/edit
Multipart fields: photo=<image file>, request=<text>
Planner: $AI_MODEL at $AI_BASE_URL (OpenAI-compatible, vision setting: $AI_VISION)
Planner API key: stored as an engine secret in $CONF_DIR/ai.env; this value is not printed
Face detection: $( [ -f "$MODEL_FILE" ] && echo "YuNet" || echo "Haar fallback" )
Face makeup: $( [ -f "$FACE_LANDMARKER_FILE" ] && echo "MediaPipe Face Landmarker" || echo "unavailable" )
Jawline refinement: $( [ -f "$FACE_LANDMARKER_FILE" ] && echo "MediaPipe Face Landmarker" || echo "unavailable" )
Operations: auto_tune, face_shadow_lift, face.jawline_refine, makeup.skin_smooth, makeup.lip_tint, makeup.blush, export.instagram_feed
Data: $DATA_DIR/jobs
Service: $SERVICE_NAME
EOF

echo "Photo Editor installed: https://$CJ_HOSTNAME/"
