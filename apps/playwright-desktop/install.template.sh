#!/bin/bash
set -Eeuo pipefail

export DEBIAN_FRONTEND=noninteractive

APP_HOME=/opt/cj-playwright-desktop
APP_CODE="$APP_HOME/app"
VENV="$APP_HOME/venv"
BROWSERS="$APP_HOME/ms-playwright"
SESSION_ROOT=/var/lib/cj-playwright-desktop
USER_FILES_ROOT=/mnt/user-volume
DATA_DIR=$SESSION_ROOT/data
TESTS_DIR=$SESSION_ROOT/tests
LEGACY_TESTS_DIR=/var/lib/cj-playwright-desktop-tests
RUNNER_HOME=/var/lib/cj-playwright-runner
CONF_DIR=/etc/cj-playwright-desktop
APP_USER=cj-playwright-desktop
RUNNER_USER=cj-playwright-runner
RUNS_GROUP=cj-playwright-runs
SERVICE_NAME=cj-playwright-desktop
GEOMETRY="${DESKTOP_GEOMETRY:-1600x900}"
XAUTH="$DATA_DIR/xauthority"
VNC_PASS_FILE="$CONF_DIR/vncpasswd"
CJ_HOSTNAME="${CJ_HOSTNAME:-localhost}"
USAGE_FILE="${USAGE_FILE:-$CONF_DIR/usage.txt}"

API_TOKEN="${API_TOKEN:-pwdesk_$(openssl rand -hex 20)}"
if [ "${#API_TOKEN}" -lt 16 ]; then
  echo "API_TOKEN must contain at least 16 characters." >&2
  exit 1
fi

VNC_AUTH_DISABLED=0
if [ "${VNC_PASSWORD:-}" = "disabled" ]; then
  VNC_AUTH_DISABLED=1
  VNC_PASSWORD=""
else
  if [ -z "${VNC_PASSWORD:-}" ]; then
    VNC_PASSWORD="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | cut -c1-8)"
  fi
  if [ "${#VNC_PASSWORD}" -gt 8 ]; then
    VNC_PASSWORD="${VNC_PASSWORD:0:8}"
  fi
  if ! [[ "$VNC_PASSWORD" =~ ^[A-Za-z0-9]{6,8}$ ]]; then
    echo "VNC_PASSWORD must be 6-8 letters or digits (the VNC protocol limit is 8), or the literal 'disabled'." >&2
    exit 1
  fi
fi

if [ -z "${AI_API_KEY:-}" ]; then
  echo "AI_API_KEY is required for the OpenAI-compatible provider." >&2
  exit 1
fi
EFF_AI_BASE_URL="${AI_BASE_URL:-https://api.deepseek.com/v1}"
EFF_AI_API_KEY="$AI_API_KEY"
EFF_AI_MODEL="${AI_MODEL:-deepseek-flash}"
BROWSER_AUTOSTART="${BROWSER_AUTOSTART:-true}"
PUBLIC_URL="${PUBLIC_URL:-https://$CJ_HOSTNAME}"
CONNECT_TOKEN="${CONNECT_TOKEN:-pwconn_$(openssl rand -hex 24)}"
if [ "${#CONNECT_TOKEN}" -lt 16 ]; then
  echo "CONNECT_TOKEN must contain at least 16 characters." >&2
  exit 1
fi
CONNECT_PASSWORD="${CONNECT_PASSWORD:-$(openssl rand -base64 32 | tr -dc 'A-Za-z0-9' | cut -c1-20)}"
if [ "${#CONNECT_PASSWORD}" -lt 8 ] || [[ "$CONNECT_PASSWORD" == *$'\n'* ]] || [[ "$CONNECT_PASSWORD" == *$'\r'* ]]; then
  echo "CONNECT_PASSWORD must contain at least 8 characters and no newlines." >&2
  exit 1
fi
CONNECT_PORT="${CONNECT_PORT:-9333}"
if ! [[ "$CONNECT_PORT" =~ ^[0-9]+$ ]] || [ "$CONNECT_PORT" -lt 1024 ] || [ "$CONNECT_PORT" -gt 65535 ]; then
  echo "CONNECT_PORT must be a TCP port between 1024 and 65535." >&2
  exit 1
