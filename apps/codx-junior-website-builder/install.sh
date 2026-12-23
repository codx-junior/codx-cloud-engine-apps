# CODx Junior Website Builder: a Vite development server and a FastAPI/Uvicorn
# API behind an nginx ingress, on one private Docker network. Only the ingress
# publishes port 80. The two source folders are read-only in the containers;
# runtime dependencies and the generated launchers live in the app stack.

apt-get update
apt-get install -y docker.io curl ca-certificates
if ! docker compose version >/dev/null 2>&1; then
  apt-get install -y docker-compose-v2 || apt-get install -y docker-compose-plugin || true
fi
if ! docker compose version >/dev/null 2>&1; then
  apt-get install -y docker-compose || true
fi
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker info >/dev/null 2>&1

if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  echo "Docker Compose is not available" >&2
  exit 1
fi
COMPOSE_LINE="${COMPOSE[*]}"

ROOT=/opt/cj-website
CLIENT=$ROOT/client
API=$ROOT/api
LOGS=$ROOT/logs
STACK=$ROOT/stack
mkdir -p "$CLIENT" "$API" "$LOGS" "$STACK"

# Seed the built-in Hello World site when the mapped folder has no site yet.
# Check for the entry files instead of an empty directory: an empty mounted
# filesystem may still contain lost+found. Chat writes the normal starter
# through the volume API when it manages the site.
if [ ! -f "$CLIENT/index.html" ]; then
  mkdir -p "$CLIENT/src"
  cat > "$CLIENT/index.html" <<'HTML'
<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Website</title>
  </head>
  <body>
    <main id="app">
      <h1>Hello from Python</h1>
      <p id="status">Loading…</p>
    </main>
    <script type="module" src="/src/main.js"></script>
  </body>
</html>
HTML
  cat > "$CLIENT/src/main.js" <<'JS'
const status = document.querySelector('#status')

async function load() {
  try {
    const response = await fetch('/api/hello')
    if (!response.ok) throw new Error(`API returned ${response.status}`)
    const data = await response.json()
    status.textContent = data.message || 'Hello from Python'
  } catch (error) {
    status.textContent = `API unavailable: ${error.message}`
  }
}

load()
JS
fi

if [ ! -f "$API/app.py" ]; then
  cat > "$API/app.py" <<'PY'
from fastapi import FastAPI

app = FastAPI(title="Website API")


@app.get("/api/hello")
def hello() -> dict[str, str]:
    return {"message": "Hello from Python"}
PY
fi

# Runtime dependencies are owned by the app images and stay outside the mapped
# source folders: /opt/cj-website/node_modules and /opt/cj-website/venv.
cat > "$STACK/package.json" <<'JSON'
{
  "name": "cj-website-client",
  "private": true,
  "version": "1.0.0",
  "type": "module",
  "devDependencies": {
    "vite": "7.3.8"
  }
}
JSON

cat > "$STACK/runtime-logs.mjs" <<'JS'
import fs from 'node:fs'
import path from 'node:path'

const LOG_DIR = process.env.CJ_WEBSITE_LOG_DIR || '/opt/cj-website/logs'
const MAX_BYTES = 512 * 1024
const BACKUPS = 3

function logPath(name) {
  if (!/^[a-z0-9][a-z0-9.-]*$/i.test(name)) return null
  return path.join(LOG_DIR, name)
}

function rotate(file) {
  try {
    const stat = fs.statSync(file)
    if (!stat.isFile() || stat.size < MAX_BYTES) return
    for (let index = BACKUPS - 1; index >= 1; index -= 1) {
      const from = `${file}.${index}`
      const to = `${file}.${index + 1}`
      try {
        if (fs.existsSync(from)) fs.renameSync(from, to)
      } catch {
        // Ignore rotation failures; keep serving the site.
      }
    }
    fs.renameSync(file, `${file}.1`)
  } catch {
    // Missing file or file-system error: the caller still tries to append.
  }
}

export function appendRuntimeLog(name, text) {
  try {
    if (typeof text !== 'string' || !text) return false
    const file = logPath(name)
    if (!file) return false
    fs.mkdirSync(LOG_DIR, { recursive: true })
    rotate(file)
    fs.appendFileSync(file, text, { encoding: 'utf8', mode: 0o644 })
    return true
  } catch {
    return false
  }
}

export function appendRuntimeJson(name, value) {
  try {
    return appendRuntimeLog(name, `${JSON.stringify(value)}\n`)
  } catch {
    return false
  }
}
JS

