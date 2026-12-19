# App definition and format

The format version is `1`. An app is a directory containing an `app.json`
manifest and the shell files it references. The directory name is conventionally
the app id.

## Repository layouts

A source can be a repository root or any folder inside it. The engine discovers
apps in this order:

1. If the source itself has `app.json`, it is one app.
2. If the source has an `apps/` directory, every immediate child containing
   `app.json` is an app.
3. Otherwise, every immediate child directory containing `app.json` is an app.

The official repository uses the multi-app layout:

```text
codx-cloud-engine-apps/
  apps/
    dsh/
      app.json
      install.sh
      migrations/
    wordpress/
      app.json
      install.sh
```

A standalone app repository can keep the manifest at its root:

```text
my-app/
  app.json
  install.sh
```

## `app.json`

```json
{
  "format": 1,
  "id": "my-app",
  "version": "1.0.0",
  "name": "My App",
  "category": "Custom",
  "description": "What this app installs and how to use it.",
  "image": "ubuntu-24.04",
  "port": 80,
  "defaults": { "cpus": 1, "memory": 2, "disk": 20 },
  "website": "https://example.com",
  "documentation": "https://example.com/docs",
  "tags": ["custom", "example"],
  "logo_url": "https://example.com/logo.svg",
  "env": {
    "APP_LOCALE": { "description": "Default interface language.", "default": "en" }
  },
  "folders": [
    { "id": "data", "path": "/opt/my-app/data", "description": "Uploads and application data." }
  ],
  "install": "install.sh",
  "migrations": []
}
```

### Required fields

| Field | Type | Notes |
| --- | --- | --- |
| `format` | integer | Must be `1`. Defaults to `1` if omitted. |
| `id` | string | `[a-z0-9][a-z0-9-]{0,39}`. Immutable once servers use it. |
| `version` | string | Semantic version, for example `1.0.0` or `1.2.0-rc.1`. |
| `name` | string | 1–80 characters: letters, numbers, spaces, `. _ ( ) + -`. |
| `image` | string | Engine image name, for example `ubuntu-24.04`. |
| `install` | string | Relative path to the install shell file. Defaults to `install.sh`. |

### Optional fields