fi
CONNECT_PROXY_PORT="${CONNECT_PROXY_PORT:-9334}"
if ! [[ "$CONNECT_PROXY_PORT" =~ ^[0-9]+$ ]] || [ "$CONNECT_PROXY_PORT" -lt 1024 ] || [ "$CONNECT_PROXY_PORT" -gt 65535 ]; then
  echo "CONNECT_PROXY_PORT must be a TCP port between 1024 and 65535." >&2
  exit 1
fi
if [ "$CONNECT_PROXY_PORT" = "$CONNECT_PORT" ]; then
  echo "CONNECT_PROXY_PORT must differ from CONNECT_PORT." >&2
  exit 1
fi
VNC_USAGE="disabled (no VNC authentication)"
if [ "$VNC_AUTH_DISABLED" -eq 0 ]; then
  VNC_USAGE="$VNC_PASSWORD"
fi

for unit in \
  cj-playwright-desktop.service \
  cj-playwright-session.service \
  cj-playwright-novnc.service \
  cj-playwright-x11vnc.service \
  cj-playwright-kde.service \
  cj-playwright-xvfb.service; do
  systemctl stop "$unit" 2>/dev/null || true
done
systemctl disable --now cj-landing.service 2>/dev/null || true

apt-get update
# KDE and Playwright unpack thousands of files. The engine's app-install
# monitor has a 30-minute budget, so trade crash durability during this
# one-time setup for a much faster install.
apt-get install -y --no-install-recommends -o Acquire::Languages=none eatmydata
FAST=()
if command -v eatmydata >/dev/null; then
  FAST=(eatmydata)
fi
"${FAST[@]}" apt-get install -y --no-install-recommends \
  -o 'DPkg::Options::=--force-unsafe-io' \
  -o Acquire::Languages=none \
  kde-plasma-desktop kwin-x11 \
  xvfb x11vnc xauth x11-utils x11-xkb-utils xkb-data \
  novnc websockify nginx \
  python3 python3-venv python3-pip \
  curl ca-certificates openssl sudo openssh-client \
  dbus dbus-x11 xdg-utils \
  fonts-dejavu-core fonts-liberation fonts-noto-color-emoji \
  libatomic1 libgl1 libegl1 libgl1-mesa-dri

if ! getent group "$RUNS_GROUP" >/dev/null; then
  groupadd --system "$RUNS_GROUP"
fi
if ! getent group "$APP_USER" >/dev/null; then
  groupadd --system "$APP_USER"
fi
if ! getent group "$RUNNER_USER" >/dev/null; then
  groupadd --system "$RUNNER_USER"
fi
if ! id -u "$APP_USER" >/dev/null 2>&1; then
  useradd --system --gid "$APP_USER" --home-dir "$DATA_DIR" --no-create-home --shell /usr/sbin/nologin \
    --groups "$RUNS_GROUP" "$APP_USER"
fi
if ! id -u "$RUNNER_USER" >/dev/null 2>&1; then
  useradd --system --gid "$RUNNER_USER" --home-dir "$RUNNER_HOME" --no-create-home --shell /usr/sbin/nologin \
    --groups "$RUNS_GROUP" "$RUNNER_USER"
fi
usermod --home "$DATA_DIR" --shell /usr/sbin/nologin --groups "$RUNS_GROUP" "$APP_USER"
usermod --home "$RUNNER_HOME" --shell /usr/sbin/nologin --groups "$RUNS_GROUP" "$RUNNER_USER"

install -d -m 755 "$APP_HOME" "$APP_HOME/bin" "$APP_CODE"
install -d -m 755 "$USER_FILES_ROOT"
install -d -m 711 -o "$APP_USER" -g "$APP_USER" "$SESSION_ROOT"
if [ ! -d "$DATA_DIR" ]; then
  install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR"
  find "$SESSION_ROOT" -mindepth 1 -maxdepth 1 \
    ! -name data ! -name tests ! -name lost+found \
    -exec mv -t "$DATA_DIR" {} +
fi
if [ -d "$LEGACY_TESTS_DIR" ]; then
  install -d -m 2770 -o "$APP_USER" -g "$RUNS_GROUP" "$TESTS_DIR"
  cp -a "$LEGACY_TESTS_DIR"/. "$TESTS_DIR"/ 2>/dev/null || true
  rm -rf "$LEGACY_TESTS_DIR"
