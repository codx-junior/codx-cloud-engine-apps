#!/bin/sh
# Playwright Desktop outbound connector.
# Browser mode: curl -fsSL https://your-app/scripts/connect.sh | sh -
# Proxy mode:   curl -fsSL "https://your-app/scripts/connect.sh?mode=proxy" | sh -
set -eu

APP_URL=__APP_URL__
MODE=__MODE__

PYTHON=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info[0] >= 3 else 1)' >/dev/null 2>&1; then
    PYTHON="$candidate"
    break
  fi
done
if [ -z "$PYTHON" ]; then
  echo "Python 3 is required by the Playwright Desktop connector." >&2
  echo "  Debian/Ubuntu/ChromeOS Linux: sudo apt install -y python3" >&2
  echo "  macOS: install Python 3 from https://www.python.org/downloads/ or with Homebrew." >&2
  echo "  Termux: pkg install python" >&2
  exit 1
fi

if ! command -v curl >/dev/null 2>&1; then
  echo "curl is required. Install it and run this command again." >&2
  exit 1
fi

TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/pwdesk-connect.XXXXXX")
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT HUP INT TERM

if ! curl -fsSL "$APP_URL/scripts/connect.py" -o "$TMP_DIR/connect.py"; then
  echo "Could not download the connector client from $APP_URL." >&2
  exit 1
fi

"$PYTHON" "$TMP_DIR/connect.py" --app-url "$APP_URL" --mode "$MODE" "$@"
