#!/usr/bin/env bash
# Validate every app manifest and shell file in this repository.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
TARGET="${1:-$REPO_DIR}"

if ! command -v node >/dev/null 2>&1; then
  echo "node is required to validate app manifests" >&2
  exit 1
fi

node - "$TARGET" <<'NODE'
const fs = require('node:fs')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

const root = path.resolve(process.argv[2])
const semver = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/
const idPattern = /^[a-z0-9][a-z0-9-]{0,39}$/
const errors = []
let apps = 0

function existsFile(file) {
  try {
    return fs.statSync(file).isFile()
  } catch {
    return false
  }
}

function fail(label, message) {
  errors.push(`${label}: ${message}`)
}

function appDirs(dir) {
  if (existsFile(path.join(dir, 'app.json'))) return [dir]
  const appsDir = path.join(dir, 'apps')
  const base = fs.existsSync(appsDir) && fs.statSync(appsDir).isDirectory() ? appsDir : dir
  return fs
    .readdirSync(base)
    .map((name) => path.join(base, name))
    .filter((candidate) => {
      try {
        return fs.statSync(candidate).isDirectory() && existsFile(path.join(candidate, 'app.json'))
      } catch {
        return false
      }
    })
}

function checkScript(label, file) {
  if (!file.startsWith(root + path.sep)) {
    fail(label, 'file must stay inside the repository')
    return
  }
  if (!existsFile(file)) {
    fail(label, `file not found: ${path.relative(root, file)}`)
    return
  }
  const result = spawnSync('bash', ['-n', file], { encoding: 'utf8' })
  if (result.status !== 0) fail(label, `not valid bash: ${(result.stderr || '').trim()}`)
}

for (const dir of appDirs(root)) {
  apps += 1
  const label = path.relative(root, dir) || '.'
  const manifestPath = path.join(dir, 'app.json')
  let manifest
  try {
    manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'))
  } catch (error) {
    fail(label, `invalid app.json: ${error.message}`)
    continue
  }
  if (manifest.format !== undefined && manifest.format !== 1) fail(label, 'format must be 1')
  if (!idPattern.test(String(manifest.id || ''))) fail(label, 'id must match [a-z0-9][a-z0-9-]{0,39}')
  if (!semver.test(String(manifest.version || ''))) fail(label, 'version must be a semantic version')
  if (!manifest.name || String(manifest.name).length > 80) fail(label, 'name is required and limited to 80 characters')
  if (!manifest.image) fail(label, 'image is required')
  if (manifest.port !== undefined && manifest.port !== null &&
      (!Number.isInteger(manifest.port) || manifest.port < 1 || manifest.port > 65535)) {
    fail(label, 'port must be null or an integer between 1 and 65535')
  }
  if (!['http://', 'https://', '/'].some((prefix) => String(manifest.logo_url || '').startsWith(prefix)) &&
      manifest.logo_url) {
    fail(label, 'logo_url must be an http(s) URL or an absolute path')
  }
  const install = manifest.install === undefined ? 'install.sh' : manifest.install
  if (typeof install !== 'string') fail(label, 'install must be a relative path')
  else checkScript(`${label} install`, path.resolve(dir, install))
  if (manifest.migrations !== undefined) {
    if (!Array.isArray(manifest.migrations)) fail(label, 'migrations must be an array')
    else {
      const seen = new Set()
      for (const [index, entry] of manifest.migrations.entries()) {
        const key = `${entry?.from}->${entry?.to}`
        if (!entry || typeof entry !== 'object') { fail(label, `migrations[${index}] must be an object`); continue }
        if (!semver.test(String(entry.from || ''))) fail(label, `migrations[${index}].from must be a semantic version`)
        if (!semver.test(String(entry.to || ''))) fail(label, `migrations[${index}].to must be a semantic version`)
        if (entry.from === entry.to) fail(label, `migrations[${index}] cannot migrate to itself`)
        if (seen.has(key)) fail(label, `duplicate migration ${key}`)
        seen.add(key)
        if (typeof entry.script !== 'string') fail(label, `migrations[${index}].script must be a relative path`)
        else checkScript(`${label} ${key}`, path.resolve(dir, entry.script))
      }
    }
  }
}

if (!apps) fail(root, 'no app.json found')
if (errors.length) {
  for (const error of errors) console.error(`✗ ${error}`)
  process.exit(1)
}
console.log(`✓ ${apps} app${apps === 1 ? '' : 's'} valid`)
NODE

