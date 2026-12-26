#!/bin/sh
# codx-junior ticket worker engine app — native install (no container image).
# Installs Node.js 24 + DeepSeek Harness, writes the worker and runs it as a
# systemd service on port 80. The platform injects the worker token, its URL
# and the customer's AI gateway.
set -e

export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y curl ca-certificates gnupg git ripgrep bubblewrap

# DeepSeek Harness requires Node.js 24.
curl -fsSL https://deb.nodesource.com/setup_24.x | bash -
apt-get install -y nodejs
npm install -g @deepseek-ai/dsh@latest

WORKER_TOKEN=$TICKET_WORKER_TOKEN
WORKER_URL=$TICKET_WORKER_URL
if [ -z "$WORKER_TOKEN" ] || [ -z "$WORKER_URL" ]; then
  echo "[cj-ticket] TICKET_WORKER_TOKEN and TICKET_WORKER_URL are required" >&2
  exit 1
fi

APP_DIR=/opt/cj-ticket-worker
ENV_DIR=/etc/cj-ticket-worker
WORKSPACE=/var/lib/ticket-worker/workspace
DSH_HOME_DIR=/var/lib/ticket-worker/dsh-home
mkdir -p "$APP_DIR" "$ENV_DIR" "$WORKSPACE" "$DSH_HOME_DIR"

cat > "$APP_DIR/server.mjs" <<'TICKET_WORKER_SERVER'
#!/usr/bin/env node
// codx-junior ticket worker — pulls customer ticket jobs and runs DeepSeek
// Harness (DSH) inside the customer's own server.
//
// The platform keeps the ticket, wallet reserve and transcript. This process:
//
//   1. polls POST /api/tickets/worker/leases with its worker token;
//   2. starts DSH headless in a workspace, mounting a per-run MCP patch that
//      points the agent at /api/tickets/worker/mcp with the short-lived run
//      token (only the bound ticket's tools are exposed);
//   3. heartbeats the lease while DSH works, posts progress events, and
//      completes/fails the job. The platform performs every state change and
//      money movement itself.
//
// Environment:
//   TICKET_WORKER_TOKEN     required; the token the platform injected in the app
//   TICKET_WORKER_URL       required; the platform API base URL
//   CODX_JUNIOR_AI_URL/KEY/MODEL   model gateway (injected by the platform)
//   DSH_BIN, DSH_HOME, DSH_PROFILE, DSH_PROVIDER, DSH_MODEL, DSH_TIMEOUT_MS
//   TICKET_WORKER_WORKSPACE workspace directory (default /var/lib/ticket-worker/workspace)
//   TICKET_WORKER_POLL_MS   poll interval (default 5000)
//   TICKET_WORKER_CONCURRENCY jobs run in parallel (default 4, platform cap 5)
//   PORT                    health endpoint port (default 8790)

import { spawn } from 'node:child_process'
import { createServer } from 'node:http'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const BASE_URL = String(process.env.TICKET_WORKER_URL || '').replace(/\/+$/, '')
const TOKEN = String(process.env.TICKET_WORKER_TOKEN || '').trim()
const PORT = Number(process.env.PORT || 8790)
const POLL_MS = Math.max(1000, Number(process.env.TICKET_WORKER_POLL_MS) || 5000)
const WORKSPACE = process.env.TICKET_WORKER_WORKSPACE || '/var/lib/ticket-worker/workspace'
// The customer volumes are mounted under /workspace, so the harness runs with
// /workspace as its session directory: DSH's workspace-write sandbox then
// allows the agent to edit the mounted files without an approval prompt.
const AGENT_WORKSPACE = process.env.TICKET_WORKER_AGENT_WORKSPACE || '/workspace'
const DSH_BIN = process.env.DSH_BIN || 'dsh'
const DSH_PROFILE = process.env.DSH_PROFILE || 'sdk'
const DSH_TIMEOUT_MS = Math.max(10000, Number(process.env.DSH_TIMEOUT_MS) || 30 * 60 * 1000)
// The platform leases at most five jobs per poll. Each job is its own DSH child
// process, so the worker can run several tickets at once; four is the default
// for a CJ11 worker (LLM calls wait on the network, not on the CPU) and can be
// lowered/raised with the environment variable, clamped to the platform cap.
const CONCURRENCY = Math.min(
  5,
  Math.max(1, Math.round(Number(process.env.TICKET_WORKER_CONCURRENCY) || 4))
)
const DSH_HOME = String(process.env.DSH_HOME || join(process.env.HOME || '/root', '.dsh'))
const CODX_AI_URL = String(process.env.CODX_JUNIOR_AI_URL || '').trim()
const CODX_AI_KEY = String(process.env.CODX_JUNIOR_AI_KEY || '').trim()
const CODX_AI_MODEL = String(process.env.CODX_JUNIOR_AI_MODEL || '').trim()
const PLATFORM_AI = Boolean(CODX_AI_URL && CODX_AI_KEY && CODX_AI_MODEL)
const AI_PROVIDER = String(
  process.env.DSH_PROVIDER || (PLATFORM_AI ? 'codx-junior' : 'deepseek-official')
).trim()
const AI_MODEL = String(process.env.DSH_MODEL || CODX_AI_MODEL || 'deepseek-v4-flash').trim()
const VERSION = '1.0.0'