cat > "$STACK/reporter.js" <<'JS'
(function () {
  'use strict'
  if (window.__cjRuntimeReporterInstalled) return
  window.__cjRuntimeReporterInstalled = true

  var ENDPOINT = '/__cj/errors'
  var MAX_REPORTS = 40
  var reports = 0
  var seen = Object.create(null)
  var nativeFetch = typeof window.fetch === 'function' ? window.fetch.bind(window) : null

  function text(value, limit) {
    try {
      return String(value === undefined || value === null ? '' : value).slice(0, limit)
    } catch (error) {
      return ''
    }
  }

  function pathOf(value) {
    try {
      var url = new URL(text(value, 4000), location.href)
      return url.pathname
    } catch (error) {
      return text(value, 2000).split(/[?#]/)[0]
    }
  }

  function urlOf(value) {
    try {
      var url = new URL(text(value, 4000), location.href)
      return url.origin + url.pathname
    } catch (error) {
      return text(value, 2000).split(/[?#]/)[0]
    }
  }

  function messageOf(error) {
    try {
      if (!error) return 'Unknown error'
      if (error.message) {
        return text((error.name ? error.name + ': ' : '') + error.message, 1000)
      }
      return text(error, 1000)
    } catch (caught) {
      return 'Unknown error'
    }
  }

  function stackOf(error) {
    try {
      return error && error.stack ? text(error.stack, 8000) : ''
    } catch (caught) {
      return ''
    }
  }

  function isOwn(path) {
    return path === ENDPOINT || path === '/__cj/reporter.js' || path.indexOf('/__cj/') === 0
  }

  function send(report) {
    try {
      if (reports >= MAX_REPORTS) return
      var kind = text(report.kind, 32)
      if (kind !== 'uncaught' && kind !== 'unhandledrejection' && kind !== 'http' && kind !== 'network') {
        return
      }
      var path = report.path ? pathOf(report.path) : ''
      if (path && isOwn(path)) return
      var status = Number(report.status)
      if (kind === 'http' && !(Number.isFinite(status) && status >= 500)) return
      var key = [
        kind,
        text(report.message, 1000),
        path,
        Number.isFinite(status) ? status : '',
        text(report.request_id, 128),
      ].join('|')
      if (seen[key]) return
      seen[key] = true
      var payload = {
        ts: new Date().toISOString(),
        kind: kind,
        message: text(report.message || 'Browser error', 1000),
        stack: text(report.stack, 8000),
        url: urlOf(report.url || location.href),
      }
      if (report.method) payload.method = text(report.method, 10).toUpperCase()
      if (path) payload.path = path
      if (Number.isFinite(status) && status > 0) payload.status = status
      if (report.request_id) payload.request_id = text(report.request_id, 128)
      if (report.filename) payload.filename = text(report.filename, 1000)
      if (report.lineno !== undefined && Number.isFinite(Number(report.lineno))) {
        payload.lineno = Number(report.lineno)
      }
      if (report.colno !== undefined && Number.isFinite(Number(report.colno))) {
        payload.colno = Number(report.colno)
      }
      reports += 1
      var body = JSON.stringify(payload)
      if (nativeFetch) {
        nativeFetch(ENDPOINT, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: body,
          keepalive: true,
          credentials: 'omit',
        }).catch(function () {})
      } else if (navigator.sendBeacon) {
        try {
          navigator.sendBeacon(ENDPOINT, new Blob([body], { type: 'application/json' }))
        } catch (caught) {}
      }
    } catch (caught) {}
  }

  if (nativeFetch) {
    window.fetch = function (input, init) {
      var method = 'GET'
      var path = ''
      try {
        method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase()
        path = pathOf(typeof input === 'string' ? input : (input && input.url) || String(input || ''))
      } catch (caught) {}
      var own = isOwn(path)
      var promise
      try {
        promise = nativeFetch.apply(this, arguments)
      } catch (error) {
        if (!own) send({ kind: 'network', message: messageOf(error), method: method, path: path })
        throw error
      }
      if (!own && promise && typeof promise.then === 'function') {
        promise.then(
          function (response) {
            try {
              if (response && response.status >= 500) {
                var requestId = ''
                try {
                  requestId =
                    response.headers && response.headers.get
                      ? response.headers.get('x-request-id') || ''
                      : ''
                } catch (caught) {}
                send({
                  kind: 'http',
                  message: 'HTTP ' + response.status + ' for ' + method + ' ' + path,
                  method: method,
                  path: path,
                  status: response.status,
                  request_id: requestId,
                })
              }
            } catch (caught) {}
          },
          function (error) {
            send({
              kind: 'network',
              message: 'Request failed: ' + messageOf(error),
              method: method,
              path: path,
            })
          }
        )
      }
      return promise
    }
  }

  if (window.XMLHttpRequest && window.XMLHttpRequest.prototype) {
    var xhrProto = window.XMLHttpRequest.prototype
    var openXhr = xhrProto.open
    var sendXhr = xhrProto.send
    xhrProto.open = function (method, url) {
      try {
        this.__cjMethod = String(method || 'GET').toUpperCase()
        this.__cjPath = pathOf(url)
      } catch (caught) {}
      return openXhr.apply(this, arguments)
    }
    xhrProto.send = function () {
      try {
        var xhr = this
        var method = xhr.__cjMethod || 'GET'
        var path = xhr.__cjPath || ''
        if (!isOwn(path)) {
          xhr.addEventListener('loadend', function () {
            try {
              if (xhr.status >= 500) {
                var requestId = ''
                try {
                  requestId = xhr.getResponseHeader('x-request-id') || ''
                } catch (caught) {}
                send({
                  kind: 'http',
                  message: 'HTTP ' + xhr.status + ' for ' + method + ' ' + path,
                  method: method,
                  path: path,
                  status: xhr.status,
                  request_id: requestId,
                })
              } else if (xhr.status === 0) {
                send({
                  kind: 'network',
                  message: 'Request failed: ' + method + ' ' + path,
                  method: method,
                  path: path,
                })
              }
            } catch (caught) {}
          })
        }
      } catch (caught) {}
      return sendXhr.apply(this, arguments)
    }
  }

  window.addEventListener(
    'error',
    function (event) {
      try {
        var target = event && event.target
        if (target && target !== window && target !== document && target.tagName) {
          var source = target.currentSrc || target.src || target.href || ''
          if (source) {
            send({
              kind: 'network',
              message: 'Resource failed: ' + target.tagName,
              path: pathOf(source),
              url: urlOf(source),
            })
          }
          return
        }
        var error = event && event.error
        send({
          kind: 'uncaught',
          message: event && event.message ? event.message : messageOf(error),
          stack: stackOf(error),
          url: location.href,
          filename: event && event.filename,
          lineno: event && event.lineno,
          colno: event && event.colno,
        })
      } catch (caught) {}
    },
    true
  )

  window.addEventListener('unhandledrejection', function (event) {
    try {
      var reason = event && event.reason
      send({
        kind: 'unhandledrejection',
        message: messageOf(reason),
        stack: stackOf(reason),
        url: location.href,
      })
    } catch (caught) {}
  })
})()
JS

cat > "$STACK/vite.config.mjs" <<'JS'
import fs from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import { appendRuntimeJson } from './stack/runtime-logs.mjs'

const host = process.env.CJ_HOSTNAME || 'localhost'
const protocol = process.env.CJ_WEBSITE_HMR_PROTOCOL || 'wss'
const clientPort = Number(process.env.CJ_WEBSITE_HMR_PORT || 443)
const MAX_REPORT_BYTES = 16 * 1024
const REPORT_KINDS = new Set(['uncaught', 'unhandledrejection', 'http', 'network'])
const REQUEST_ID = /^[A-Za-z0-9._:-]{1,128}$/

let reporterSource = '/* reporter unavailable */'
try {
  reporterSource = fs.readFileSync(fileURLToPath(new URL('./stack/reporter.js', import.meta.url)), 'utf8')
} catch {
  // The site still works without the reporter.
}

function boundedText(value, limit) {
  return typeof value === 'string' ? value.slice(0, limit) : ''
}

function withoutQuery(value, limit) {
  return boundedText(value, limit).split(/[?#]/, 1)[0]
}

function sanitizeReport(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return null
  const kind = boundedText(input.kind, 32)
  if (!REPORT_KINDS.has(kind)) return null
  const report = {
    ts: new Date().toISOString(),
    source: 'browser',
    level: 'error',
    kind,
    message: boundedText(input.message, 1000) || 'Browser error',
  }
  const stack = boundedText(input.stack, 8000)
  if (stack) report.stack = stack
  const url = withoutQuery(input.url, 2000)
  if (url) report.url = url

  if (kind === 'http' || kind === 'network') {
    const method = boundedText(input.method, 10).toUpperCase()
    if (/^[A-Z]{1,10}$/.test(method)) report.method = method
    const path = withoutQuery(input.path, 2000)
    if (path) {
      if (path.startsWith('/__cj/')) return null
      report.path = path
    }
    const status = Number(input.status)
    if (Number.isInteger(status) && status > 0 && status <= 599) report.status = status
    if (kind === 'http' && (!report.status || report.status < 500)) return null
    const requestId = boundedText(input.request_id, 128)
    if (REQUEST_ID.test(requestId)) report.request_id = requestId
  } else {
    const filename = boundedText(input.filename, 1000)
    if (filename) report.filename = filename
    const lineno = Number(input.lineno)
    if (Number.isInteger(lineno) && lineno >= 0 && lineno <= 1000000000) report.lineno = lineno
    const colno = Number(input.colno)
    if (Number.isInteger(colno) && colno >= 0 && colno <= 1000000000) report.colno = colno
  }
  return report
}

function readBody(req, limit) {
  return new Promise((resolve) => {
    const chunks = []
    let size = 0
    let settled = false
    const finish = (value) => {
      if (settled) return
      settled = true
      resolve(value)
    }
    req.on('data', (chunk) => {
      if (settled) return
      size += chunk.length
      if (size > limit) {
        finish(null)
        try {
          req.resume()
        } catch {}
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => finish(Buffer.concat(chunks).toString('utf8')))
    req.on('error', () => finish(null))
    req.on('aborted', () => finish(null))
  })
}

function cjRuntimeLogs() {
  const perAddress = new Map()
  const windowMs = 60 * 1000
  const perAddressLimit = 120
  const globalLimit = 2000
  let windowStart = Date.now()
  let globalCount = 0

  function allow(address) {
    const now = Date.now()
    if (now - windowStart >= windowMs) {
      windowStart = now
      globalCount = 0
      perAddress.clear()
    }
    globalCount += 1
    if (globalCount > globalLimit) return false
    const entry = perAddress.get(address) || { count: 0 }
    entry.count += 1
    perAddress.set(address, entry)
    return entry.count <= perAddressLimit
  }

  return {
    name: 'cj-runtime-logs',
    transformIndexHtml(html) {
      return {
        html,
        tags: [
          {
            tag: 'script',
            attrs: { src: '/__cj/reporter.js' },
            injectTo: 'head-prepend',
          },
        ],
      }
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const pathname = String(req.url || '').split('?')[0]
        if (pathname === '/__cj/reporter.js') {
          res.statusCode = 200
          res.setHeader('Content-Type', 'application/javascript; charset=utf-8')
          res.setHeader('Cache-Control', 'no-store')
          res.end(reporterSource)
          return
        }
        if (pathname !== '/__cj/errors') {
          next()
          return
        }
        if (req.method !== 'POST') {
          res.statusCode = 405
          res.setHeader('Allow', 'POST')
          res.end()
          return
        }
        const address = (req.socket && req.socket.remoteAddress) || 'unknown'
        if (!allow(address)) {
          res.statusCode = 204
          res.end()
          try {
            req.resume()
          } catch {}
          return
        }
        readBody(req, MAX_REPORT_BYTES)
          .then((body) => {
            try {
              if (body) {
                const report = sanitizeReport(JSON.parse(body))
                if (report) appendRuntimeJson('browser.jsonl', report)
              }
            } catch {
              // Invalid or oversized browser reports are dropped.
            }
            try {
              res.statusCode = 204
              res.end()
            } catch {}
          })
          .catch(() => {
            try {
              res.statusCode = 204
              res.end()
            } catch {}
          })
      })
    },
  }
}

export default defineConfig({
  root: '/opt/cj-website/client',
  cacheDir: '/opt/cj-website/vite-cache',
  publicDir: '/opt/cj-website/client/public',
  plugins: [cjRuntimeLogs()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    watch: {
      usePolling: true,
      interval: 1000,
    },
    allowedHosts: [host],
    hmr: {
      protocol,
      host,
      clientPort: Number.isInteger(clientPort) ? clientPort : 443,
    },
    fs: {
      strict: true,
      allow: [
        '/opt/cj-website/client',
        '/opt/cj-website/node_modules',
        '/opt/cj-website/vite-cache',
      ],
    },
  },
})
JS

cat > "$STACK/requirements.txt" <<'REQ'
fastapi==0.115.12
uvicorn[standard]==0.34.2
REQ

cat > "$STACK/runtime_logs.py" <<'PY'
import json
import os
import threading

LOG_DIR = os.environ.get("CJ_WEBSITE_LOG_DIR", "/opt/cj-website/logs")
MAX_BYTES = 512 * 1024
BACKUPS = 3
_LOCK = threading.Lock()


def _log_path(name):
    if not isinstance(name, str) or not name:
        return None
    if not all(ch.isalnum() or ch in ".-" for ch in name):
        return None
    return os.path.join(LOG_DIR, name)


def _rotate(path):
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < MAX_BYTES:
            return
        for index in range(BACKUPS - 1, 0, -1):
            source = f"{path}.{index}"
            destination = f"{path}.{index + 1}"
            if os.path.exists(source):
                try:
                    os.replace(source, destination)
                except OSError:
                    pass
        os.replace(path, f"{path}.1")
    except OSError:
        pass


def append_log(name, text):
    try:
        if not isinstance(text, str) or not text:
            return False
        path = _log_path(name)
        if not path:
            return False
        os.makedirs(LOG_DIR, exist_ok=True)
        with _LOCK:
            _rotate(path)
            with open(path, "a", encoding="utf-8", errors="replace") as handle:
                handle.write(text)
                handle.flush()
        return True
    except Exception:
        return False


def append_jsonl(name, event):
    try:
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
    except Exception:
        return False
    return append_log(name, line)
PY

cat > "$STACK/api_server.py" <<'PY'
"""Generated API entrypoint that logs unhandled exceptions.

The customer's FastAPI application stays in the mounted, read-only api folder.
This file lives in the generated stack and wraps it with an ASGI middleware.
"""

import json
import os
import sys
import traceback
import uuid
from datetime import datetime, timezone

from runtime_logs import append_jsonl

API_DIR = os.environ.get("CJ_WEBSITE_API_DIR", "/opt/cj-website/api")
if API_DIR not in sys.path:
    sys.path.insert(0, API_DIR)

try:
    from app import app as _customer_app
except BaseException:
    traceback.print_exc()
    print("Failed to import the website API from " + API_DIR, file=sys.stderr, flush=True)
    raise

MAX_MESSAGE = 1000
MAX_STACK = 8000
REQUEST_ID_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _truncate(value, limit):
    return str(value or "")[:limit]


def _request_id(scope):
    for key, value in scope.get("headers") or []:
        if key.lower() == b"x-request-id":
            try:
                candidate = value.decode("latin-1").strip()
            except Exception:
                candidate = ""
            if candidate and len(candidate) <= 128 and all(ch in REQUEST_ID_CHARS for ch in candidate):
                return candidate
            break
    return uuid.uuid4().hex


def _log(message, stack, method, path, status, request_id):
    try:
        safe_path = _truncate(path, 2000).split("?", 1)[0].split("#", 1)[0]
        append_jsonl(
            "api.jsonl",
            {
                "ts": _now(),
                "source": "api",
                "level": "error",
                "message": _truncate(message, MAX_MESSAGE),
                "stack": _truncate(stack, MAX_STACK),
                "method": _truncate(method, 16),
                "path": safe_path,
                "status": int(status),
                "request_id": _truncate(request_id, 128),
            },
        )
    except Exception:
        pass


class CJAPILogMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        method = _truncate(str(scope.get("method", "GET")).upper(), 16)
        path = _truncate(str(scope.get("path", "/")), 2000)
        request_id = _request_id(scope)
        state = {"started": False, "status": 0, "logged": False}

        async def send_with_request_id(message):
            if message.get("type") == "http.response.start":
                state["started"] = True
                state["status"] = int(message.get("status") or 0)
                headers = [
                    (key, value)
                    for key, value in (message.get("headers") or [])
                    if key.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode("latin-1", "replace")))
                message = dict(message)
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as error:
            stack = "".join(traceback.format_exception(type(error), error, error.__traceback__))
            if not state["logged"]:
                state["logged"] = True
                _log(f"{type(error).__name__}: {error}", stack, method, path, 500, request_id)
            if not state["started"]:
                body = json.dumps({"detail": "Internal Server Error"}).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 500,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode("ascii")),
                            (b"x-request-id", request_id.encode("latin-1", "replace")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": body})
                return
            raise
        else:
            if state["status"] >= 500 and not state["logged"]:
                _log(
                    f"HTTP {state['status']} response without an unhandled exception",
                    "",
                    method,
                    path,
                    state["status"],
                    request_id,
                )


app = CJAPILogMiddleware(_customer_app)
PY

cat > "$STACK/api_supervisor.py" <<'PY'
#!/usr/bin/env python3
"""Run Uvicorn and tee its output into the rotating runtime log."""

import os
import signal
import subprocess
import sys
import threading
import traceback

from runtime_logs import append_log

UVICORN = os.environ.get("CJ_UVICORN_BIN", "/opt/cj-website/venv/bin/uvicorn")
STACK = os.environ.get("CJ_WEBSITE_STACK_DIR", "/opt/cj-website/stack")
API = os.environ.get("CJ_WEBSITE_API_DIR", "/opt/cj-website/api")
ARGS = [
    UVICORN,
    "api_server:app",
    "--app-dir",
    STACK,
    "--host",
    "0.0.0.0",
    "--port",
    "8000",
    "--no-access-log",
    "--reload",
    "--reload-dir",
    API,
]

process = None


def forward(signum, _frame):
    if process is None:
        return
    try:
        process.send_signal(signum)
    except Exception:
        pass


for _signal in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    try:
        signal.signal(_signal, forward)
    except Exception:
        pass


def pump(stream, output):
    try:
        while True:
            line = stream.readline()
            if not line:
                break
            try:
                output.write(line)
                output.flush()
            except Exception:
                pass
            append_log("api.log", line.decode("utf-8", "replace"))
    except Exception:
        pass


try:
    process = subprocess.Popen(
        ARGS,
        cwd=STACK,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
except Exception:
    append_log("api.log", traceback.format_exc())
    raise

threads = [
    threading.Thread(target=pump, args=(process.stdout, sys.stdout), daemon=True),
    threading.Thread(target=pump, args=(process.stderr, sys.stderr), daemon=True),
]
for thread in threads:
    thread.start()

code = process.wait()
for thread in threads:
    thread.join(timeout=2)
if code < 0:
    code = 128 + (-code)
sys.exit(code)
PY

cat > "$STACK/client-supervisor.mjs" <<'JS'
import { spawn } from 'node:child_process'
import { appendRuntimeLog } from './runtime-logs.mjs'

const args = process.argv.slice(2)
if (args.length === 0) {
  appendRuntimeLog('vite.log', 'No Vite command was configured.\n')
  process.exit(1)
}

const child = spawn(args[0], args.slice(1), {
  stdio: ['inherit', 'pipe', 'pipe'],
  env: process.env,
})

function forward(stream, output) {
  stream.on('data', (chunk) => {
    try {
      output.write(chunk)
    } catch {}
    appendRuntimeLog('vite.log', chunk.toString('utf8'))
  })
}

forward(child.stdout, process.stdout)
forward(child.stderr, process.stderr)

const signalNumbers = {
  SIGHUP: 1,
  SIGINT: 2,
  SIGQUIT: 3,
  SIGTERM: 15,
}

for (const signal of Object.keys(signalNumbers)) {
  process.on(signal, () => {
    try {
      child.kill(signal)
    } catch {}
  })
}

child.on('error', (error) => {
  const message = `Failed to start Vite: ${error && error.message ? error.message : error}\n`
  appendRuntimeLog('vite.log', message)
  try {
    process.stderr.write(message)
  } catch {}
  process.exit(1)
})

child.on('exit', (code, signal) => {
  if (typeof code === 'number') process.exit(code)
  process.exit(signal && signalNumbers[signal] ? 128 + signalNumbers[signal] : 1)
})
JS

cat > "$STACK/nginx.conf" <<'NGINX'
map $http_upgrade $connection_upgrade {
    default upgrade;
    ''      close;
}

map $http_x_forwarded_proto $forwarded_proto {
    default $http_x_forwarded_proto;
    ''      $scheme;
}

server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;

    access_log off;
    error_log __CJ_ERROR_LOG__ warn;
    client_max_body_size 25m;

    # Same-origin API: the browser calls /api/... and no CORS is needed.
    location /api/ {
        proxy_pass http://api:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $forwarded_proto;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 1h;
        proxy_buffering off;
    }

    # Vite development server, including its HMR WebSocket.
    location / {
        proxy_pass http://client:5173;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $forwarded_proto;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 1h;
        proxy_buffering off;
    }
}
NGINX

cat > "$STACK/nginx-start.sh" <<'SH'
#!/bin/sh
set -eu

LOG_DIR=/opt/cj-website/logs
LOG="$LOG_DIR/nginx.log"
MAX_BYTES=524288

mkdir -p "$LOG_DIR" 2>/dev/null || true
if touch "$LOG" 2>/dev/null; then
  ERROR_LOG="$LOG"
  (
    while :; do
      sleep 5
      size="$(wc -c < "$LOG" 2>/dev/null || echo 0)"
      size="${size##* }"
      if [ "${size:-0}" -gt "$MAX_BYTES" ]; then
        rm -f "$LOG.3" 2>/dev/null || true
        [ -f "$LOG.2" ] && mv -f "$LOG.2" "$LOG.3" 2>/dev/null || true
        [ -f "$LOG.1" ] && mv -f "$LOG.1" "$LOG.2" 2>/dev/null || true
        mv -f "$LOG" "$LOG.1" 2>/dev/null || true
        : > "$LOG" 2>/dev/null || true
        nginx -s reopen >/dev/null 2>&1 || true
      fi
    done
  ) &
else
  ERROR_LOG=/dev/stderr
fi

sed "s|__CJ_ERROR_LOG__|$ERROR_LOG|g" /opt/cj-website/nginx.conf.template > /etc/nginx/conf.d/default.conf
exec "$@"
SH

cat > "$STACK/Dockerfile.ingress" <<'DOCKER'
FROM nginx:1.27-alpine
COPY nginx.conf /opt/cj-website/nginx.conf.template
COPY nginx-start.sh /opt/cj-website/nginx-start.sh
RUN chmod +x /opt/cj-website/nginx-start.sh
ENTRYPOINT ["/opt/cj-website/nginx-start.sh"]
CMD ["nginx", "-g", "daemon off;"]
DOCKER

cat > "$STACK/Dockerfile.client" <<'DOCKER'
FROM node:22-bookworm-slim
ENV NODE_ENV=development
WORKDIR /opt/cj-website
COPY package.json vite.config.mjs ./
COPY runtime-logs.mjs reporter.js client-supervisor.mjs ./stack/
RUN npm install --no-audit --no-fund
EXPOSE 5173
CMD ["node", "/opt/cj-website/stack/client-supervisor.mjs", "/opt/cj-website/node_modules/.bin/vite", "--config", "/opt/cj-website/vite.config.mjs"]
DOCKER

cat > "$STACK/Dockerfile.api" <<'DOCKER'
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /opt/cj-website
COPY requirements.txt ./
RUN python3 -m venv /opt/cj-website/venv \
 && /opt/cj-website/venv/bin/pip install --no-cache-dir -r requirements.txt
COPY runtime_logs.py api_server.py api_supervisor.py ./stack/
EXPOSE 8000
CMD ["python3", "/opt/cj-website/stack/api_supervisor.py"]
DOCKER

cat > "$STACK/compose.yaml" <<'COMPOSE'
name: cj-website

services:
  ingress:
    build:
      context: .
      dockerfile: Dockerfile.ingress
    image: cj-website-ingress:latest
    container_name: cj-website-ingress
    restart: unless-stopped
    depends_on:
      client:
        condition: service_started
      api:
        condition: service_started
    ports:
      - "80:80"
    volumes:
      - /opt/cj-website/logs:/opt/cj-website/logs
    networks:
      - website

  client:
    build:
      context: .
      dockerfile: Dockerfile.client
    image: cj-website-client:latest
    container_name: cj-website-client
    restart: unless-stopped
    environment:
      CJ_HOSTNAME: ${CJ_HOSTNAME:-localhost}
      CJ_WEBSITE_HMR_PROTOCOL: ${CJ_WEBSITE_HMR_PROTOCOL:-wss}
      CJ_WEBSITE_HMR_PORT: ${CJ_WEBSITE_HMR_PORT:-443}
    volumes:
      - /opt/cj-website/client:/opt/cj-website/client:ro
      - /opt/cj-website/logs:/opt/cj-website/logs
    networks:
      - website

  api:
    build:
      context: .
      dockerfile: Dockerfile.api
    image: cj-website-api:latest
    container_name: cj-website-api
    restart: unless-stopped
    environment:
      CJ_HOSTNAME: ${CJ_HOSTNAME:-localhost}
      PYTHONDONTWRITEBYTECODE: "1"
      PYTHONUNBUFFERED: "1"
      WATCHFILES_FORCE_POLLING: "true"
    volumes:
      - /opt/cj-website/api:/opt/cj-website/api:ro
      - /opt/cj-website/logs:/opt/cj-website/logs
    networks:
      - website

networks:
  website:
    name: cj-website
COMPOSE

printf 'CJ_HOSTNAME=%s\nCJ_WEBSITE_HMR_PROTOCOL=wss\nCJ_WEBSITE_HMR_PORT=443\n' "$CJ_HOSTNAME" > "$STACK/.env"

cat > "$STACK/start.sh" <<START
#!/bin/bash
set -euo pipefail
cd "$STACK"
exec $COMPOSE_LINE up -d --remove-orphans
START
cat > "$STACK/stop.sh" <<STOP
#!/bin/bash
set -euo pipefail
cd "$STACK"
exec $COMPOSE_LINE down
STOP
chmod 755 "$STACK/start.sh" "$STACK/stop.sh"

cat > "$STACK/smoke-test.sh" <<'SMOKE'
#!/bin/bash
# Acceptance test for the public site shape and the Vite HMR WebSocket.
# Usage: smoke-test.sh [base-url] [public-hostname]
#   SKIP_API=1 or SKIP_FRONTEND=1 skip the seed-page checks.
set -euo pipefail

STACK=/opt/cj-website/stack
if [ -f "$STACK/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$STACK/.env"
  set +a
fi

BASE="${1:-http://127.0.0.1}"
HOST="${2:-${CJ_HOSTNAME:-localhost}}"

if [ "${SKIP_FRONTEND:-0}" != "1" ]; then
  echo "Frontend: $BASE/"
  page=$(curl -fsS --max-time 10 -H "Host: $HOST" "$BASE/")
  printf '%s' "$page" | grep -q 'id="app"'
fi

if [ "${SKIP_API:-0}" != "1" ]; then
  echo "API: $BASE/api/hello"
  api=$(curl -fsS --max-time 10 -H "Host: $HOST" "$BASE/api/hello")
  printf '%s' "$api" | grep -q 'Hello from Python'
fi

echo "HMR token: $BASE/@vite/client"
client=$(curl -fsS --max-time 10 -H "Host: $HOST" "$BASE/@vite/client")
token=$(printf '%s' "$client" | grep -o 'const wsToken = "[^"]*"' | head -n1 | sed 's/.*"\([^"]*\)"/\1/')
if [ -z "$token" ]; then
  echo "HMR: no WebSocket token was served by Vite" >&2
  exit 1
fi

key=$(head -c 16 /dev/urandom | base64 | tr -d '\r\n')
code=$(curl -sS -o /dev/null -w '%{http_code}' --http1.1 --max-time 5 \
  -H "Host: $HOST" -H "Origin: https://$HOST" \
  -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: $key" \
  -H "Sec-WebSocket-Protocol: vite-hmr" \
  "$BASE/?token=$token" || true)
if [ "$code" != "101" ]; then
  echo "HMR: WebSocket upgrade returned $code (expected 101 via the ingress/edge)" >&2
  exit 1
fi
echo "HMR WebSocket upgrade: 101 Switching Protocols"
echo "OK: website, API and Vite HMR are reachable through $BASE"
SMOKE
chmod 755 "$STACK/smoke-test.sh"

docker info >/dev/null 2>&1
"${COMPOSE[@]}" -f "$STACK/compose.yaml" build
"${COMPOSE[@]}" -f "$STACK/compose.yaml" up -d --remove-orphans

cat > /etc/systemd/system/cj-website.service <<UNIT
[Unit]
Description=CODx Junior Website Builder
After=network-online.target docker.service cj-shares.service
Wants=network-online.target docker.service cj-shares.service
Requires=docker.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=$STACK
ExecStart=$STACK/start.sh
ExecStop=$STACK/stop.sh
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now cj-website.service

# Wait for Vite behind nginx, then prove the HMR WebSocket upgrade works through
# the ingress and, when the public hostname is already live, through the edge.
ready=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 2 -H "Host: $CJ_HOSTNAME" http://127.0.0.1/@vite/client >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [ "$ready" != 1 ]; then
  echo "Vite did not answer behind the nginx ingress" >&2
  "${COMPOSE[@]}" -f "$STACK/compose.yaml" ps || true
  exit 1
fi

if ! SKIP_API=1 SKIP_FRONTEND=1 bash "$STACK/smoke-test.sh" http://127.0.0.1 "$CJ_HOSTNAME"; then
  echo "Ingress WebSocket/HMR acceptance test failed" >&2
  exit 1
fi

if curl -fsS --max-time 5 "https://$CJ_HOSTNAME/" >/dev/null 2>&1; then
  if ! SKIP_API=1 SKIP_FRONTEND=1 bash "$STACK/smoke-test.sh" "https://$CJ_HOSTNAME" "$CJ_HOSTNAME"; then
    echo "Public edge WebSocket/HMR acceptance test failed" >&2
    exit 1
  fi
else
  echo "Public URL is not reachable from the guest yet; run the edge acceptance test after DNS/TLS is live:"
  echo "  SKIP_API=1 SKIP_FRONTEND=1 bash $STACK/smoke-test.sh https://$CJ_HOSTNAME $CJ_HOSTNAME"
fi

cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Frontend source: $CLIENT (mapped folder, mounted read-only)
API source: $API (mapped folder, mounted read-only)
Runtime stack: $STACK (generated; do not edit)
Runtime logs: $LOGS (browser.jsonl, api.jsonl, vite.log, api.log and optionally nginx.log)
Service: cj-website.service
Stack: ingress nginx :80 -> Vite :5173 and FastAPI/Uvicorn :8000 (one private Docker network)
Smoke test: bash $STACK/smoke-test.sh
Public HMR acceptance test: SKIP_API=1 SKIP_FRONTEND=1 bash $STACK/smoke-test.sh https://$CJ_HOSTNAME $CJ_HOSTNAME

Notes:
- Vite runs in development mode and is not a production web server. It is
  intentionally limited to the dependencies baked into the app images.
- Both source folders are read-only in the containers. Chat writes through the
  volume API; runtime caches and virtual environments stay outside them.
- Runtime logs are written to the mapped logs folder. They are bounded and
  rotated; logging failures never stop the site.
- One Website app per server: this app publishes guest port 80.
EOF