fi
install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR"
install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR/run"
install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR/.config"
install -d -m 700 -o "$RUNNER_USER" -g "$RUNNER_USER" "$RUNNER_HOME"
install -d -m 2770 -o "$APP_USER" -g "$RUNS_GROUP" "$TESTS_DIR"
chown -R "$APP_USER:$APP_USER" "$DATA_DIR"
chown -R "$APP_USER:$RUNS_GROUP" "$TESTS_DIR"
chown "$APP_USER:$APP_USER" "$SESSION_ROOT"
chmod 711 "$SESSION_ROOT"
chmod 700 "$DATA_DIR"
chmod 2770 "$TESTS_DIR"
find "$TESTS_DIR" -type d -exec chmod g+s {} +

rm -rf "$APP_CODE"
install -d -m 755 "$APP_CODE"

base64 -d <<'PAYLOAD' | tar -xz -C "$APP_CODE"
__PAYLOAD__
PAYLOAD

if [ ! -x "$VENV/bin/python" ]; then
  python3 -m venv "$VENV"
fi
export PIP_DISABLE_PIP_VERSION_CHECK=1
"${FAST[@]}" "$VENV/bin/python" -m pip install --no-cache-dir --upgrade pip wheel
"${FAST[@]}" "$VENV/bin/python" -m pip install --no-cache-dir uv==0.14.0
if ! UV_NO_CACHE=1 "${FAST[@]}" "$VENV/bin/uv" pip install --python "$VENV/bin/python" -r "$APP_CODE/requirements.txt"; then
  echo "uv could not install the Python packages; falling back to pip." >&2
  "${FAST[@]}" "$VENV/bin/python" -m pip install --no-cache-dir -r "$APP_CODE/requirements.txt"
fi

install -d -m 755 "$BROWSERS"
PLAYWRIGHT_BROWSERS_PATH="$BROWSERS" "${FAST[@]}" "$VENV/bin/python" -m playwright install --with-deps \
  chromium firefox webkit
if ! PLAYWRIGHT_BROWSERS_PATH="$BROWSERS" "${FAST[@]}" "$VENV/bin/python" -m playwright install --with-deps \
  chrome msedge; then
  echo "Warning: Google Chrome or Microsoft Edge could not be installed; those browser choices will be unavailable." >&2
fi
chmod -R a+rX "$BROWSERS"

install -d -m 755 "$CONF_DIR"
chmod 755 "$CONF_DIR"

escape_env_value() {
  local value="$1"
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  printf '%s' "$value"
}
{
  printf 'API_TOKEN="%s"\n' "$(escape_env_value "$API_TOKEN")"
  printf 'PUBLIC_URL="%s"\n' "$(escape_env_value "$PUBLIC_URL")"
  printf 'AI_BASE_URL="%s"\n' "$(escape_env_value "$EFF_AI_BASE_URL")"
  printf 'AI_API_KEY="%s"\n' "$(escape_env_value "$EFF_AI_API_KEY")"
  printf 'AI_MODEL="%s"\n' "$(escape_env_value "$EFF_AI_MODEL")"
  printf 'AGENT_FLASH_MODE="%s"\n' "$(escape_env_value "${AGENT_FLASH_MODE:-true}")"
  printf 'VNC_PASSWORD="%s"\n' "$(escape_env_value "$VNC_PASSWORD")"
  printf 'BROWSER_HEADLESS="false"\n'
  printf 'BROWSER_AUTOSTART="%s"\n' "$(escape_env_value "$BROWSER_AUTOSTART")"
  printf 'BROWSER_CDP_URL="%s"\n' "$(escape_env_value "${BROWSER_CDP_URL:-}")"
  printf 'CONNECT_TOKEN="%s"\n' "$(escape_env_value "$CONNECT_TOKEN")"
  printf 'CONNECT_PASSWORD="%s"\n' "$(escape_env_value "$CONNECT_PASSWORD")"
  printf 'CONNECT_PORT="%s"\n' "$(escape_env_value "$CONNECT_PORT")"
  printf 'CONNECT_PROXY_PORT="%s"\n' "$(escape_env_value "$CONNECT_PROXY_PORT")"
  printf 'CONNECT_ENABLED="%s"\n' "$(escape_env_value "${CONNECT_ENABLED:-true}")"
  printf 'DATA_DIR="%s"\n' "$(escape_env_value "$DATA_DIR")"
  printf 'TESTS_DIR="%s"\n' "$(escape_env_value "$TESTS_DIR")"
  printf 'TEST_RUNNER_USER="%s"\n' "$(escape_env_value "$RUNNER_USER")"
  printf 'TEST_RUNNER_COMMAND="%s"\n' "$(escape_env_value "$APP_HOME/bin/run-test")"
  printf 'PLAYWRIGHT_BROWSERS_PATH="%s"\n' "$(escape_env_value "$BROWSERS")"
} > "$CONF_DIR/app.env"
chown root:root "$CONF_DIR/app.env"
chmod 600 "$CONF_DIR/app.env"