if (!TOKEN || !BASE_URL) {
  console.error('[ticket-worker] TICKET_WORKER_TOKEN and TICKET_WORKER_URL are required; refusing to start.')
  process.exit(1)
}

mkdirSync(WORKSPACE, { recursive: true })
mkdirSync(AGENT_WORKSPACE, { recursive: true })

// The platform AI gateway is OpenAI-compatible, while DSH's built-in DeepSeek
// provider speaks the Messages API. Register the gateway as a pi-ai provider
// and keep the wallet id in DSH's credential store, exactly like the `dsh`
// engine app does.
function ensureProviderConfig() {
  if (!PLATFORM_AI) return
  const quote = (value) => JSON.stringify(String(value))
  mkdirSync(DSH_HOME, { recursive: true })
  writeFileSync(
    join(DSH_HOME, '.credentials.yaml'),
    ['version: 1', 'refs:', `  CODX_JUNIOR_AI_KEY: ${quote(CODX_AI_KEY)}`, ''].join('\n'),
    { mode: 0o600 }
  )
  const models = [...new Set([CODX_AI_MODEL, AI_MODEL].filter(Boolean))]
  const patch = [
    '- insert:',
    '    - id: llm-pi-ai-codx-junior',
    "      name: '@deepseek-ai/dsh-llm-pi-ai/provider'",
    '      config:',
    '        provider: codx-junior',
    '        displayName: codx-junior AI',
    '        apiKeyEnv: CODX_JUNIOR_AI_KEY',
    '        api: openai-completions',
    `        baseURL: ${quote(CODX_AI_URL)}`,
    '        compat:',
    '          maxTokensField: max_tokens',
    '          supportsStore: false',
    '          supportsReasoningEffort: true',
    '          requiresReasoningContentOnAssistantMessages: true',
    '          thinkingFormat: deepseek',
    '        models:',
    ...models.flatMap((id) => [
      `          - id: ${quote(id)}`,
      '            contextWindow: 65536',
      '            maxTokens: 8192',
      '            reasoningEfforts:',
      '              off:',
      '              low: low',
      '              high: high',
      '              max: max',
    ]),
    '- id: agent-default-model',
    '  config:',
    '    provider: codx-junior',
    `    model: ${quote(AI_MODEL)}`,
    '',
  ].join('\n')
  writeFileSync(join(DSH_HOME, 'cordis.patch.yml'), patch, { mode: 0o644 })
}

ensureProviderConfig()

let stopping = false
let activeJobs = 0

function log(...args) {
  console.log(`[ticket-worker] ${new Date().toISOString()}`, ...args)
}

