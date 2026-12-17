apt-get update
apt-get install -y nginx curl ca-certificates gnupg openssl sudo
curl -fsSL https://deb.nodesource.com/setup_24.x | bash -
apt-get install -y nodejs
npm install -g @deepseek-ai/dsh@latest
id -u dsh >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/dsh --shell /bin/bash dsh
install -d -o dsh -g dsh /var/lib/dsh /var/lib/dsh/.dsh
# DSH agents run shell commands as the dsh user; give that user passwordless
# sudo so they can install packages and manage services on the guest.
usermod -aG sudo dsh
cat > /etc/sudoers.d/cj-dsh <<'SUDOERS'
dsh ALL=(ALL:ALL) NOPASSWD:ALL
SUDOERS
chmod 0440 /etc/sudoers.d/cj-dsh
visudo -cf /etc/sudoers.d/cj-dsh

# Password + TOTP gate in front of DSH. It is a separate unprivileged service
# with its own credential store; DSH keeps its own process-token login behind it.
id -u cj-dsh-auth >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/cj-dsh-auth --shell /usr/sbin/nologin cj-dsh-auth
install -d -m 700 -o cj-dsh-auth -g cj-dsh-auth /var/lib/cj-dsh-auth
umask 077
node - /var/lib/cj-dsh-auth/config.json "$CJ_HOSTNAME" > "$APP_DIR/dsh-gate-secrets" <<'NODE'
const fs = require('node:fs')
const crypto = require('node:crypto')

const [configPath, hostname] = process.argv.slice(2)
const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'

function base32(buffer) {
  let bits = 0
  let value = 0
  let output = ''
  for (const byte of buffer) {
    value = (value << 8) | byte
    bits += 8
    while (bits >= 5) {
      output += alphabet[(value >>> (bits - 5)) & 31]
      bits -= 5
    }
    value &= (1 << bits) - 1
  }
  if (bits > 0) output += alphabet[(value << (5 - bits)) & 31]
  return output
}

const password = crypto.randomBytes(15).toString('base64url')
const totpSecret = base32(crypto.randomBytes(20))
const issuer = 'codx-junior'
const account = `admin@${hostname}`
const passwordSalt = crypto.randomBytes(16)
const passwordHash = crypto.scryptSync(password, passwordSalt, 64)
const sessionSecret = crypto.randomBytes(32)
const config = {
  username: 'admin',
  passwordSalt: passwordSalt.toString('base64'),
  passwordHash: passwordHash.toString('base64'),
  totpSecret,
  totpDigits: 6,
  totpPeriod: 30,
  totpIssuer: issuer,
  totpAccount: account,
  sessionSecret: sessionSecret.toString('base64'),
  sessionIdleSeconds: 172800,
  cookieRefreshSeconds: 3600,
  cookieName: '__Secure-cj_dsh_gate',
}
fs.writeFileSync(configPath, `${JSON.stringify(config, null, 2)}\n`, { mode: 0o600 })
const otpauth = `otpauth://totp/${encodeURIComponent(account)}?secret=${totpSecret}&issuer=${encodeURIComponent(issuer)}&algorithm=SHA1&digits=6&period=30`
console.log(`${password} ${totpSecret} ${otpauth}`)
NODE
chown cj-dsh-auth:cj-dsh-auth /var/lib/cj-dsh-auth/config.json
chmod 600 /var/lib/cj-dsh-auth/config.json
read -r ADMIN_PASS TOTP_SECRET OTP_URI < "$APP_DIR/dsh-gate-secrets"
chmod 600 "$APP_DIR/dsh-gate-secrets"
umask 022

cat > /var/lib/cj-dsh-auth/server.mjs <<'NODE'
import {
  createHash,
  createHmac,
  randomBytes,
  scryptSync,
  timingSafeEqual,
} from 'node:crypto'
import {
  closeSync,
  fstatSync,
  openSync,
  readFileSync,
  readSync,
  renameSync,
  writeFileSync,
} from 'node:fs'
import { createServer } from 'node:http'

