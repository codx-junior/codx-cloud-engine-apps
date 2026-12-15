# codx-cloud-engine-apps

Versioned deployment presets for `codx-cloud-engine`.

An app is a folder with a JSON manifest, a self-contained install script and
optional migration scripts. The engine can read this repository directly, clone
it from a git URL, or load any other repository or folder that follows the same
format.

## Quick start

```bash
# create a new app folder under apps/
scripts/new-app.sh --id my-app --name "My App" --category Custom

# add an upgrade script and bump the app version
scripts/new-migration.sh --app my-app --from 1.0.0 --to 1.1.0

# validate the repository
scripts/validate.sh
```

Each app lives in its own folder:

```text
apps/<id>/
  app.json          # version, metadata, runtime defaults and file references
  install.sh        # self-contained shell body for a fresh install
  migrations/       # optional from-to shell scripts
```

## Built-in apps

| Id | Category | What it installs |
| --- | --- | --- |
| `dsh` | AI | DeepSeek Harness at `/dsh` behind nginx on port 80 |
| `wordpress` | CMS | WordPress, nginx, PHP-FPM, MariaDB |
| `codx-junior` | AI | the published `codxjuniorai/codx-junior` image |
| `nextcloud` | Files | Nextcloud + MariaDB containers |
| `ghost` | CMS | Ghost + MariaDB containers |
| `gitea` | Dev | Gitea with SQLite and an admin user |
| `gitlab` | Dev | GitLab CE with root password and external URL |
| `grafana` | Monitoring | Grafana OSS with an admin account |
| `prometheus` | Monitoring | Prometheus with a self-scrape config |
| `portainer` | Containers | Portainer CE with the Docker socket |
| `n8n` | Automation | n8n with persistent data |
| `uptime-kuma` | Monitoring | Uptime Kuma with SQLite data |
| `code-server` | Dev | VS Code in the browser with a generated password |
| `jupyter` | AI | JupyterLab with a generated token |
| `static-website` | Website | nginx serving `/var/www/html` |
| `nodejs-website` | Website | Node.js 24 app behind nginx |
| `python-website` | Website | Flask + Gunicorn on port 80 |
| `docker` | Containers | Docker Engine only |
| `postgresql` | Database | PostgreSQL with generated password and an `app` database |
| `redis` | Database | Redis with generated `requirepass` on loopback |

## Use from codx-cloud-engine

The official repository
`https://github.com/codx-junior/codx-cloud-engine-apps.git` is installed by
default in every engine and cannot be removed. `CJ_APP_REPOS` adds custom
sources as a comma-separated list of local folders or git repositories:

```bash
# a custom local checkout or a single app folder
CJ_APP_REPOS=/srv/codx-cloud-engine-apps

# a pinned branch/tag and a subfolder
CJ_APP_REPOS=https://github.com/org/apps.git#v1.2.3::apps/my-app
```

The official source is shown as `official` and cannot be removed. Custom
sources can be added or removed at runtime from **Dashboard › Apps** or the
admin API:

```http
GET    /admin/app-repos
POST   /admin/app-repos       {"spec": "...", "label": "..."}
POST   /admin/app-repos/sync  {"force": false}
DELETE /admin/app-repos/:id   # custom sources only
```

Repository apps are synchronised into the engine catalog. An app row that has
not been edited locally follows its repository version; local edits are kept
unless a sync explicitly uses `force`.

## Documentation

- [App definition and format](docs/FORMAT.md)
- [Repositories and engine integration](docs/REPOSITORIES.md)
- [Authoring apps](docs/AUTHORING.md)
- [Versions and migrations](docs/MIGRATIONS.md)
- [JSON schema](schema/app.schema.json)