cat > "$APP_HOME/bin/run-test" <<'RUNNER'
#!/bin/bash
set -Eeuo pipefail
umask 022

job_id="${1:?test job id required}"
attempt="${2:?attempt number required}"
browser="${3:-chromium}"
case "$job_id" in
  *[!A-Za-z0-9_-]*|'') echo "invalid job id" >&2; exit 64 ;;
esac
case "$attempt" in
  *[!0-9]*|'') echo "invalid attempt number" >&2; exit 64 ;;
esac
case "$browser" in
  chromium) pytest_browser=(--browser=chromium) ;;
  chrome) pytest_browser=(--browser=chromium --browser-channel=chrome) ;;
  msedge) pytest_browser=(--browser=chromium --browser-channel=msedge) ;;
  firefox) pytest_browser=(--browser=firefox) ;;
  webkit) pytest_browser=(--browser=webkit) ;;
  *) echo "unsupported test browser" >&2; exit 64 ;;
esac

JOB_ROOT=/var/lib/cj-playwright-desktop/tests
JOB_DIR="$JOB_ROOT/$job_id"
if [ ! -f "$JOB_DIR/test_playwright.py" ]; then
  echo "generated test file is missing" >&2
  exit 66
fi

cd "$JOB_DIR"
export HOME=/var/lib/cj-playwright-runner
export XDG_CACHE_HOME="$HOME/.cache"
export XDG_CONFIG_HOME="$HOME/.config"
export XDG_RUNTIME_DIR="$HOME/run"
mkdir -p "$HOME/.cache" "$HOME/.config" "$HOME/run"
chmod 700 "$HOME/run"
export TMPDIR="$JOB_DIR/tmp"
mkdir -p "$TMPDIR"
export PLAYWRIGHT_BROWSERS_PATH=/opt/cj-playwright-desktop/ms-playwright
export PYTHONDONTWRITEBYTECODE=1
export CI=1
export ARTIFACT_DIR="$JOB_DIR/attempt-$attempt"
mkdir -p "$ARTIFACT_DIR"

exec /opt/cj-playwright-desktop/venv/bin/python -m pytest -q -p no:cacheprovider \
  test_playwright.py \
  "${pytest_browser[@]}" \
  --output="$ARTIFACT_DIR" \
  --tracing=retain-on-failure \
  --video=retain-on-failure \
  --screenshot=only-on-failure
RUNNER
chown root:root "$APP_HOME/bin/run-test"
chmod 755 "$APP_HOME/bin/run-test"

cat > /etc/sudoers.d/cj-playwright-desktop <<'SUDOERS'
Defaults:cj-playwright-desktop !requiretty
cj-playwright-desktop ALL=(cj-playwright-runner) NOPASSWD: /opt/cj-playwright-desktop/bin/run-test *
cj-playwright-desktop ALL=(root) NOPASSWD: /opt/cj-playwright-desktop/bin/set-vnc-auth
SUDOERS
chmod 440 /etc/sudoers.d/cj-playwright-desktop
visudo -cf /etc/sudoers.d/cj-playwright-desktop >/dev/null

cat > "$DATA_DIR/.config/kscreenlockerrc" <<'KDE'
[Daemon]
Autolock=false
LockOnResume=false
KDE
cat > "$DATA_DIR/.config/kwinrc" <<'KDE'
[Compositing]
Enabled=false
KDE
cat > "$DATA_DIR/.config/kwalletrc" <<'KDE'
[Wallet]
Enabled=false
KDE
chown -R "$APP_USER:$APP_USER" "$DATA_DIR/.config"

