#!/bin/bash
apt-get update
apt-get install -y python3-flask gunicorn curl
RUNTIME=/opt/cj-python-runtime
SITE=/opt/cj-python-site
mkdir -p "$RUNTIME" "$SITE"

# The site folder is declared in app.json and can be mapped to a server volume
# or host share. Keep user files when a mapped folder already contains a site.
if [ ! -f "$SITE/index.html" ] && [ ! -f "$SITE/app.py" ]; then
  cat > "$SITE/index.html" <<HTML
<!doctype html>
<html><head><meta charset="utf-8"><title>$CJ_HOSTNAME</title></head>
<body style="font-family:system-ui,sans-serif;max-width:760px;margin:4rem auto;padding:0 1rem">
<h1>It works</h1>
<p>Python website on <strong>$CJ_HOSTNAME</strong>.</p>
<p>Put <code>index.html</code> and static files in <code>/opt/cj-python-site</code>,
or add a Flask <code>app.py</code> there.</p>
</body></html>
HTML
fi

cat > "$RUNTIME/source_dir.py" <<'PY'
"""Resolve the editable website source directory.

/opt/cj-python-site is the declared app folder and the primary source. Mounts
created with an older release may still target another folder listed in
/run/cj-config/mounts.json; those are checked after the declared folder.
"""
import json
import os

MOUNTS_CONFIG = os.environ.get("CJ_MOUNTS_CONFIG", "/run/cj-config/mounts.json")
SITE_DIR = os.environ.get("CJ_SITE_DIR", "/opt/cj-python-site")


def mounted_targets():
    targets = []
    if SITE_DIR.startswith("/") and os.path.isdir(SITE_DIR):
        targets.append(SITE_DIR)
    try:
        with open(MOUNTS_CONFIG, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        payload = {}
    for mount in payload.get("mounts", []) or []:
        target = str(mount.get("target") or "").strip()
        if target.startswith("/") and target not in targets and os.path.isdir(target):
            targets.append(target)
    return targets


def app_source():
    """Directory with a user Flask app.py, when one is available."""
    for target in mounted_targets():
        if os.path.isfile(os.path.join(target, "app.py")):
            return target
    return None


def content_source():
    """Directory with static website content (index.html), when available."""
    for target in mounted_targets():
        if os.path.isfile(os.path.join(target, "index.html")):
            return target
    return None
PY

cat > "$RUNTIME/app.py" <<'PY'
import os

from flask import Flask, abort, send_from_directory

from source_dir import content_source

app = Flask(__name__)
HOSTNAME = os.environ.get("CJ_HOSTNAME", "localhost")
SITE_DIR = os.environ.get("CJ_SITE_DIR", "/opt/cj-python-site")
DEFAULT_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'><title>" + HOSTNAME + "</title></head>"
    "<body style='font-family:system-ui,sans-serif;max-width:760px;margin:4rem auto;padding:0 1rem'>"
    "<h1>It works</h1><p>Python website on <strong>" + HOSTNAME + "</strong>.</p>"
    "<p>Add <code>index.html</code> or a Flask <code>app.py</code> to "
    "<code>" + SITE_DIR + "</code>.</p></body></html>"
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

cat > "$RUNTIME/run.sh" <<'RUN'
#!/bin/bash
set -Eeuo pipefail
RUNTIME=/opt/cj-python-runtime
SITE=/opt/cj-python-site
export CJ_SITE_DIR="$SITE"
SOURCE="$(cd "$RUNTIME" && python3 -c 'from source_dir import app_source; print(app_source() or "")')"
if [ -n "$SOURCE" ] && [ -f "$SOURCE/app.py" ]; then
  cd "$SOURCE"
  exec /usr/bin/gunicorn --bind 0.0.0.0:80 --workers 2 app:app
fi
cd "$RUNTIME"
exec /usr/bin/gunicorn --bind 0.0.0.0:80 --workers 2 app:app
RUN
chmod 755 "$RUNTIME/run.sh"

cat > /etc/systemd/system/cj-python-site.service <<UNIT
[Unit]
Description=cj-python-site
After=network-online.target cj-shares.service
Wants=network-online.target cj-shares.service

[Service]
WorkingDirectory=$RUNTIME
Environment=CJ_HOSTNAME=$CJ_HOSTNAME
Environment=CJ_SITE_DIR=$SITE
ExecStart=$RUNTIME/run.sh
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
Website source: $SITE (index.html and static files, or a Flask app.py)
Runtime: $RUNTIME
Service: cj-python-site
EOF