| Field | Type | Default | Notes |
| --- | --- | --- | --- |
| `category` | string | `Application` | Free text, up to 40 characters. |
| `description` | string | empty | Up to 500 characters. |
| `port` | integer or `null` | `null` | Web port exposed on the server. `80` takes over the web front door. |
| `defaults` | object | `{ "cpus": 2, "memory": 4, "disk": 40 }` | `cpus` 1–128, `memory` 1–1024 GB, `disk` 10–10240 GB. |
| `website` | string | empty | Up to 500 characters. |
| `documentation` | string | empty | Up to 500 characters. |
| `tags` | array of strings | empty | Lowercased and deduplicated by the engine; at most eight are kept. |
| `logo_url` | string | empty | Absolute `http(s)://` URL or an absolute path. |
| `env` | object | empty | Declared environment variables and their defaults. See [Environment variables and AI](ENV.md). |
| `folders` | array | empty | Persistent folders that a server volume or host share can be mapped onto. See [Persistent folders](#persistent-folders). |
| `migrations` | array | empty | See [Versions and migrations](MIGRATIONS.md). |

Unknown manifest fields are ignored by the current engine, so a newer
repository format can add fields without breaking older engines. A future
format version will use a different `format` value.

## Environment variables

An app can declare the environment variables it expects in `env`:

```json
"env": {
  "CODX_JUNIOR_AI_URL": { "description": "OpenAI-compatible AI endpoint." },
  "CODX_JUNIOR_AI_KEY": { "description": "API key.", "secret": true },
  "CODX_JUNIOR_AI_MODEL": { "description": "Chat model id." },
  "APP_LOCALE": { "description": "Default interface language.", "default": "en" }
}
```

Each key is the variable name and each value may set `description`, `default`,
`required` and `secret`. The engine pre-fills the deployment form from these
declarations, exports the resolved values to the install and migration scripts,
and lets the user change the values later for that deployment.

The names `CODX_JUNIOR_AI_URL`, `CODX_JUNIOR_AI_KEY` and
`CODX_JUNIOR_AI_MODEL` are reserved for apps that need AI. An AI app must
declare all three; the platform initializes them with the deploying user's
wallet id and the codx-junior AI API URL and chat model. Reserved AI keys must
not declare a `default`. See [Environment variables and AI](ENV.md) for the
full contract, resolution rules and validation.

## Persistent folders

An app declares the directories where it keeps important data so the operator
or portal can map a server volume, a host share, or a subfolder of either onto
that path. The guest mount service mounts the mapping before the installer
runs on a fresh boot and before the app starts on every boot, so the same path
is the persistent location.

```json
"folders": [
  {
    "id": "site",
    "path": "/opt/cj-python-site",
    "description": "Website source: a Flask app.py or static index.html files."
  },
  {
    "id": "data",
    "path": "/opt/cj-odoo/data",
    "description": "Odoo filestore, attachments and other runtime data."
  }
]
```

| Field | Type | Notes |
| --- | --- | --- |
| `id` | string | Lowercase identifier `[a-z0-9][a-z0-9-]{0,39}`, unique within the app. Mapping API calls use it as a stable reference. |
| `path` | string | Absolute folder inside the guest, at most 128 characters, without `.` or `..` segments. It cannot be `/` or a system directory root (`/etc`, `/usr`, `/var`, `/home`, …). App-specific subfolders such as `/var/lib/odoo` or `/etc/my-app` are allowed. |
| `description` | string | Up to 500 characters explaining what is stored there and why persisting it matters. |

At most 32 folders may be declared. Keep the install script using exactly the
declared paths; when a mapping is present the engine mounts it at that path
before the app starts. Apps should store important data directly in the
declared folder (not only in a Docker named volume) so mapping it persists the
data.

The API exposes the list on every app projection (`GET /v1/apps`,
`GET /v1/public/apps`, `GET /v1/public/apps/:id`) and on
`server.app.folders`. Map a share with `POST /admin/share-mounts`
(`app_folder` or the declared `mount_point`), or a block volume with
`POST /admin/volume-mounts`. The engine validates the mount point against the
app definition and refuses arbitrary system directories.

## Install script contract

`install` names a bash file inside the app folder. The engine embeds its
contents into the generated cloud-init vendor-data; it does **not** copy other
files from the app folder to the guest. The install file must therefore be
self-contained.

The engine wraps the body in a larger bash script that:

```text
#!/bin/bash
set -Eeuo pipefail
APP_DIR=/var/lib/cj-app
STATE_FILE=$APP_DIR/state
USAGE_FILE=$APP_DIR/usage
LOG_FILE=$APP_DIR/install.log
CJ_HOSTNAME=<server hostname>
export CJ_APP_ID=<app id>
export CJ_APP_VERSION=<app version>
# one export for every variable declared in app.json "env"
export <ENV_NAME>=<resolved value>
...
```

The wrapper records `running`, runs the app body, and writes `done` or `failed`
to `$STATE_FILE`. Do not write `$STATE_FILE` yourself. Append output to stdout
or stderr; it is streamed to `$LOG_FILE`.

The body can use:

| Variable | Meaning |
| --- | --- |
| `CJ_HOSTNAME` | Public server hostname. |
| `CJ_APP_ID` | App id from `app.json`. |
| `CJ_APP_VERSION` | App version from `app.json`. |
| app `env` variables | Every variable declared in `env`, resolved for this deployment and exported by name (for example `CODX_JUNIOR_AI_URL`). |
| `APP_DIR` | `/var/lib/cj-app`. |
| `STATE_FILE` | `/var/lib/cj-app/state`. |
| `USAGE_FILE` | `/var/lib/cj-app/usage`. |
| `LOG_FILE` | `/var/lib/cj-app/install.log`. |

Requirements for the script:

- It runs as root on the guest's first boot. Assume a fresh Ubuntu image.
- Be non-interactive and idempotent enough for a rebuild.
- Write the human-readable connection details to `$USAGE_FILE` (usually with a
  quoted heredoc so `$CJ_HOSTNAME` is expanded at runtime).
- Exit non-zero on failure. The wrapper marks the deployment `failed` when the
  script exits non-zero.
- Disable any previous web service before claiming port 80. The wrapper disables
  the cloud landing page when `port` is `80`.
- Do not rely on secrets persisted outside the guest; generated passwords belong
  in the usage output and the app's own configuration.
- Read declared environment variables from the process environment instead of
  hard-coding credentials or endpoints. Never echo a value from `env` marked
  `secret` (or a reserved AI key) to `$USAGE_FILE` or the installer log.

Example:

```bash
apt-get update
apt-get install -y nginx
cat > /etc/nginx/sites-available/cj-example <<'NGINX'
server {
  listen 80 default_server;
  listen [::]:80 default_server;
  server_name _;
  location / { return 200 "hello\n"; }
}
NGINX
rm -f /etc/nginx/sites-enabled/default
ln -sf /etc/nginx/sites-available/cj-example /etc/nginx/sites-enabled/cj-example
nginx -t
systemctl enable --now nginx
systemctl reload nginx
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
EOF
```

## Validation

The engine validates a repository when it loads it:

- `app.json` must be valid JSON under 64 KiB.
- Required fields and ranges are checked as documented above.
- `env` declarations are checked for valid names, allowed fields, types and
  lengths, and the reserved AI variable rules documented in
  [Environment variables and AI](ENV.md).
- Referenced install and migration files must stay inside the app folder and
  be under 256 KiB.
- Install and migration files are checked with `bash -n`.
- An invalid app is reported as a sync error; valid apps in the same repository
  are still loaded.

Run `scripts/validate.sh` locally to catch the same class of mistakes before
pushing.