async function api(path, { method = 'POST', body = null, token = TOKEN, timeoutMs = 30000 } = {}) {
  const response = await fetch(`${BASE_URL}${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: body === null ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(timeoutMs),
  })
  const payload = await response.json().catch(() => null)
  if (!response.ok) {
    const error = new Error(payload?.error?.message || `Platform answered HTTP ${response.status}`)
    error.status = response.status
    error.code = payload?.error?.code
    throw error
  }
  return payload
}

// ---------------------------------------------------------------------------
// DSH runtime (stdio JSON-RPC, one child per job)
// ---------------------------------------------------------------------------

function dshEnv() {
  const env = {
    PATH: process.env.PATH || '',
    HOME: process.env.HOME || '',
    TMPDIR: process.env.TMPDIR || '/tmp',
    LANG: process.env.LANG || 'C.UTF-8',
  }
  if (DSH_HOME) env.DSH_HOME = DSH_HOME
  const key = process.env.CODX_JUNIOR_AI_KEY || process.env.DEEPSEEK_API_KEY
  const url = process.env.CODX_JUNIOR_AI_URL || process.env.DEEPSEEK_BASE_URL
  if (key) env.DEEPSEEK_API_KEY = key
  if (url) env.DEEPSEEK_BASE_URL = url
  return env
}

function writeMcpPatch(job) {
  const dir = mkdtempSync(join(tmpdir(), 'cj-ticket-'))
  const path = join(dir, 'mcp.patch.yml')
  const lines = [
    '- insert:',
    '    - id: mcp-ticket',
    "      name: '@deepseek-ai/dsh-mcp-client'",
    '      config:',
    '        serverName: ticket',
    '        transport: streamable-http',
    `        url: ${JSON.stringify(job.mcp?.url || `${BASE_URL}/api/tickets/worker/mcp`)}`,
    '        headers:',
    `          Authorization: ${JSON.stringify(`Bearer ${job.mcp?.token || job.run_token}`)}`,
    '        toolCallTimeoutMs: 120000',
    '        startupTimeoutMs: 15000',
    '        failOnStartupError: false',
    '',
  ]
  writeFileSync(path, lines.join('\n'), { mode: 0o600 })
  return { dir, path }
}

function runDsh(job, { onEvent, onHeartbeat } = {}) {
  return new Promise((resolve, reject) => {
    const patch = writeMcpPatch(job)
    const args = ['--profile', DSH_PROFILE, '--patch', patch.path]
    const command = /\.[cm]?js$/.test(DSH_BIN) ? process.execPath : DSH_BIN
    const spawnArgs = /\.[cm]?js$/.test(DSH_BIN) ? [DSH_BIN, ...args] : args
    const child = spawn(command, spawnArgs, {
      cwd: AGENT_WORKSPACE,
      env: dshEnv(),
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    let buffer = ''
    let stderr = ''
    let nextId = 1
    let settled = false
    let lastAssistant = ''
    let toolCount = 0
    const pending = new Map()
    const sessionId = `ticket-worker-${job.id}`

    const cleanup = () => {
      try {
        rmSync(patch.dir, { recursive: true, force: true })
      } catch {
        /* best effort */
      }
      for (const entry of pending.values()) clearTimeout(entry.timer)
      pending.clear()
    }
    const finish = (error, value) => {
      if (settled) return
      settled = true
      clearTimeout(hardTimeout)
      clearInterval(heartbeatTimer)
      cleanup()
      try {
        child.kill('SIGTERM')
      } catch {
        /* already gone */
      }
      if (error) reject(error)
      else resolve(value)
    }

    const request = (method, params, timeoutMs = DSH_TIMEOUT_MS) =>
      new Promise((res, rej) => {
        const id = nextId
        nextId += 1
        const timer = setTimeout(() => {
          pending.delete(id)
          rej(new Error(`DSH did not answer ${method} in time.`))
        }, timeoutMs)
        pending.set(id, { resolve: res, reject: rej, timer })
        child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`)
      })

    const handle = (line) => {
      let message
      try {
        message = JSON.parse(line)
      } catch {
        stderr = `${stderr}${line}`.slice(-4000)
        return
      }
      if (!message || typeof message !== 'object') return
      if (message.id !== undefined && message.method === undefined) {
        const entry = pending.get(message.id)
        if (!entry) return
        pending.delete(message.id)
        clearTimeout(entry.timer)
        if (message.error) entry.reject(new Error(message.error.message || 'DSH request failed'))
        else entry.resolve(message.result)
        return
      }
      if (message.id !== undefined && message.method) {
        // The remote agent cannot use an approval or ask the customer a
        // question through the worker: refuse explicitly instead of hanging.
        if (message.method === 'approval/request') {
          child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id: message.id, result: { outcome: 'rejected' } })}\n`)
        } else if (message.method === 'user-question/ask') {
          child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id: message.id, result: { cancelled: true } })}\n`)
        } else {
          child.stdin.write(
            `${JSON.stringify({ jsonrpc: '2.0', id: message.id, error: { code: -32601, message: `Unsupported DSH method ${message.method}` } })}\n`
          )
        }
        return
      }
      if (message.method === 'session.event') {
        const event = message.params?.event || {}
        const type = String(event.type || '')
        const data = event.data || {}
        if (type === 'assistant/message') {
          const text = Array.isArray(data.message?.content)
            ? data.message.content.map((block) => (block?.type === 'text' ? block.text : '')).join('\n')
            : String(data.message?.content || '')
          if (text.trim()) lastAssistant = text.trim()
        } else if (type === 'tool/call' && onEvent) {
          toolCount += 1
          const tool = String(data.name || 'tool')
          onEvent({ type: 'tool', text: `Tool: ${tool}`, tool, count: toolCount }).catch(() => {})
        }
      }
    }

    child.stdout.setEncoding('utf8')
    child.stdout.on('data', (chunk) => {
      buffer += chunk
      let index = buffer.indexOf('\n')
      while (index >= 0) {
        const line = buffer.slice(0, index).trim()
        buffer = buffer.slice(index + 1)
        if (line) handle(line)
        index = buffer.indexOf('\n')
      }
    })
    child.stderr.setEncoding('utf8')
    child.stderr.on('data', (chunk) => {
      stderr = `${stderr}${chunk}`.slice(-4000)
    })
    child.on('error', (error) => finish(new Error(`DSH could not start: ${error?.message || error}`)))
    child.on('exit', (code, signal) => {
      if (!settled) finish(new Error(`DSH exited (${signal || code}): ${stderr.split('\n').filter(Boolean).slice(-1)[0] || ''}`))
    })

    const heartbeatMs = Math.max(5000, Number(job.heartbeat_after_ms) || 30000)
    const heartbeatTimer = setInterval(() => {
      if (onHeartbeat) onHeartbeat().catch(() => {})
    }, heartbeatMs)
    const hardTimeout = setTimeout(() => finish(new Error('The ticket run exceeded its time limit.')), DSH_TIMEOUT_MS)

    ;(async () => {
      await request('initialize', {
        cwd: AGENT_WORKSPACE,
        provider: AI_PROVIDER,
        model: AI_MODEL,
        approvalRequests: true,
      })
      const result = await request('session/query', {
        sessionId,
        contentBlocks: [{ type: 'text', text: job.prompt || '' }],
        timeZone: 'UTC',
      })
      if (result?.kind === 'command') throw new Error('DSH interpreted the brief as a slash command.')
      await request('session/wait', { sessionId })
      finish(null, lastAssistant || 'The ticket run finished without a written summary.')
    })().catch((error) => finish(error))
  })
}

