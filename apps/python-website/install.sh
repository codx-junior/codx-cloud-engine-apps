#!/bin/bash
apt-get update
apt-get install -y python3-flask gunicorn curl
APP_DIR=/opt/cj-python-site
mkdir -p "$APP_DIR"

# The website source can be the customer's mounted volume folder. The cloud
# engine advertises every mount in /run/cj-config/mounts.json; when no folder is
# mounted we keep serving the bundled /opt/cj-python-site app.
cat > "$APP_DIR/source_dir.py" <<'PY'
"""Resolve the editable website source directory.

The cloud engine mounts customer volume folders under /mnt/... and lists them
in /run/cj-config/mounts.json. A mounted folder that contains a Flask app.py or
an index.html is the website source; /opt/cj-python-site is the fallback.
"""
import json
import os

MOUNTS_CONFIG = os.environ.get("CJ_MOUNTS_CONFIG", "/run/cj-config/mounts.json")
DEFAULT_SOURCE = "/opt/cj-python-site"


def mounted_targets():
    try:
        with open(MOUNTS_CONFIG, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return []
    targets = []
    for mount in payload.get("mounts", []) or []:
        target = str(mount.get("target") or "").strip()
        if target.startswith("/") and target not in targets and os.path.isdir(target):
            targets.append(target)
    return targets


def app_source():
    """Directory with a user Flask app.py, when one is mounted."""
    for target in mounted_targets():
        if os.path.isfile(os.path.join(target, "app.py")):
            return target
    return None


def content_source():
    """Directory with static website content (index.html), when mounted."""
    for target in mounted_targets():
        if os.path.isfile(os.path.join(target, "index.html")):
            return target
    return None
PY

cat > "$APP_DIR/app.py" <<'PY'
import os

from flask import Flask, abort, send_from_directory

from source_dir import content_source

app = Flask(__name__)
HOSTNAME = os.environ.get("CJ_HOSTNAME", "localhost")
DEFAULT_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'><title>" + HOSTNAME + "</title></head>"
    "<body style='font-family:system-ui,sans-serif;max-width:760px;margin:4rem auto;padding:0 1rem'>"
    "<h1>It works</h1><p>Python website on <strong>" + HOSTNAME + "</strong>.</p>"
    "<p>Add <code>index.html</code> or a Flask <code>app.py</code> to the mounted website folder, "
    "or edit <code>/opt/cj-python-site/app.py</code>.</p></body></html>"
)


@app.get("/")
def index():
    source = content_source()
    if source:
        return send_from_directory(source, "index.html")
    return DEFAULT_PAGE


@app.get("/<path:name>")
def files(name):
    source = content_source()
    if not source:
        abort(404)
    return send_from_directory(source, name)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=80)
PY

cat > "$APP_DIR/run.sh" <<'SH'
#!/bin/bash
set -Eeuo pipefail
APP_DIR=/opt/cj-python-site
SOURCE="$(cd "$APP_DIR" && python3 -c 'from source_dir import app_source; print(app_source() or "")')"
if [ -n "$SOURCE" ] && [ -f "$SOURCE/app.py" ]; then
  cd "$SOURCE"
  exec /usr/bin/gunicorn --bind 0.0.0.0:80 --workers 2 app:app
fi
cd "$APP_DIR"
exec /usr/bin/gunicorn --bind 0.0.0.0:80 --workers 2 app:app
SH
chmod 755 "$APP_DIR/run.sh"

cat > /etc/systemd/system/cj-python-site.service <<UNIT
[Unit]
Description=cj-python-site
After=network-online.target cj-shares.service
Wants=network-online.target cj-shares.service

[Service]
WorkingDirectory=$APP_DIR
Environment=CJ_HOSTNAME=$CJ_HOSTNAME
ExecStart=$APP_DIR/run.sh
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now cj-python-site
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1/ >/dev/null 2>&1; then break; fi
  sleep 1
done
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Application directory: /opt/cj-python-site
Web source: the mounted volume folder when present (index.html or Flask app.py)
Service: cj-python-site
EOF
