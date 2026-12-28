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
  app.json          # version, metadata, runtime defaults, env declarations, folders and file references
  install.sh        # self-contained shell body for a fresh install
  migrations/       # optional from-to shell scripts
```

An app can declare the environment variables its installer expects in the
`app.json` `env` section, with defaults for the ones the user does not need to
fill. Apps that need AI declare the reserved `CODX_JUNIOR_AI_URL`,
`CODX_JUNIOR_AI_KEY` and `CODX_JUNIOR_AI_MODEL` variables; the engine pre-fills
them from the deploying user's wallet id and the codx-junior AI API URL and
chat model, and the user can change them at any time. See
[Environment variables and AI](docs/ENV.md).

Apps also declare the guest folders where they keep important data in the
`app.json` `folders` array (`id`, `path`, `description`). The engine exposes
those folders on the app projection and can map a server volume or host share
onto them so the data persists outside the server disk. The install scripts of
the built-in apps already use these folders as their persistent locations. See
[Persistent folders](docs/FORMAT.md#persistent-folders).

## Built-in apps

| Id | Category | What it installs |
| --- | --- | --- |
| `dsh` | AI | DeepSeek Harness at `/dsh` behind nginx on port 80 |
| `browser-worker` | AI | Internal headless-Chromium worker for paid browser automation (token only) |
| `ticket-worker` | AI | Internal DeepSeek Harness worker that runs a customer's task tickets on their own server (token only) |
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
| `playwright-desktop` | Dev | Debian KDE desktop with Playwright, browser automation, an AI agent and isolated generated tests |
| `android-emulator` | Mobile | KVM-accelerated Android device in the browser with noVNC, ADB and Appium |
| `static-website` | Website | nginx serving `/var/www/html` |
| `nodejs-website` | Website | Node.js 24 app behind nginx |
| `python-website` | Website | Flask + Gunicorn on port 80 |
| `vite-python-website` | Website | Legacy id for the native Vite + FastAPI website builder |
| `codx-junior-website-builder` | Website | Vite dev server and FastAPI behind nginx, with mapped client, API and runtime-log folders |
| `docker` | Containers | Docker Engine only |
| `postgresql` | Database | PostgreSQL with generated password and an `app` database |
| `redis` | Database | Redis with generated `requirepass` on loopback |
| `online-store` | E-commerce | WooCommerce store on WordPress, nginx, PHP-FPM and MariaDB |
| `photo-gallery` | Photos | Lychee photo gallery with albums, sharing and a generated admin account |
| `iaraque` | Website | Iaraque Node.js 24 site with nginx and local SQLite data |
| `photo-editor` | Photos | AI-planned deterministic photo editor with face-shadow lift, makeup, targeted jawline refinement and 4:5 Instagram export |
| `appointments` | Scheduling | Easy!Appointments booking site with MySQL |
| `crm` | CRM | EspoCRM for leads, contacts, companies and pipeline |
| `invoicing` | Finance | Invoice Ninja for invoices, quotes and client payments |
| `email-marketing` | Marketing | Listmonk newsletter and campaign manager with PostgreSQL |
| `helpdesk` | Support | FreeScout shared inbox and ticketing with MariaDB |
| `project-management` | Project management | Vikunja projects, tasks and team lists on SQLite |
| `time-tracking` | Time tracking | Kimai billable hours and timesheets with MySQL |
| `online-courses` | Education | WordPress with Tutor LMS for courses and lessons |
| `contracts` | Documents | DocuSeal contracts, forms and e-signatures on SQLite |
| `odoo` | Business suite | Odoo ERP/CRM, sales, invoicing, inventory and website |
| `prestashop` | E-commerce | PrestaShop storefront with MySQL and auto-install |
| `nitropage` | Website builder | Nitropage visual drag-and-drop website builder |
| `drupal` | CMS | Drupal enterprise CMS with MySQL |
| `mautic` | Marketing | Mautic marketing automation, campaigns and lead nurturing |
| `akaunting` | Finance | Akaunting accounting and bookkeeping |
| `chatwoot` | Support | Chatwoot live chat, shared inbox and website widget |
| `postiz` | Marketing | Postiz social media scheduling across channels |
| `bookstack` | Knowledge base | BookStack team wiki and documentation |
| `umami` | Analytics | Umami privacy-first website analytics |
| `mastodon` | Social media | Mastodon federated social network with PostgreSQL and Redis |
| `peertube` | Social media | PeerTube federated video platform with PostgreSQL and Redis |
| `linkstack` | Social media | LinkStack link-in-bio page builder |
| `penpot` | Design | Penpot design and prototyping workspace |
| `castopod` | Podcasting | Castopod podcast hosting with MySQL, Redis and federation |
| `excalidraw` | Whiteboard | Excalidraw hand-drawn whiteboard and diagram editor |
| `pocketbase` | Mobile backend | PocketBase SQLite backend with auth, storage and REST APIs |
| `directus` | Mobile backend | Directus headless data platform with PostgreSQL |
| `appsmith` | App builder | Appsmith low-code internal and mobile-friendly app builder |
| `nocodb` | No-code database | NocoDB spreadsheet-style no-code database and API |

The **entrepreneur** apps carry the `entrepreneur` tag so the portal can offer
them as a business-ready catalog: online store, bookings, CRM, invoicing, email
marketing, helpdesk, project management, time tracking, online courses,
contracts/e-signatures, ERP, webshops, website builders, CMS, marketing
automation, accounting, live chat, social scheduling, wikis and analytics.

The social/content/mobile set adds self-hosted social networks, video and
podcast publishing, design and whiteboard tools, and mobile app backends and
builders. These apps carry the `social-media`, `content-creation` or
`mobile-development` tags in addition to `entrepreneur` and `business`.

The **starter-kit** apps carry the `starter-kit` tag for people who want a
personal website, blog, shop or hobby project without writing code: WordPress
and Ghost for sites and blogs, WooCommerce (`online-store`) and PrestaShop for
shops, Nitropage for visual pages, Easy!Appointments for bookings, Tutor LMS
(`online-courses`) for classes, LinkStack for a link page, Castopod for a
podcast and Lychee (`photo-gallery`) for photos. The installer prepares the
software and database and gives the owner a browser admin (a generated account
or a first-run setup form), so content is managed without touching the server.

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
- [Environment variables and AI](docs/ENV.md)
- [Repositories and engine integration](docs/REPOSITORIES.md)
- [Authoring apps](docs/AUTHORING.md)
- [Versions and migrations](docs/MIGRATIONS.md)
- [JSON schema](schema/app.schema.json)