if [ ! -s "$XAUTH" ]; then
  COOKIE="$(openssl rand -hex 16)"
  runuser -u "$APP_USER" -- /usr/bin/xauth -f "$XAUTH" add ":1" . "$COOKIE"
fi
chown "$APP_USER:$APP_USER" "$XAUTH"
chmod 600 "$XAUTH"

if [ "$VNC_AUTH_DISABLED" -eq 1 ]; then
  install -m 644 /dev/null "$CONF_DIR/vnc-auth-disabled"
else
  /usr/bin/x11vnc -storepasswd "$VNC_PASSWORD" "$VNC_PASS_FILE" >/dev/null 2>&1
  chown "$APP_USER:$APP_USER" "$VNC_PASS_FILE"
  chmod 600 "$VNC_PASS_FILE"
  rm -f "$CONF_DIR/vnc-auth-disabled"
fi

cat > "$APP_HOME/bin/start-x11vnc" <<'START_X11VNC'
#!/bin/bash
set -Eeuo pipefail

COMMON=(
  /usr/bin/x11vnc
  -display :1
  -auth /var/lib/cj-playwright-desktop/data/xauthority
  -forever
  -shared
  -loop
  -noxdamage
  -xkb
  -repeat
  -localhost
  -rfbport 5901
  -quiet
)

if [ -e /etc/cj-playwright-desktop/vnc-auth-disabled ]; then
  exec "${COMMON[@]}" -nopw
fi
exec "${COMMON[@]}" -rfbauth /etc/cj-playwright-desktop/vncpasswd
START_X11VNC
chown root:root "$APP_HOME/bin/start-x11vnc"
chmod 755 "$APP_HOME/bin/start-x11vnc"

cat > "$APP_HOME/bin/set-vnc-auth" <<'SET_VNC_AUTH'
#!/bin/bash
set -Eeuo pipefail
umask 077

CONF_DIR=/etc/cj-playwright-desktop
APP_USER=cj-playwright-desktop
PASS_FILE="$CONF_DIR/vncpasswd"
DISABLED_FILE="$CONF_DIR/vnc-auth-disabled"

mode=""
IFS= read -r mode || true
case "$mode" in
  disabled)
    install -m 644 /dev/null "$DISABLED_FILE"
    ;;
  password)
    password=""
    IFS= read -r password || true
    if ! [[ "$password" =~ ^[A-Za-z0-9]{6,8}$ ]]; then
      echo "The VNC password must be 6-8 letters or digits." >&2
      exit 64
    fi
    tmp="$(mktemp)"
    trap 'rm -f "$tmp"' EXIT
    /usr/bin/x11vnc -storepasswd "$password" "$tmp" >/dev/null 2>&1
    install -m 600 -o "$APP_USER" -g "$APP_USER" "$tmp" "$PASS_FILE"
    rm -f "$DISABLED_FILE"
    ;;
  *)
    echo "Expected 'password' or 'disabled' on stdin." >&2
    exit 64
    ;;
esac

systemctl restart cj-playwright-x11vnc.service
for _ in $(seq 1 30); do
  if systemctl is-active --quiet cj-playwright-x11vnc.service; then
    exit 0
  fi
  sleep 1
done
echo "x11vnc did not become active." >&2
exit 1
SET_VNC_AUTH
chown root:root "$APP_HOME/bin/set-vnc-auth"
chmod 755 "$APP_HOME/bin/set-vnc-auth"

cat > "$APP_HOME/bin/prepare-session" <<'PREPARE_SESSION'
#!/bin/bash
set -Eeuo pipefail

SESSION_ROOT=/var/lib/cj-playwright-desktop
USER_FILES_ROOT=/mnt/user-volume
DATA_DIR="$SESSION_ROOT/data"
TESTS_DIR="$SESSION_ROOT/tests"
APP_USER=cj-playwright-desktop
RUNS_GROUP=cj-playwright-runs
APP_UID="$(id -u "$APP_USER")"