const CONFIG_PATH = process.env.CJ_DSH_GATE_CONFIG || '/var/lib/cj-dsh-auth/config.json'
const DSH_LOG = process.env.CJ_DSH_LOG || '/var/log/cj-dsh.log'
const HOST = '127.0.0.1'
const PORT = Number(process.env.CJ_DSH_GATE_PORT || 3081)
const config = JSON.parse(readFileSync(CONFIG_PATH, 'utf8'))
const COOKIE_NAME = config.cookieName || '__Secure-cj_dsh_gate'
const SESSION_IDLE_SECONDS = Number(
  config.sessionIdleSeconds || config.sessionMaxAgeSeconds || 172800
)
const COOKIE_REFRESH_SECONDS = Number(config.cookieRefreshSeconds || 3600)
const SESSIONS_FILE = process.env.CJ_DSH_GATE_SESSIONS || '/var/lib/cj-dsh-auth/sessions.json'
const SESSION_IDLE_MS = SESSION_IDLE_SECONDS * 1000
const TOTP_DIGITS = Number(config.totpDigits || 6)
const TOTP_PERIOD = Number(config.totpPeriod || 30)
const SESSION_SECRET = Buffer.from(config.sessionSecret, 'base64')
const TOTP_KEY = base32Decode(config.totpSecret)
const MAX_FAILURES = 5
const FAILURE_WINDOW_MS = 10 * 60 * 1000
const LOCK_MS = 5 * 60 * 1000
const ATTEMPTS = new Map()
const SESSIONS = loadSessions()
let sessionsPersistedAt = 0
const CSP =
  "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"

function nowSeconds() {
  return Math.floor(Date.now() / 1000)
}

function base32Decode(value) {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'
  const clean = String(value || '')
    .toUpperCase()
    .replace(/=+$/g, '')
    .replace(/\s+/g, '')
  let bits = 0
  let current = 0
  const bytes = []
  for (const char of clean) {
    const index = alphabet.indexOf(char)
    if (index < 0) throw new Error('invalid TOTP secret')
    current = (current << 5) | index
    bits += 5
    if (bits >= 8) {
      bytes.push((current >>> (bits - 8)) & 0xff)
      bits -= 8
      current &= (1 << bits) - 1
    }
  }
  return Buffer.from(bytes)
}

function sha256(value) {
  return createHash('sha256').update(String(value)).digest()
}

function safeEqual(left, right) {
  return timingSafeEqual(sha256(left), sha256(right))
}

function verifyPassword(value) {
  if (typeof value !== 'string' || value.length > 1024) return false
  let derived
  try {
    derived = scryptSync(value, Buffer.from(config.passwordSalt, 'base64'), 64)
  } catch {
    return false
  }
  const expected = Buffer.from(config.passwordHash, 'base64')
  return derived.length === expected.length && timingSafeEqual(derived, expected)
}

function totpCode(counter) {
  const message = Buffer.alloc(8)
  message.writeUInt32BE(Math.floor(counter / 0x100000000), 0)
  message.writeUInt32BE(counter >>> 0, 4)
  const digest = createHmac('sha1', TOTP_KEY).update(message).digest()
  const offset = digest[digest.length - 1] & 0x0f
  const binary =
    ((digest[offset] & 0x7f) << 24) |
    ((digest[offset + 1] & 0xff) << 16) |
    ((digest[offset + 2] & 0xff) << 8) |
    (digest[offset + 3] & 0xff)
  return String(binary % 10 ** TOTP_DIGITS).padStart(TOTP_DIGITS, '0')
}

function verifyTotp(value) {
  const code = String(value || '').replace(/\s+/g, '')
  if (!/^\d{6}$/.test(code)) return false
  const step = Math.floor(Date.now() / 1000 / TOTP_PERIOD)
  for (let delta = -1; delta <= 1; delta += 1) {
    if (safeEqual(code, totpCode(step + delta))) return true
  }
  return false
}

function loadSessions() {
  try {
    const parsed = JSON.parse(readFileSync(SESSIONS_FILE, 'utf8'))
    const now = Date.now()
    const sessions = new Map()
    for (const [id, record] of Object.entries(parsed.sessions || {})) {
      if (typeof id !== 'string' || id.length < 20) continue
      if (!record || !Number.isFinite(record.lastSeen)) continue
      if (now - record.lastSeen > SESSION_IDLE_MS) continue
      sessions.set(id, {
        created: Number.isFinite(record.created) ? record.created : record.lastSeen,
        lastSeen: record.lastSeen,
      })
    }
    return sessions
  } catch {
    return new Map()
  }
}

