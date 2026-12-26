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
  for (const [field, limit] of [
    ['category', 40],
    ['description', 500],
    ['website', 500],
    ['documentation', 500],
    ['logo_url', 500],
  ]) {
    if (manifest[field] !== undefined && manifest[field] !== null &&
        (typeof manifest[field] !== 'string' || manifest[field].trim().length > limit)) {
      fail(label, `${field} must be a string of at most ${limit} characters`)
    }
  }
  if (manifest.tags !== undefined &&
      (!Array.isArray(manifest.tags) || manifest.tags.some((tag) => typeof tag !== 'string'))) {
    fail(label, 'tags must be an array of strings')
  }
  if (manifest.port !== undefined && manifest.port !== null &&
      (!Number.isInteger(manifest.port) || manifest.port < 1 || manifest.port > 65535)) {
    fail(label, 'port must be null or an integer between 1 and 65535')
  }
  if (!['http://', 'https://', '/'].some((prefix) => String(manifest.logo_url || '').startsWith(prefix)) &&
      manifest.logo_url) {
    fail(label, 'logo_url must be an http(s) URL or an absolute path')
  }
  if (manifest.env !== undefined) {
    const env = manifest.env
    if (!env || typeof env !== 'object' || Array.isArray(env)) {
      fail(label, 'env must be an object of variable definitions')
    } else {
      const names = Object.keys(env)
      if (names.length > 64) fail(label, 'env can declare at most 64 variables')
      const reserved = ['CODX_JUNIOR_AI_URL', 'CODX_JUNIOR_AI_KEY', 'CODX_JUNIOR_AI_MODEL']
      const allowed = new Set(['description', 'default', 'required', 'secret'])
      for (const name of names) {
        if (!/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(name)) {
          fail(label, `env.${name} is not a valid variable name`)
        }
        const entry = env[name]
        if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
          fail(label, `env.${name} must be an object`)
          continue
        }
        for (const key of Object.keys(entry)) {
          if (!allowed.has(key)) fail(label, `env.${name} has unknown field ${key}`)
        }
        if (entry.description !== undefined &&
            (typeof entry.description !== 'string' || entry.description.length > 500)) {
          fail(label, `env.${name}.description must be a string of at most 500 characters`)
        }
        if (entry.default !== undefined) {
          if (typeof entry.default !== 'string' || entry.default.length > 4096) {
            fail(label, `env.${name}.default must be a string of at most 4096 characters`)
          }
          if (reserved.includes(name)) {
            fail(label, `env.${name}.default is not allowed on a reserved AI variable`)
          }
        }
        for (const field of ['required', 'secret']) {
          if (entry[field] !== undefined && typeof entry[field] !== 'boolean') {
            fail(label, `env.${name}.${field} must be a boolean`)
          }
        }
      }
      const declared = reserved.filter((name) => Object.prototype.hasOwnProperty.call(env, name))
      if (declared.length > 0 && declared.length < reserved.length) {
        fail(label, 'env must declare all three reserved AI variables (CODX_JUNIOR_AI_URL, CODX_JUNIOR_AI_KEY, CODX_JUNIOR_AI_MODEL) or none')
      }
    }
  }
  if (manifest.folders !== undefined) {
    if (!Array.isArray(manifest.folders)) fail(label, 'folders must be an array')
    else {
      if (manifest.folders.length > 32) fail(label, 'folders can declare at most 32 folders')
      const seenIds = new Set()
      const seenPaths = new Set()
      const reservedRoots = ['/etc', '/usr', '/bin', '/sbin', '/lib', '/lib64', '/boot', '/dev', '/proc', '/sys', '/run', '/root', '/var', '/home']
      for (const [index, entry] of manifest.folders.entries()) {
        const where = `folders[${index}]`
        if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
          fail(label, `${where} must be an object`)
          continue
        }
        for (const key of Object.keys(entry)) {
          if (!['id', 'path', 'description'].includes(key)) fail(label, `${where} has unknown field ${key}`)
        }
        const folderId = String(entry.id || '').toLowerCase()
        if (!/^[a-z0-9][a-z0-9-]{0,39}$/.test(folderId)) fail(label, `${where}.id must match [a-z0-9][a-z0-9-]{0,39}`)
        else if (seenIds.has(folderId)) fail(label, `${where}.id repeats folder ${folderId}`)
        else seenIds.add(folderId)
        const rawPath = typeof entry.path === 'string' ? entry.path.trim() : ''
        if (!rawPath.startsWith('/') || !/^\/[A-Za-z0-9._/-]+$/.test(rawPath)) {
          fail(label, `${where}.path must be an absolute folder path with letters, numbers, dots, dashes and slashes`)
        } else {
          const parts = rawPath.split('/').filter(Boolean)
          if (parts.some((part) => part === '.' || part === '..')) {
            fail(label, `${where}.path must not contain . or .. segments`)
          } else {
            const folderPath = `/${parts.join('/')}`
            if (folderPath === '/' || folderPath.length > 128) fail(label, `${where}.path must be an absolute folder path other than /, at most 128 characters`)
            else if (reservedRoots.includes(folderPath)) fail(label, `${where}.path cannot be a system directory root (${folderPath})`)
            else if (seenPaths.has(folderPath)) fail(label, `${where}.path repeats folder ${folderPath}`)
            else seenPaths.add(folderPath)
          }
        }
        if (entry.description !== undefined &&
            (typeof entry.description !== 'string' || entry.description.length > 500)) {
          fail(label, `${where}.description must be a string of at most 500 characters`)
        }
      }
    }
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