install -d -m 711 -o "$APP_USER" -g "$APP_USER" "$SESSION_ROOT"
install -d -m 755 "$USER_FILES_ROOT"
if [ "$(stat -c '%u' "$SESSION_ROOT")" != "$APP_UID" ]; then
  chown -R "$APP_USER:$APP_USER" "$SESSION_ROOT"
fi
install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR"
if [ "$(stat -c '%u' "$DATA_DIR")" != "$APP_UID" ]; then
  chown -R "$APP_USER:$APP_USER" "$DATA_DIR"
fi
install -d -m 2770 -o "$APP_USER" -g "$RUNS_GROUP" "$TESTS_DIR"

chown "$APP_USER:$APP_USER" "$SESSION_ROOT"
chmod 711 "$SESSION_ROOT"
chmod 700 "$DATA_DIR"
chown -R "$APP_USER:$RUNS_GROUP" "$TESTS_DIR"
chmod 2770 "$TESTS_DIR"
chmod -R g+rwX "$TESTS_DIR"
find "$TESTS_DIR" -type d -exec chmod g+s {} +

install -d -m 700 -o "$APP_USER" -g "$APP_USER" "$DATA_DIR/run" "$DATA_DIR/.config"
if [ ! -s "$DATA_DIR/xauthority" ]; then
  cookie="$(openssl rand -hex 16)"
  runuser -u "$APP_USER" -- /usr/bin/xauth -f "$DATA_DIR/xauthority" add ":1" . "$cookie"
fi
chown "$APP_USER:$APP_USER" "$DATA_DIR/xauthority"
chmod 600 "$DATA_DIR/xauthority"

if [ ! -f "$DATA_DIR/.config/kscreenlockerrc" ]; then
  cat > "$DATA_DIR/.config/kscreenlockerrc" <<'KDE'
[Daemon]
Autolock=false
LockOnResume=false
KDE
fi
if [ ! -f "$DATA_DIR/.config/kwinrc" ]; then
  cat > "$DATA_DIR/.config/kwinrc" <<'KDE'
[Compositing]
Enabled=false
KDE
fi
if [ ! -f "$DATA_DIR/.config/kwalletrc" ]; then
  cat > "$DATA_DIR/.config/kwalletrc" <<'KDE'
[Wallet]
Enabled=false
KDE
fi
chown -R "$APP_USER:$APP_USER" "$DATA_DIR/.config"
chmod 700 "$DATA_DIR/.config"
PREPARE_SESSION
chown root:root "$APP_HOME/bin/prepare-session"
chmod 755 "$APP_HOME/bin/prepare-session"

cat > /etc/systemd/system/cj-playwright-session.service <<'UNIT'
[Unit]
Description=Prepare Playwright Desktop session storage
After=local-fs.target cj-shares.service
Wants=cj-shares.service
Before=cj-playwright-xvfb.service cj-playwright-kde.service cj-playwright-x11vnc.service cj-playwright-novnc.service cj-playwright-desktop.service

[Service]
Type=oneshot
ExecStart=/opt/cj-playwright-desktop/bin/prepare-session
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/cj-playwright-xvfb.service <<'UNIT'
[Unit]
Description=Playwright Desktop virtual X display
After=network.target cj-playwright-session.service
Requires=cj-playwright-session.service

[Service]
Type=simple
User=cj-playwright-desktop
Group=cj-playwright-desktop
UMask=0077
Environment=HOME=/var/lib/cj-playwright-desktop/data
ExecStartPre=-/bin/rm -f /tmp/.X11-unix/X1 /tmp/.X1-lock
ExecStart=/usr/bin/Xvfb :1 -screen 0 1600x900x24 -auth /var/lib/cj-playwright-desktop/data/xauthority -nolisten tcp -noreset -dpi 96
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/cj-playwright-kde.service <<'UNIT'
[Unit]
Description=Playwright Desktop KDE Plasma session
After=cj-playwright-xvfb.service cj-playwright-session.service
Requires=cj-playwright-xvfb.service