// ---------------------------------------------------------------------------
// Job lifecycle
// ---------------------------------------------------------------------------

async function runJob(job) {
  log(`leased ${job.id} (${job.kind} ticket ${job.ticket_reference || job.ticket_id})`)
  let lastEvent = ''
  try {
    const summary = await runDsh(job, {
      onHeartbeat: () => api(`/api/tickets/worker/jobs/${job.id}/heartbeat`, { body: {} }),
      onEvent: async (event) => {
        if (!event?.text || event.text === lastEvent) return
        lastEvent = event.text
        await api(`/api/tickets/worker/jobs/${job.id}/events`, { body: { events: [event] } })
      },
    })
    await api(`/api/tickets/worker/jobs/${job.id}/complete`, {
      body: { summary: String(summary || '').slice(0, 1000) },
      timeoutMs: 60000,
    })
    log(`completed ${job.id}`)
  } catch (error) {
    log(`failed ${job.id}: ${error?.message || error}`)
    await api(`/api/tickets/worker/jobs/${job.id}/fail`, {
      body: { error: String(error?.message || 'The ticket run failed.').slice(0, 500) },
    }).catch((failure) => log(`could not report failure: ${failure?.message || failure}`))
  }
}

// Pull only as many jobs as there is room for, then let every one of them run
// concurrently. `activeJobs` is decremented when a DSH run finishes (success or
// failure), which lets the next poll take the ticket that was waiting.
async function pollAndStart() {
  if (stopping) return false
  const free = CONCURRENCY - activeJobs
  if (free <= 0) return false
  const result = await api('/api/tickets/worker/leases', { body: { limit: free } })
  const leasedJobs = Array.isArray(result?.leases) ? result.leases : []
  if (!leasedJobs.length) return false
  for (const job of leasedJobs) {
    activeJobs += 1
    void runJob(job)
      .catch((error) => log(`job ${job?.id} failed outside its handler: ${error?.message || error}`))
      .finally(() => {
        activeJobs = Math.max(0, activeJobs - 1)
      })
  }
  return true
}