function persistSessions(force = false) {
  const now = Date.now()
  if (!force && now - sessionsPersistedAt < 5000) return
  sessionsPersistedAt = now
  const temporary = `${SESSIONS_FILE}.${process.pid}.tmp`
  try {
    writeFileSync(
      temporary,
      `${JSON.stringify({ version: 1, sessions: Object.fromEntries(SESSIONS) })}\n`,
      { mode: 0o600 }
    )
    renameSync(temporary, SESSIONS_FILE)
  } catch (error) {
    console.error('cj-dsh-auth: could not persist sessions:', error.message)
  }
}

function sessionCookieValue(id) {
  const issued = nowSeconds()
  const payload = `v2.${id}.${issued}`
  const signature = createHmac('sha256', SESSION_SECRET).update(payload).digest('base64url')
  return `${payload}.${signature}`
}

function createSession() {
  const id = randomBytes(24).toString('base64url')
  const now = Date.now()
  SESSIONS.set(id, { created: now, lastSeen: now })
  persistSessions(true)
  return {
    name: COOKIE_NAME,
    value: sessionCookieValue(id),
    maxAge: SESSION_IDLE_SECONDS,
  }
}

function cookieHeader(value, maxAge) {
  return `${COOKIE_NAME}=${value}; Path=/dsh/; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Lax`
}

function parseSessionToken(token) {
  if (typeof token !== 'string' || token.length > 512) return null
  const parts = token.split('.')
  if (parts.length !== 4 || parts[0] !== 'v2') return null
  const payload = parts.slice(0, 3).join('.')
  const expected = createHmac('sha256', SESSION_SECRET).update(payload).digest('base64url')
  if (!safeEqual(parts[3], expected)) return null
  const issuedAt = Number(parts[2])
  if (!Number.isFinite(issuedAt)) return null
  return { id: parts[1], issuedAt }
}

function authenticateSession(req) {
  const parsed = parseSessionToken(cookieValue(req, COOKIE_NAME))
  if (!parsed) return null
  const record = SESSIONS.get(parsed.id)
  if (!record) return null
  const now = Date.now()
  if (now - record.lastSeen > SESSION_IDLE_MS) {
    SESSIONS.delete(parsed.id)
    persistSessions(true)
    return null
  }
  record.lastSeen = now
  persistSessions()
  return {
    id: parsed.id,
    refreshed: nowSeconds() - parsed.issuedAt >= COOKIE_REFRESH_SECONDS
      ? sessionCookieValue(parsed.id)
      : '',
    maxAge: SESSION_IDLE_SECONDS,
  }
}

function cookieValue(req, name) {
  const header = req.headers.cookie || ''
  for (const part of header.split(';')) {
    const index = part.indexOf('=')
    if (index < 0) continue
    if (part.slice(0, index).trim() !== name) continue
    const value = part.slice(index + 1).trim()
    try {
      return decodeURIComponent(value)
    } catch {
      return value
    }
  }
  return ''
}

function clientIp(req) {
  const header = req.headers['x-real-ip']
  const value = Array.isArray(header) ? header[0] : header
  return String(value || req.socket.remoteAddress || 'unknown').slice(0, 128)
}

function attemptState(ip) {
  const now = Date.now()
  let state = ATTEMPTS.get(ip)
  if (!state || now - state.windowStart > FAILURE_WINDOW_MS) {
    state = { windowStart: now, failures: 0, lockedUntil: 0 }
    ATTEMPTS.set(ip, state)
  }
  return state
}

function lockedFor(ip) {
  const state = attemptState(ip)
  return Math.max(0, state.lockedUntil - Date.now())
}

function recordFailure(ip) {
  const state = attemptState(ip)
  state.failures += 1
  if (state.failures >= MAX_FAILURES) state.lockedUntil = Date.now() + LOCK_MS
  if (ATTEMPTS.size > 5000) {
    for (const [key, value] of ATTEMPTS) {
      if (Date.now() - value.windowStart > FAILURE_WINDOW_MS && value.lockedUntil < Date.now()) {
        ATTEMPTS.delete(key)
      }
    }
  }
}

function clearFailures(ip) {
  ATTEMPTS.delete(ip)
}

