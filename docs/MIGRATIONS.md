# Versions and migrations

Each app has a semantic `version` in `app.json`. A migration declares how to
move an installed server from one version to another:

```json
{
  "version": "1.1.0",
  "migrations": [
    {
      "from": "1.0.0",
      "to": "1.1.0",
      "script": "migrations/1.0.0-to-1.1.0.sh",
      "description": "Move the service to the new data layout"
    }
  ]
}
```

Each entry has:

| Field | Meaning |
| --- | --- |
| `from` | Exact semantic version installed before the migration. |
| `to` | Exact semantic version after the migration. |
| `script` | Relative path to a self-contained bash migration body. |
| `description` | Optional human-readable reason. |

Rules:

- `from` and `to` are semantic versions and must differ.
- A migration script must stay inside the app folder and pass `bash -n`.
- Migration files follow the same execution contract as `install.sh`: they are
  bash bodies, run as root on the guest, and must be non-interactive.
- Migration scripts receive the same resolved `env` variables as the install
  script; see [Environment variables and AI](ENV.md).
- A version bump should include every migration needed from the previously
  published version. Include a chain for skipped versions.

## How the engine currently handles versions

The catalog records the app `version`, `migrations` and a content hash. A
repository update is detected when that content changes. Existing servers are
not silently upgraded in place: a rebuild re-runs the current install script on
a fresh overlay. The migration declarations are the contract for an upgrade
runner so that in-place upgrades can be added without changing the repository
format.

When adding migrations today:

1. Keep the install script able to install the latest version from scratch.
2. Add one migration per supported previous version.
3. Test the migration chain manually on a throwaway server before publishing.
4. Use `scripts/new-migration.sh` so the manifest stays consistent.

Migration scripts should be idempotent where possible, should back up any data
they replace, and should print meaningful progress to stdout/stderr.
