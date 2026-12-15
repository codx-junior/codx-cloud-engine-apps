# Repositories and engine integration

`codx-cloud-engine` turns app repositories into its runtime catalog.

## Configuring sources

`CJ_APP_REPOS` is a comma-separated list. Each entry is either a local folder or
a git URL:

```text
/srv/codx-cloud-engine-apps
https://github.com/codx-junior/codx-cloud-engine-apps.git
https://github.com/org/apps.git#main
https://github.com/org/apps.git#v1.2.3::apps/my-app
```

Source syntax:

- `#ref` pins a branch, tag or commit for a remote repository.
- `::subpath` selects a folder inside the repository. The folder may be a
  repository root, an `apps/` directory, or one app folder.
- A local path may point directly at an app folder; no remote suffix is needed.

If `CJ_APP_REPOS` is unset, the engine defaults to the official repository:

```text
https://github.com/codx-junior/codx-cloud-engine-apps.git
```

Set it to an empty value or `off` to disable repository sync. Remote sources
are cloned into `var/app-repos/` and refreshed on startup and on an explicit
sync. A failed refresh keeps the cached checkout and reports a warning.

## Runtime catalog behaviour

The `apps` table is the runtime catalog. A sync:

- creates rows for new app ids;
- updates repository-owned rows when their content has not been edited locally;
- adopts an existing row when its installable definition is identical to the
  repository app (this upgrades pre-repository catalogs without changing
  content);
- preserves local edits and reports them as skipped unless `force` is used;
- never resurrects a soft-deleted app row.

Each app row records its repository source, path in the repository, semantic
version, migrations and a content hash. The hash is what distinguishes a
repository update from an operator edit.

The repository app's metadata is visible in `GET /v1/apps` and the public
catalog; the installer script remains admin-only.

The engine runs `appRepos` normally after startup configuration is validated.
A missing or unreachable repository does not stop the controller, but it is
reported in the Apps page and in `app_repos.last_error`.

## Admin API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/admin/app-repos` | List environment and operator sources with last sync status. |
| `POST` | `/admin/app-repos` | Add a source (`spec`, optional `label`) and sync. |
| `DELETE` | `/admin/app-repos/:id` | Remove a source; existing catalog rows stay. |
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

## Constraints

- An app source is read but never executed while loading. Only the selected
  app's install script runs, on a fresh guest overlay.
- A repository app must be self-contained: only the install file (and
  migration files) are shipped, not arbitrary sibling assets.
- Repository updates change new servers and rebuilds. Existing running servers
  keep their installed software until rebuilt or explicitly upgraded.