function currentLaunchPath() {
  try {
    const fd = openSync(DSH_LOG, 'r')
    try {
      const info = fstatSync(fd)
      const length = Math.min(131072, info.size)
      const buffer = Buffer.alloc(length)
      readSync(fd, buffer, 0, length, info.size - length)
      const text = buffer.toString('utf8').replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, '')
      let candidate = ''
      for (const line of text.split(/\r?\n/)) {
        if (line.includes('dsh web:')) candidate = line
      }
      const match = candidate.match(/https?:\/\/[^\s"'<>]+/)
      if (!match) return '/dsh/'
      const url = new URL(match[0])
      if (!url.pathname.startsWith('/dsh/')) return '/dsh/'
      if (!url.searchParams.get('token')) return '/dsh/'
      return url.pathname + url.search
    } finally {
      closeSync(fd)
    }
  } catch {
    return '/dsh/'
  }
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
  })
}

function loginPage(message = '') {
  const alert = message ? `<p class="error" role="alert">${escapeHtml(message)}</p>` : ''
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>DeepSeek Harness - sign in</title>
<style>
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #0b0b10; color: #f2f2f5; font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
main { width: min(92vw, 380px); padding: 28px; border: 1px solid #262633; border-radius: 16px; background: #12121a; box-shadow: 0 20px 60px rgba(0,0,0,.45); }
.kicker { margin: 0 0 6px; color: #c084fc; font-size: 12px; letter-spacing: .12em; text-transform: uppercase; }
h1 { margin: 0 0 8px; font-size: 20px; }
p { margin: 0 0 16px; color: #a6a6b5; font-size: 13px; line-height: 1.5; }
label { display: block; margin: 12px 0 6px; color: #c9c9d6; font-size: 12px; font-weight: 600; }
input { width: 100%; padding: 11px 12px; border: 1px solid #303044; border-radius: 9px; background: #0c0c13; color: #f7f7fb; font: inherit; outline: none; }
input:focus { border-color: #a855f7; box-shadow: 0 0 0 3px rgba(168,85,247,.2); }
button { width: 100%; margin-top: 18px; padding: 11px 12px; border: 0; border-radius: 9px; background: linear-gradient(135deg, #dc28aa, #8f008f); color: white; font: inherit; font-weight: 700; cursor: pointer; }
.error { padding: 10px 12px; border: 1px solid #6b2435; border-radius: 9px; background: #2b1118; color: #ffb4c2; }
.fine { margin: 16px 0 0; font-size: 11px; color: #7d7d90; }
</style>
</head>
<body>
<main>
<p class="kicker">DeepSeek Harness</p>
<h1>Sign in</h1>
<p>Use the password and the current 6-digit code from your authenticator app.</p>
${alert}
<form method="post" action="/dsh-auth/login" autocomplete="on">
<label for="username">Username</label>
<input id="username" name="username" type="text" autocomplete="username" value="${escapeHtml(config.username)}" required>
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required autofocus>
<label for="code">Authenticator code</label>
<input id="code" name="code" type="text" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{6,8}" maxlength="8" placeholder="123456" required>
<button type="submit">Sign in</button>
</form>
<p class="fine">Protected by a password and a TOTP code generator.</p>
</main>
</body>
</html>
`
}

function respond(res, status, { body = '', type = 'text/plain; charset=utf-8', headers = {} } = {}) {
  if (res.headersSent) {
    res.end()
    return
  }
  res.setHeader('Cache-Control', 'no-store')
  res.setHeader('Pragma', 'no-cache')
  res.setHeader('X-Content-Type-Options', 'nosniff')
  res.setHeader('X-Frame-Options', 'DENY')
  res.setHeader('Referrer-Policy', 'no-referrer')
  for (const [name, value] of Object.entries(headers)) res.setHeader(name, value)
  const payload = Buffer.from(body)
  res.writeHead(status, { 'Content-Type': type, 'Content-Length': payload.length })
  res.end(payload)
}

function redirect(res, location, headers = {}) {
  respond(res, 302, { body: '', headers: { Location: location, ...headers } })
}

function readBody(req, limit = 8192) {
  return new Promise((resolve, reject) => {
    const chunks = []
    let size = 0
    let settled = false
    req.on('data', (chunk) => {
      if (settled) return
      size += chunk.length
      if (size > limit) {
        settled = true
        req.resume()
        reject(new Error('request body too large'))
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      if (settled) return
      settled = true
      resolve(Buffer.concat(chunks).toString('utf8'))
    })
    req.on('error', (error) => {
      if (settled) return
      settled = true
      reject(error)
    })
  })
}

function sameOrigin(req) {
  const origin = req.headers.origin
  if (!origin) return true
  try {
    return new URL(String(origin)).host === String(req.headers.host || '')
  } catch {
    return false
  }
}

async function handleLogin(req, res) {
  if (req.method === 'GET' || req.method === 'HEAD') {
    respond(res, 200, {
      body: loginPage(),
      type: 'text/html; charset=utf-8',
      headers: { 'Content-Security-Policy': CSP },
    })
    return
  }
  if (req.method !== 'POST') {
    respond(res, 405, { body: 'method not allowed\n', headers: { Allow: 'GET, POST' } })
    return
  }
  if (!sameOrigin(req)) {
    respond(res, 403, { body: 'forbidden\n' })
    return
  }
  const ip = clientIp(req)
  const waitMs = lockedFor(ip)
  if (waitMs > 0) {
    respond(res, 429, {
      body: loginPage('Too many failed attempts. Try again later.'),
      type: 'text/html; charset=utf-8',
      headers: {
        'Retry-After': String(Math.ceil(waitMs / 1000)),
        'Content-Security-Policy': CSP,
      },
    })
    return
  }
  let body
  try {
    body = await readBody(req)
  } catch {
    respond(res, 413, { body: 'request body too large\n' })
    return
  }
  const form = new URLSearchParams(body)
  const username = String(form.get('username') || '')
  const password = String(form.get('password') || '')
  const code = String(form.get('code') || '')
  const usernameOk = safeEqual(username, config.username)
  const passwordOk = verifyPassword(password)
  const codeOk = verifyTotp(code)
  if (!(usernameOk && passwordOk && codeOk)) {
    recordFailure(ip)
    console.log(`cj-dsh-auth: failed sign-in from ${ip}`)
    respond(res, 401, {
      body: loginPage('Invalid username, password, or authenticator code.'),
      type: 'text/html; charset=utf-8',
      headers: { 'Content-Security-Policy': CSP },
    })
    return
  }
  clearFailures(ip)
  const session = createSession()
  console.log(`cj-dsh-auth: successful sign-in from ${ip}`)
  redirect(res, currentLaunchPath(), {
    'Set-Cookie': cookieHeader(session.value, session.maxAge),
  })
}

function handleVerify(req, res) {
  const session = authenticateSession(req)
  if (!session) {
    respond(res, 401, { body: 'authentication required\n' })
    return
  }
  const headers = session.refreshed
    ? { 'Set-Cookie': cookieHeader(session.refreshed, session.maxAge) }
    : {}
  respond(res, 200, { body: 'ok\n', headers })
}

function handleLogout(req, res) {
  const parsed = parseSessionToken(cookieValue(req, COOKIE_NAME))
  if (parsed && SESSIONS.delete(parsed.id)) persistSessions(true)
  redirect(res, '/dsh-auth/login', {
    'Set-Cookie': cookieHeader('', 0),
  })
}

const server = createServer(async (req, res) => {
  try {
    const url = new URL(req.url || '/', 'http://gate.invalid')
    if (url.pathname === '/dsh-auth/login') {
      await handleLogin(req, res)
      return
    }
    if (url.pathname === '/dsh-auth/verify') {
      handleVerify(req, res)
      return
    }
    if (url.pathname === '/dsh-auth/logout') {
      handleLogout(req, res)
      return
    }
    if (url.pathname === '/dsh-auth/healthz') {
      respond(res, 200, { body: 'ok\n' })
      return
    }
    respond(res, 404, { body: 'not found\n' })
  } catch (error) {
    console.error('cj-dsh-auth:', error)
    respond(res, 500, { body: 'internal error\n' })
  }
})
server.requestTimeout = 15000
server.headersTimeout = 10000
setInterval(() => {
  const now = Date.now()
  let removed = false
  for (const [id, record] of SESSIONS) {
    if (now - record.lastSeen > SESSION_IDLE_MS) {
      SESSIONS.delete(id)
      removed = true
    }
  }
  if (removed) persistSessions(true)
}, 60 * 60 * 1000).unref()
server.listen(PORT, HOST, () => {
  console.log(`cj-dsh-auth: listening on ${HOST}:${PORT}`)
})
NODE
chmod 0644 /var/lib/cj-dsh-auth/server.mjs

cat > /etc/systemd/system/cj-dsh-auth.service <<'UNIT'
[Unit]
Description=DSH password and TOTP gate
After=network.target

[Service]
User=cj-dsh-auth
Group=cj-dsh-auth
Environment=CJ_DSH_GATE_CONFIG=/var/lib/cj-dsh-auth/config.json
Environment=CJ_DSH_LOG=/var/log/cj-dsh.log
ExecStart=/usr/bin/node /var/lib/cj-dsh-auth/server.mjs
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT

: "${CODX_JUNIOR_AI_URL:?CODX_JUNIOR_AI_URL is required}"
: "${CODX_JUNIOR_AI_KEY:?CODX_JUNIOR_AI_KEY is required}"
: "${CODX_JUNIOR_AI_MODEL:?CODX_JUNIOR_AI_MODEL is required}"
node - <<'NODE'
const fs = require('node:fs')
const path = require('node:path')
const home = '/var/lib/dsh/.dsh'
const url = String(process.env.CODX_JUNIOR_AI_URL || '')
const key = String(process.env.CODX_JUNIOR_AI_KEY || '')
const model = String(process.env.CODX_JUNIOR_AI_MODEL || '')
const quote = (value) => JSON.stringify(String(value))
if (!url || !key || !model) {
  console.error('CODX_JUNIOR_AI_URL, CODX_JUNIOR_AI_KEY and CODX_JUNIOR_AI_MODEL are required')
  process.exit(1)
}
// The wallet id is the gateway credential: keep it in DSH's credentials
// store, never in the provider configuration or the process environment.
fs.writeFileSync(
  path.join(home, '.credentials.yaml'),
  ['version: 1', 'refs:', `  CODX_JUNIOR_AI_KEY: ${quote(key)}`, ''].join('\n'),
  { mode: 0o600 }
)
// Register the codx-junior gateway as a pi-ai OpenAI-compatible provider and
// make its model the default for new DSH sessions.
fs.writeFileSync(
  path.join(home, 'cordis.patch.yml'),
  [
    '- insert:',
    '    - id: llm-pi-ai-codx-junior',
    "      name: '@deepseek-ai/dsh-llm-pi-ai/provider'",
    '      config:',
    '        provider: codx-junior',
    '        displayName: codx-junior AI',
    '        apiKeyEnv: CODX_JUNIOR_AI_KEY',
    '        api: openai-completions',
    `        baseURL: ${quote(url)}`,
    '        compat:',
    '          maxTokensField: max_tokens',
    '          supportsStore: false',
    '          supportsReasoningEffort: true',
    '          requiresReasoningContentOnAssistantMessages: true',
    '          thinkingFormat: deepseek',
    '        models:',
    `          - id: ${quote(model)}`,
    '            contextWindow: 65536',
    '            maxTokens: 8192',
    '            reasoningEfforts:',
    '              off:',
    '              low: low',
    '              high: high',
    '              max: max',
    '- id: agent-default-model',
    '  config:',
    '    provider: codx-junior',
    `    model: ${quote(model)}`,
    '',
  ].join('\n'),
  { mode: 0o644 }
)
NODE
chown -R dsh:dsh /var/lib/dsh/.dsh
chmod 700 /var/lib/dsh/.dsh
chmod 600 /var/lib/dsh/.dsh/.credentials.yaml
chmod 644 /var/lib/dsh/.dsh/cordis.patch.yml

# DSH prints its launch URL to stdout on startup. Keep that output in the
# journal, and tee it to a file so the gate can pick up the current process
# token without needing journal access. The file stays narrow: dsh writes it,
# the gate's group can read it.
touch /var/log/cj-dsh.log
chown dsh:cj-dsh-auth /var/log/cj-dsh.log
chmod 0640 /var/log/cj-dsh.log
install -d -m 755 /opt/cj-dsh/bin
cat > /opt/cj-dsh/bin/dsh <<'WRAPPER'
#!/usr/bin/env bash
exec > >(tee -a /var/log/cj-dsh.log) 2>&1
exec /usr/bin/dsh "$@"
WRAPPER
chmod 0755 /opt/cj-dsh/bin/dsh

cat > /etc/systemd/system/cj-dsh.service <<UNIT
[Unit]
Description=DeepSeek Harness web UI
After=network-online.target
Wants=network-online.target

[Service]
User=dsh
Group=dsh
Environment=HOME=/var/lib/dsh
Environment=DSH_HOME=/var/lib/dsh/.dsh
# Agents manage the whole guest (packages, nginx, services) through sudo:
# full filesystem access with no sandbox escalation or approval prompts.
Environment=DSH_PERMISSION_MODE=danger-full-access
WorkingDirectory=/var/lib/dsh
ExecStart=/opt/cj-dsh/bin/dsh --profile web --no-open --host 127.0.0.1 --port 3080 --trusted-host $CJ_HOSTNAME --public-url https://$CJ_HOSTNAME/dsh/
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/nginx/sites-available/cj-dsh <<'NGINX'
limit_req_zone $binary_remote_addr zone=cj_dsh_login:10m rate=30r/m;

server {
  listen 80 default_server;
  listen [::]:80 default_server;
  server_name _;
  client_max_body_size 100m;
  location = /dsh {
    return 301 /dsh/$is_args$args;
  }
  location = / {
    return 302 /dsh/;
  }
  location = /dsh-auth/login {
    limit_req zone=cj_dsh_login burst=10 nodelay;
    proxy_pass http://127.0.0.1:3081;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
  }
  location = /dsh-auth/logout {
    limit_req zone=cj_dsh_login burst=10 nodelay;
    proxy_pass http://127.0.0.1:3081;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
  }
  location /dsh-auth/ {
    return 404;
  }
  location = /_dsh_gate {
    internal;
    proxy_pass http://127.0.0.1:3081/dsh-auth/verify;
    proxy_pass_request_body off;
    proxy_set_header Content-Length "";
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Original-URI $request_uri;
    proxy_set_header Cookie $http_cookie;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
  }
  location @dsh_gate_login {
    return 302 /dsh-auth/login;
  }
  location /dsh/ {
    proxy_pass http://127.0.0.1:3080/;
    auth_request /_dsh_gate;
    auth_request_set $dsh_gate_session $upstream_http_set_cookie;
    add_header Set-Cookie $dsh_gate_session always;
    error_page 401 = @dsh_gate_login;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    # DSH serves from the listener root; this mount is its /dsh/ prefix.
    proxy_cookie_path / /dsh/;
    proxy_cookie_flags ~.* secure;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    proxy_buffering off;
  }
}
NGINX
rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/cj-dsh /etc/nginx/sites-enabled/cj-dsh
nginx -t
systemctl daemon-reload
systemctl enable --now cj-dsh-auth.service
systemctl is-active --quiet cj-dsh-auth.service
systemctl enable --now nginx
# The nginx package may already have started with its default site; reload so
# the generated DSH site actually replaces it.
systemctl reload nginx
systemctl enable --now cj-dsh.service
LAUNCH_URL=""
for _ in $(seq 1 90); do
  LAUNCH_URL=$(journalctl -u cj-dsh --no-pager -o cat 2>/dev/null | sed -E 's/\x1b\[[0-9;]*[A-Za-z]//g' | grep -F 'dsh web:' | tail -n 1 | grep -oE 'https?://[^ ]+' || true)
  if [ -n "$LAUNCH_URL" ]; then break; fi
  sleep 2
done
if [ -z "$LAUNCH_URL" ]; then
  echo "cj-dsh: DSH did not print its launch URL" >&2
  exit 1
fi
# Fail the deployment instead of leaving an unusable or unprotected instance.
for _ in $(seq 1 30); do
  curl -fsS --max-time 3 http://127.0.0.1:3081/dsh-auth/healthz >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS --max-time 3 http://127.0.0.1:3081/dsh-auth/healthz >/dev/null
GATE_STATUS=$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1/dsh/ || true)
if [ "$GATE_STATUS" != "302" ]; then
  echo "cj-dsh: the password gate did not redirect /dsh/ (HTTP ${GATE_STATUS:-none})" >&2
  exit 1
fi
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/dsh/
Password gate: https://$CJ_HOSTNAME/dsh-auth/login
Username: admin
Password: $ADMIN_PASS
2FA: TOTP (authenticator app / code generator), 6 digits, 30 seconds
2FA setup key: $TOTP_SECRET
2FA otpauth URI: $OTP_URI
Session: stays signed in while active; expires after 2 days without activity.
After the password and 2FA code, the gate opens the current DSH launch URL.
DSH launch URL (contains the one-time process token): $LAUNCH_URL
The DSH token changes when DSH restarts. If this URL stopped working: journalctl -u cj-dsh -n 200 --no-pager | grep 'dsh web:'
Open the DSH launch URL to sign in. DSH authenticates with its process token; nginx forwards to DSH only after the password and TOTP gate.
EOF
rm -f "$APP_DIR/dsh-gate-secrets"
