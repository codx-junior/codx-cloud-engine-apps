#!/usr/bin/env bash
# Add a version-to-version migration to an app.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
APP=""
FROM=""
TO=""
DESCRIPTION=""

usage() {
  cat <<'EOF'
Usage: scripts/new-migration.sh --app ID --from VERSION --to VERSION [options]

Creates apps/<id>/migrations/<from>-to-<to>.sh, appends the migration to
app.json and sets the app's version to <to>.

Options:
  --app ID            app id under repository/apps/
  --from VERSION      semantic version the migration starts from
  --to VERSION        semantic version the migration ends at
  --description TEXT  optional human-readable purpose
  --repo DIR          default: the repository containing this script
  -h, --help          show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --app) APP="${2:-}"; shift 2 ;;
    --from) FROM="${2:-}"; shift 2 ;;
    --to) TO="${2:-}"; shift 2 ;;
    --description) DESCRIPTION="${2:-}"; shift 2 ;;
    --repo) REPO_DIR="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$APP" || -z "$FROM" || -z "$TO" ]]; then
  echo "--app, --from and --to are required" >&2
  usage >&2
  exit 2
fi
SEMVER='^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$'
if [[ ! "$FROM" =~ $SEMVER || ! "$TO" =~ $SEMVER ]]; then
  echo "--from and --to must be semantic versions such as 1.0.0" >&2
  exit 2
fi
if [[ "$FROM" == "$TO" ]]; then
  echo "--from and --to must differ" >&2
  exit 2
fi
if ! command -v node >/dev/null 2>&1; then
  echo "node is required to update app.json safely" >&2
  exit 1
fi

APP_DIR="$REPO_DIR/apps/$APP"
MANIFEST="$APP_DIR/app.json"
if [[ ! -f "$MANIFEST" ]]; then
  echo "app manifest not found: $MANIFEST" >&2
  exit 1
fi
REL="migrations/${FROM}-to-${TO}.sh"
FILE="$APP_DIR/$REL"
if [[ -e "$FILE" ]]; then
  echo "$REL already exists" >&2
  exit 1
fi
mkdir -p "$APP_DIR/migrations"

cat > "$FILE" <<EOF
# Migration body for ${APP}: ${FROM} -> ${TO}.
# The engine supplies the shell, logging and app environment.
set -Eeuo pipefail

# TODO: migrate data from ${FROM} to ${TO} in place.
# Print meaningful progress and return non-zero on failure.
echo "${APP}: migrating ${FROM} -> ${TO}"
EOF
chmod 0755 "$FILE"

FROM="$FROM" TO="$TO" REL="$REL" DESCRIPTION="$DESCRIPTION" node - "$MANIFEST" <<'NODE'
const fs = require('node:fs')
const file = process.argv[2]
const manifest = JSON.parse(fs.readFileSync(file, 'utf8'))
manifest.migrations = Array.isArray(manifest.migrations) ? manifest.migrations : []
if (manifest.migrations.some((entry) => entry.from === process.env.FROM && entry.to === process.env.TO)) {
  throw new Error(`migration ${process.env.FROM} -> ${process.env.TO} already exists in app.json`)
}
manifest.migrations.push({
  from: process.env.FROM,
  to: process.env.TO,
  script: process.env.REL,
  ...(process.env.DESCRIPTION ? { description: process.env.DESCRIPTION } : {}),
})
manifest.version = process.env.TO
fs.writeFileSync(file, `${JSON.stringify(manifest, null, 2)}\n`)
NODE

cat <<EOF
Created apps/$APP/$REL
Updated apps/$APP/app.json (version $TO, migration $FROM -> $TO)

Next:
  1. Implement the migration body.
  2. Run scripts/validate.sh.
EOF