[Service]
Type=simple
User=cj-playwright-desktop
Group=cj-playwright-desktop
UMask=0077
Environment=HOME=/var/lib/cj-playwright-desktop/data
Environment=DISPLAY=:1
Environment=XAUTHORITY=/var/lib/cj-playwright-desktop/data/xauthority
Environment=XDG_RUNTIME_DIR=/var/lib/cj-playwright-desktop/data/run
Environment=XDG_SESSION_TYPE=x11
Environment=XDG_SESSION_DESKTOP=KDE
Environment=XDG_CURRENT_DESKTOP=KDE
Environment=DESKTOP_SESSION=plasma
Environment=KDE_FULL_SESSION=true
Environment=KDE_SESSION_VERSION=5
Environment=QT_QPA_PLATFORM=xcb
ExecStartPre=/usr/bin/timeout 30 /bin/sh -c 'until [ -S /tmp/.X11-unix/X1 ]; do sleep 1; done'
ExecStart=/usr/bin/env -u DBUS_SESSION_BUS_ADDRESS -u SESSION_MANAGER /usr/bin/dbus-run-session -- /usr/bin/startplasma-x11
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/cj-playwright-x11vnc.service <<'UNIT'
[Unit]
Description=Playwright Desktop x11vnc server
After=cj-playwright-xvfb.service cj-playwright-session.service
Requires=cj-playwright-xvfb.service

[Service]
Type=simple
User=cj-playwright-desktop
Group=cj-playwright-desktop
UMask=0077
ExecStartPre=/usr/bin/timeout 30 /bin/sh -c 'until [ -S /tmp/.X11-unix/X1 ]; do sleep 1; done'
ExecStart=/opt/cj-playwright-desktop/bin/start-x11vnc
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/cj-playwright-novnc.service <<'UNIT'
[Unit]
Description=Playwright Desktop noVNC websocket gateway
After=cj-playwright-x11vnc.service
Requires=cj-playwright-x11vnc.service

[Service]
Type=simple
ExecStart=/usr/bin/websockify --web=/usr/share/novnc 127.0.0.1:6080 127.0.0.1:5901
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/cj-playwright-desktop.service <<'UNIT'
[Unit]
Description=Playwright Desktop API
After=cj-playwright-xvfb.service cj-playwright-kde.service cj-playwright-session.service
Requires=cj-playwright-xvfb.service
Wants=cj-playwright-kde.service

[Service]
Type=simple
User=cj-playwright-desktop
Group=cj-playwright-desktop
UMask=0077
WorkingDirectory=/opt/cj-playwright-desktop/app
Environment=HOME=/var/lib/cj-playwright-desktop/data
Environment=DISPLAY=:1
Environment=XAUTHORITY=/var/lib/cj-playwright-desktop/data/xauthority
Environment=XDG_RUNTIME_DIR=/var/lib/cj-playwright-desktop/data/run
Environment=PLAYWRIGHT_BROWSERS_PATH=/opt/cj-playwright-desktop/ms-playwright
# The session volume is a 9p share, where dconf's shared-memory backend fails
# to mmap and aborts Chromium on launch. Keep GSettings in memory instead.
Environment=GSETTINGS_BACKEND=memory
EnvironmentFile=/etc/cj-playwright-desktop/app.env
ExecStartPre=/usr/bin/timeout 30 /bin/sh -c 'until [ -S /tmp/.X11-unix/X1 ]; do sleep 1; done'
ExecStart=/opt/cj-playwright-desktop/venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000
Restart=always
RestartSec=3
TimeoutStopSec=30
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/nginx/sites-available/cj-playwright-desktop <<'NGINX'
map $http_x_forwarded_proto $forwarded_proto {
    default $http_x_forwarded_proto;
    "" $scheme;
}

server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;

    client_max_body_size 64m;

    location = /vnc {
        return 302 /vnc/vnc.html?autoconnect=true&resize=scale;
    }

    location = /websockify {
        proxy_pass http://127.0.0.1:6080;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_read_timeout 43200s;
        proxy_send_timeout 43200s;
        proxy_buffering off;
    }

    location /vnc/ {
        proxy_pass http://127.0.0.1:6080/;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 43200s;
        proxy_send_timeout 43200s;
        proxy_buffering off;
    }

    location /v1/connect/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $forwarded_proto;
        proxy_read_timeout 43200s;
        proxy_send_timeout 43200s;
        proxy_buffering off;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $forwarded_proto;
        proxy_read_timeout 900s;
        proxy_send_timeout 900s;
        proxy_buffering off;
    }
}
NGINX

ln -sf /etc/nginx/sites-available/cj-playwright-desktop /etc/nginx/sites-enabled/cj-playwright-desktop
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable nginx
systemctl restart nginx

