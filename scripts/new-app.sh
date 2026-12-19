#!/usr/bin/env bash
# Create a new app folder with a valid manifest and a placeholder installer.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

ID=""
NAME=""
CATEGORY="Custom"
DESCRIPTION=""
IMAGE="ubuntu-24.04"
PORT="80"
CPUS="2"
MEMORY="4"
DISK="40"
WEBSITE=""
DOCS=""
TAGS=""
LOGO_URL=""
FORCE=0

usage() {
  cat <<'EOF'
Usage: scripts/new-app.sh --id ID --name NAME [options]

Creates apps/<id>/app.json and apps/<id>/install.sh in the repository.

Required:
  --id ID             lowercase letters, numbers and dashes
  --name NAME         display name (1-80 characters)

Options:
  --category TEXT     default: Custom
  --description TEXT
  --image IMAGE       default: ubuntu-24.04
  --port PORT|none    default: 80
  --cpus N            default: 2
  --memory GB         default: 4
  --disk GB           default: 40
  --website URL
  --docs URL
  --tags a,b,c
  --logo-url URL
  --repo DIR          default: the repository containing this script
  --force             overwrite app.json/install.sh if the app exists
  -h, --help          show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --id) ID="${2:-}"; shift 2 ;;
    --name) NAME="${2:-}"; shift 2 ;;
    --category) CATEGORY="${2:-}"; shift 2 ;;
    --description) DESCRIPTION="${2:-}"; shift 2 ;;
    --image) IMAGE="${2:-}"; shift 2 ;;
    --port) PORT="${2:-}"; shift 2 ;;
    --cpus) CPUS="${2:-}"; shift 2 ;;
    --memory) MEMORY="${2:-}"; shift 2 ;;
    --disk) DISK="${2:-}"; shift 2 ;;
    --website) WEBSITE="${2:-}"; shift 2 ;;
    --docs) DOCS="${2:-}"; shift 2 ;;
    --tags) TAGS="${2:-}"; shift 2 ;;
    --logo-url) LOGO_URL="${2:-}"; shift 2 ;;
    --repo) REPO_DIR="${2:-}"; shift 2 ;;
    --force) FORCE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$ID" || -z "$NAME" ]]; then
  echo "--id and --name are required" >&2
  usage >&2
  exit 2
fi
if [[ ! "$ID" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]]; then
  echo "--id must match [a-z0-9][a-z0-9-]{0,39}" >&2
  exit 2
fi
if [[ -z "$NAME" || ${#NAME} -gt 80 ]]; then
  echo "--name must be 1-80 characters" >&2
  exit 2
fi
if [[ ! "$PORT" =~ ^(none|)$ && ! "$PORT" =~ ^[0-9]+$ ]]; then
  echo "--port must be an integer or 'none'" >&2
  exit 2
fi
if [[ "$PORT" =~ ^[0-9]+$ ]] && { (( PORT < 1 )) || (( PORT > 65535 )); }; then
  echo "--port must be between 1 and 65535" >&2
  exit 2
fi
for pair in "cpus:$CPUS:1:128" "memory:$MEMORY:1:1024" "disk:$DISK:10:10240"; do
  IFS=: read -r key value min max <<<"$pair"
  if [[ ! "$value" =~ ^[0-9]+$ ]] || (( value < min || value > max )); then
    echo "--${key} must be an integer between ${min} and ${max}" >&2
    exit 2
  fi
done
if ! command -v node >/dev/null 2>&1; then
  echo "node is required to write app.json safely" >&2
  exit 1
fi

APP_DIR="$REPO_DIR/apps/$ID"
if [[ -e "$APP_DIR/app.json" && "$FORCE" -ne 1 ]]; then
  echo "apps/$ID already exists; pass --force to overwrite it" >&2
  exit 1
fi
mkdir -p "$APP_DIR"

if [[ "$PORT" == "none" || -z "$PORT" ]]; then
  PORT_JSON="null"
else
  PORT_JSON="$PORT"
fi

ID="$ID" NAME="$NAME" CATEGORY="$CATEGORY" DESCRIPTION="$DESCRIPTION" IMAGE="$IMAGE" \
PORT_JSON="$PORT_JSON" CPUS="$CPUS" MEMORY="$MEMORY" DISK="$DISK" WEBSITE="$WEBSITE" \
DOCS="$DOCS" TAGS="$TAGS" LOGO_URL="$LOGO_URL" node - "$APP_DIR/app.json" <<'NODE'
const fs = require('node:fs')
const target = process.argv[2]
const tags = String(process.env.TAGS || '')
  .split(',')
  .map((tag) => tag.trim().toLowerCase())
  .filter(Boolean)
const uniqueTags = [...new Set(tags)]
const manifest = {
  format: 1,
  id: process.env.ID,
  version: '1.0.0',
  name: process.env.NAME,
  category: process.env.CATEGORY || 'Custom',
  description: process.env.DESCRIPTION || '',
  image: process.env.IMAGE || 'ubuntu-24.04',
  port: process.env.PORT_JSON === 'null' ? null : Number(process.env.PORT_JSON),
  defaults: {
    cpus: Number(process.env.CPUS),
    memory: Number(process.env.MEMORY),
    disk: Number(process.env.DISK),
  },
  website: process.env.WEBSITE || '',
  documentation: process.env.DOCS || '',
  tags: uniqueTags,
  logo_url: process.env.LOGO_URL || '',
  folders: [],
  install: 'install.sh',
  migrations: [],
}
fs.writeFileSync(target, `${JSON.stringify(manifest, null, 2)}\n`)
NODE

if [[ "$PORT" == "none" || -z "$PORT" ]]; then
  cat > "$APP_DIR/install.sh" <<'INSTALL'
# Installer body for __APP_ID__.
# The engine supplies the shebang, logging and state handling.
set -Eeuo pipefail

# TODO: install the service. There is no web front door for this app.
# Write the connection details to $USAGE_FILE and remove this placeholder.
echo "__APP_ID__ installer is a placeholder; replace apps/__APP_ID__/install.sh" >&2
exit 1
INSTALL
else
  cat > "$APP_DIR/install.sh" <<'INSTALL'
# Installer body for __APP_ID__.
# The engine supplies the shebang, logging and state handling.
set -Eeuo pipefail

apt-get update
apt-get install -y nginx
cat > /etc/nginx/sites-available/cj-__APP_ID__ <<'NGINX'
server {
  listen 80 default_server;
  listen [::]:80 default_server;
  server_name _;
  location / {
    return 200 "hello from __APP_ID__\n";
    add_header Content-Type text/plain;
  }
}
NGINX
rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/cj-__APP_ID__ /etc/nginx/sites-enabled/cj-__APP_ID__
nginx -t
systemctl enable --now nginx
systemctl reload nginx

cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
EOF
INSTALL
fi
sed -i "s/__APP_ID__/$ID/g" "$APP_DIR/install.sh"
chmod 0755 "$APP_DIR/install.sh"

cat <<EOF
Created apps/$ID/app.json
Created apps/$ID/install.sh

Next:
  1. Edit apps/$ID/install.sh for the real service.
  2. Run scripts/validate.sh.
  3. Commit the app and point an engine at this repository.
EOF