async function loop() {
  while (!stopping) {
    try {
      const started = await pollAndStart()
      if (!started) await new Promise((resolve) => setTimeout(resolve, POLL_MS))
    } catch (error) {
      log(`poll failed: ${error?.message || error}`)
      await new Promise((resolve) => setTimeout(resolve, Math.max(POLL_MS, 10000)))
    }
  }
}

const server = createServer((req, res) => {
  if (req.url === '/health') {
    const body = JSON.stringify({
      ok: true,
      worker: 'ticket-worker',
      version: VERSION,
      busy: activeJobs > 0,
      active_jobs: activeJobs,
      concurrency: CONCURRENCY,
    })
    res.writeHead(200, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) })
    res.end(body)
    return
  }
  res.writeHead(404, { 'Content-Type': 'application/json' })
  res.end(JSON.stringify({ error: 'not_found' }))
})
server.listen(PORT, '0.0.0.0', () => {
  log(`listening on ${PORT}, polling ${BASE_URL}`)
  void loop()
})

for (const signal of ['SIGTERM', 'SIGINT']) {
  process.on(signal, () => {
    stopping = true
    server.close(() => process.exit(0))
    setTimeout(() => process.exit(0), 5000).unref()
  })
}
TICKET_WORKER_SERVER

# systemd EnvironmentFile, root-only. Values are the platform-injected token,
# URL, AI gateway and model (all single-line).
ENV_FILE=$ENV_DIR/env
umask 077
cat > "$ENV_FILE" <<ENV
TICKET_WORKER_TOKEN=$WORKER_TOKEN
TICKET_WORKER_URL=$WORKER_URL
CODX_JUNIOR_AI_URL=$CODX_JUNIOR_AI_URL
CODX_JUNIOR_AI_KEY=$CODX_JUNIOR_AI_KEY
CODX_JUNIOR_AI_MODEL=$CODX_JUNIOR_AI_MODEL
TICKET_WORKER_WORKSPACE=$WORKSPACE
DSH_HOME=$DSH_HOME_DIR
PORT=80
ENV
chmod 600 "$ENV_FILE"
umask 022

cat > /etc/systemd/system/cj-ticket-worker.service <<'UNIT'
[Unit]
Description=codx-junior ticket worker (DeepSeek Harness)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
EnvironmentFile=/etc/cj-ticket-worker/env
ExecStart=/usr/bin/node /opt/cj-ticket-worker/server.mjs
Restart=always
RestartSec=5
KillMode=mixed
TimeoutStopSec=20

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable cj-ticket-worker.service
systemctl restart cj-ticket-worker.service

# The worker answers /health on port 80; only succeed when it is up.
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1/health >/dev/null 2>&1; then break; fi
  sleep 2
done
curl -fsS http://127.0.0.1/health >/dev/null

cat > "$USAGE_FILE" <<USAGE
URL: https://$CJ_HOSTNAME/
Access: API only (worker token required)
Worker: polls $WORKER_URL with the platform-issued token
Workspace: $WORKSPACE
Service: cj-ticket-worker
USAGE