systemctl disable --now sddm 2>/dev/null || true
systemctl daemon-reload
systemctl enable --now cj-playwright-session.service
systemctl enable --now cj-playwright-xvfb.service
for _ in $(seq 1 30); do
  [ -S /tmp/.X11-unix/X1 ] && break
  sleep 1
done
if [ ! -S /tmp/.X11-unix/X1 ]; then
  echo "The virtual X display did not start." >&2
  journalctl -u cj-playwright-xvfb.service -n 80 --no-pager >&2 || true
  exit 1
fi

if ! systemctl enable --now cj-playwright-kde.service; then
  echo "The KDE session failed to start." >&2
  journalctl -u cj-playwright-kde.service -n 120 --no-pager >&2 || true
  exit 1
fi
sleep 5
if ! systemctl is-active --quiet cj-playwright-kde.service; then
  echo "The KDE session failed to start." >&2
  journalctl -u cj-playwright-kde.service -n 120 --no-pager >&2 || true
  exit 1
fi

systemctl enable --now cj-playwright-x11vnc.service
systemctl enable --now cj-playwright-novnc.service
systemctl enable --now cj-playwright-desktop.service
systemctl reload nginx

for _ in $(seq 1 90); do
  if curl -fsS --max-time 2 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
if ! curl -fsS --max-time 2 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  echo "The Playwright Desktop API did not become ready." >&2
  journalctl -u "$SERVICE_NAME.service" -n 160 --no-pager >&2 || true
  exit 1
fi
for _ in $(seq 1 30); do
  if curl -fsS --max-time 2 http://127.0.0.1/vnc/vnc.html >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
if ! curl -fsS --max-time 2 http://127.0.0.1/vnc/vnc.html >/dev/null 2>&1; then
  echo "noVNC did not become reachable through nginx." >&2
  journalctl -u cj-playwright-novnc.service -n 80 --no-pager >&2 || true
  exit 1
fi

cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Desktop (noVNC): https://$CJ_HOSTNAME/vnc/vnc.html?autoconnect=true&resize=scale
VNC password: $VNC_USAGE
VNC password management: authenticated app control panel or PUT /v1/desktop/vnc
Connection guide: https://$CJ_HOSTNAME/connect (HTTP Basic; any username, password below)
Connection guide password: $CONNECT_PASSWORD
Connector token: $CONNECT_TOKEN
Connect (Linux/macOS/ChromeOS/Termux): curl -fsSL https://$CJ_HOSTNAME/scripts/connect.sh | sh -
Connect (Windows PowerShell): irm https://$CJ_HOSTNAME/scripts/connect.ps1 | iex
Connect as proxy (Linux/macOS/ChromeOS/Termux): curl -fsSL "https://$CJ_HOSTNAME/scripts/connect.sh?mode=proxy" | sh -
Connect as proxy (Windows PowerShell): irm "https://$CJ_HOSTNAME/scripts/connect.ps1?mode=proxy" | iex
Connector bridge: 127.0.0.1:$CONNECT_PORT (browser CDP) and 127.0.0.1:$CONNECT_PROXY_PORT (SOCKS5 proxy) on this server
API token: $API_TOKEN
API docs: https://$CJ_HOSTNAME/docs
LLM guide: https://$CJ_HOSTNAME/llms.txt
Model: $EFF_AI_MODEL at $EFF_AI_BASE_URL
Model API key: stored as an engine secret in $CONF_DIR/app.env; this value is not printed
Desktop geometry: $GEOMETRY
Persistent browser: ${BROWSER_AUTOSTART} autostart on display :1; shared by the API, agent and noVNC
Browser connection: managed locally by default; attach VPN/SSH-tunneled browser via PUT /v1/browser/connection
Test runner: $RUNNER_USER via $APP_HOME/bin/run-test (isolated headless browser)
Session root: $SESSION_ROOT
Data: $DATA_DIR
Tests: $TESTS_DIR
Services: cj-playwright-session, cj-playwright-xvfb, cj-playwright-kde, cj-playwright-x11vnc, cj-playwright-novnc, cj-playwright-desktop
EOF

echo "Playwright Desktop installed: https://$CJ_HOSTNAME/"
