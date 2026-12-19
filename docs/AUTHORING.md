# Authoring apps

## Create an app

From the root of this repository:

```bash
scripts/new-app.sh \
  --id my-app \
  --name "My App" \
  --category Custom \
  --description "My service on port 80" \
  --tags custom,example
```

The script creates `apps/my-app/app.json` and a starting `install.sh`, then
prints the paths. It refuses to overwrite an existing app unless `--force` is
passed.

Useful options:

```text
--id ID             required, lowercase letters/numbers/dashes
--name NAME         required, display name (1-80 characters)
--category TEXT     default Custom
--description TEXT
--image IMAGE       default ubuntu-24.04
--port PORT|none    default 80
--cpus N            default 2
--memory GB         default 4
--disk GB           default 40
--website URL
--docs URL
--tags a,b,c
--logo-url URL
--repo DIR          default repository containing this script
```

## Edit the install script

The generated script is a valid placeholder. Replace it with the real
installation. Remember:

- It is a shell **body**, not a complete file needed at runtime; the engine
  supplies the shebang, `set -Eeuo pipefail`, logging and state handling.
- It must be self-contained. Sibling files are not copied to the guest.
- Write connection details to `$USAGE_FILE`.
- Use `$CJ_HOSTNAME`, `$CJ_APP_ID` and `$CJ_APP_VERSION` rather than hard-coding
  the server name or app identity.
- Read declared environment variables instead of hard-coding endpoints,
  credentials or defaults.
- Keep it non-interactive and safe to run on a fresh Ubuntu image.

Test the script syntax:

```bash
bash -n apps/my-app/install.sh
scripts/validate.sh
```

## Declare environment variables

Declare the configuration the installer expects in `app.json` `env` so the
engine can render the deployment form and export the values to the script:

```json
"env": {
  "CODX_JUNIOR_AI_URL": { "description": "OpenAI-compatible AI endpoint." },
  "CODX_JUNIOR_AI_KEY": { "description": "API key.", "secret": true },
  "CODX_JUNIOR_AI_MODEL": { "description": "Chat model id." },
  "APP_LOCALE": { "description": "Default interface language.", "default": "en" }
}
```

An app that needs AI must declare all three reserved `CODX_JUNIOR_AI_*`
variables. The platform pre-fills them with the deploying user's wallet id and
the codx-junior AI API URL and chat model; the user can change them at creation
and later. Other variables use their `default` until the user changes them. The
install script receives every declared variable in its environment, for example
`$CODX_JUNIOR_AI_URL`. Add the `env` object yourself; `scripts/new-app.sh` does
not scaffold it yet. See [Environment variables and AI](ENV.md).

## Declare persistent folders

List the guest folders that hold important data in `app.json` `folders` so an
operator or portal can map a server volume or host share onto them:

```json
"folders": [
  { "id": "site", "path": "/opt/cj-my-site", "description": "Website source and uploaded content." },
  { "id": "data", "path": "/opt/cj-my-app/data", "description": "Application data." }
]
```

Use absolute paths, stable lowercase `id`s, and make the install script write
the important data to exactly these paths (not only to Docker named volumes).
The engine mounts a mapping before the installer runs and before the app
starts on every boot. See [Persistent folders](FORMAT.md#persistent-folders).

## Create a migration

```bash
scripts/new-migration.sh --app my-app --from 1.0.0 --to 1.1.0 \
  --description "Move the service to the new data layout"
```

This creates `apps/my-app/migrations/1.0.0-to-1.1.0.sh`, adds the migration to
`app.json` and sets the app's `version` to `1.1.0`. See
[Versions and migrations](MIGRATIONS.md).

## Publish your own repository

Any git repository works as long as it follows the layout in
[FORMAT.md](FORMAT.md). A standalone repository can be:

```text
my-app-repo/
  app.json
  install.sh
  migrations/
```

Point an engine at it:

```bash
CJ_APP_REPOS=https://github.com/me/my-app-repo.git
```

or add it from the console's Apps page / `POST /admin/app-repos`.

For a multi-app repository, use `apps/<id>/app.json`; the engine also accepts
an `apps/` directory with immediate app folders.

## Review checklist

- The manifest validates and has a semantic version.
- The install script passes `bash -n` and works from a fresh image.
- The app's usage output is written to `$USAGE_FILE`.
- Every configurable value is declared in `env` (with a `default` where useful)
  and read from the environment; secrets are marked `secret` and never printed.
- An AI app declares all three reserved `CODX_JUNIOR_AI_*` variables and never
  hard-codes an AI URL, key or model.
- Port 80 is only claimed by one service, and the previous default site is
  removed.
- Secrets are generated at install time and written to the usage output or the
  app's own configuration.
- Any upgrade from a previous version has a migration script and a fallback
  plan.
