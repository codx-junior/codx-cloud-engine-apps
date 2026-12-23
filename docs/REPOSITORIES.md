# Repositories and engine integration

`codx-cloud-engine` turns app repositories into its runtime catalog.

## Configuring sources

The official repository
`https://github.com/codx-junior/codx-cloud-engine-apps.git` is always present
as the protected `official` source. It cannot be removed through the Apps page
or the API.

`CJ_APP_REPOS` adds custom sources as a comma-separated list. Each entry is
either a local folder or a git URL:

```text
/srv/codx-cloud-engine-apps
https://github.com/org/apps.git#main
https://github.com/org/apps.git#v1.2.3::apps/my-app
```

Source syntax:

- `#ref` pins a branch, tag or commit for a remote repository.
- `::subpath` selects a folder inside the repository. The folder may be a
  repository root, an `apps/` directory, or one app folder.
- A local path may point directly at an app folder; no remote suffix is needed.

The official source defaults to:

```text
https://github.com/codx-junior/codx-cloud-engine-apps.git
```

For air-gapped mirrors or tests, the engine can override that location with
`CJ_APP_OFFICIAL_REPO`; it is still registered as the protected official
source.

An unset or empty `CJ_APP_REPOS` (or `off`) leaves only the official
repository. Remote sources are cloned into `var/app-repos/` and refreshed on
startup and on an explicit sync. A failed refresh keeps the cached checkout
and reports a warning.

## Runtime catalog behaviour

The `apps` table is the runtime catalog. A sync:

- creates rows for new app ids;
- updates repository-owned rows when their content has not been edited locally;
- adopts an existing row when its installable definition is identical to the
  repository app (this upgrades pre-repository catalogs without changing
  content);
- preserves local edits and reports them as skipped unless `force` is used;
- never resurrects a soft-deleted app row;
- lets a repository adopt an app whose previous source has been removed, with
  `force` when its definition changed.

Each app row records its repository source, path in the repository, semantic
version, migrations and a content hash. The hash is what distinguishes a
repository update from an operator edit.

The repository app's metadata is visible in `GET /v1/apps` and the public
catalog; the installer script remains admin-only.

The app's `env` declarations (names, descriptions, defaults, required and
secret flags) are part of its repository definition and follow the same sync
rules as the other manifest fields. Deployment values are stored per deployment
and are never overwritten by a repository sync; the user owns those values and
can change them at any time. A variable added to the manifest later resolves
through the platform and manifest defaults until the user sets a deployment
value.

The engine runs `appRepos` normally after startup configuration is validated.
A missing or unreachable repository does not stop the controller, but it is
reported in the Apps page and in `app_repos.last_error`.

## Admin API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/admin/app-repos` | List environment and operator sources with last sync status. |
| `POST` | `/admin/app-repos` | Add a source (`spec`, optional `label`) and sync. |
| `DELETE` | `/admin/app-repos/:id` | Remove a custom source; the official source answers 409 and existing catalog rows stay. |
| `POST` | `/admin/app-repos/sync` | Sync all sources; body accepts `force`, `update`, `refresh`. |

`POST /admin/app-repos/sync` accepts:

```json
{ "force": false, "update": true, "refresh": true }
```

- `force: true` overwrites a repository-owned app that has local edits.
- `update: false` only adds new apps and adopts matching legacy rows.
- `refresh: false` uses the cached checkout without fetching git.

The Apps page in the console exposes the same sources, a sync action and the
last sync error.

## Installer flow

When a server is created with `"app": "<id>"`, the engine renders the row's
installer into cloud-init vendor-data. The guest writes
`/var/lib/cj-app/{state,usage,install.log}` and the controller collects those
files over qemu-guest-agent into `server_app_deployments`.

Before the install body runs, the engine resolves each variable declared in the
app's `env` section (deployment value, platform AI value, manifest default) and
exports it to the script; migration scripts receive the same environment.
Changing a deployment's values updates that deployment only and is used the
next time the engine renders or re-applies its environment. See
[Environment variables and AI](ENV.md).

## Constraints

- An app source is read but never executed while loading. Only the selected
  app's install script runs, on a fresh guest overlay.
- A repository app must be self-contained: only the install file (and
  migration files) are shipped, not arbitrary sibling assets.
- Repository updates change new servers and rebuilds. Existing running servers
  keep their installed software until rebuilt or explicitly upgraded.
