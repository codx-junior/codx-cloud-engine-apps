# Environment variables and AI configuration

An app can declare the environment variables its installer expects. The engine
renders those declarations as a form when a deployment is created, resolves a
value for each variable, exports the values to the install (and migration)
scripts, and keeps the per-deployment values so the user can change them later.

## Declaring variables

Add an `env` object to `app.json`:

```json
{
  "env": {
    "CODX_JUNIOR_AI_URL": {
      "description": "OpenAI-compatible AI endpoint."
    },
    "CODX_JUNIOR_AI_KEY": {
      "description": "API key used to call the endpoint.",
      "secret": true
    },
    "CODX_JUNIOR_AI_MODEL": {
      "description": "Chat model id."
    },
    "APP_LOCALE": {
      "description": "Default interface language.",
      "default": "en"
    }
  }
}
```

The object key is the environment variable name. The value is a definition with
only these fields:

| Field | Type | Default | Meaning |
| --- | --- | --- | --- |
| `description` | string | empty | Help text shown in the deployment form. Up to 500 characters. |
| `default` | string | empty | Literal value used for a new deployment until the user sets another one. Up to 4096 characters. |
| `required` | boolean | `false` | When `true`, the deployment cannot be created or saved while the resolved value is empty. |
| `secret` | boolean | `false` | When `true`, the value is masked in the UI and never returned in deployment responses. |

Variable names match `[A-Za-z_][A-Za-z0-9_]{0,127}`; uppercase `SNAKE_CASE` is
the convention. An app can declare at most 64 variables. Unknown fields inside
a declaration are rejected so a typo fails validation instead of being ignored.

A `default` is a literal string. It is not expanded as shell, and numbers and
booleans are not accepted for it; quote them as strings if the app expects
them.

## Reserved AI variables

Three names are reserved for apps that use AI:

| Name | Platform-provided initial value |
| --- | --- |
| `CODX_JUNIOR_AI_URL` | The codx-junior AI API base URL (the platform gateway, for example `https://<platform-host>/api/v1`). |
| `CODX_JUNIOR_AI_KEY` | The deploying user's wallet id (`wal_…`). Gateway calls with this key are charged to that wallet. |
| `CODX_JUNIOR_AI_MODEL` | The codx-junior chat model (`codx-junior-chat`). |

An app that needs AI must declare all three names in `env`; declaring one, two
or a different name does not configure AI. They are reserved: do not set
`default` on them, because the platform owns their initial values. The engine
pre-fills them when the deployment is created and treats them as required and,
for `CODX_JUNIOR_AI_KEY`, as secret.

The values are per deployment. The app must read them from its environment
instead of hard-coding a URL, key or model. A user can replace any of them with
another endpoint, key or model when creating the deployment and later.

## Value resolution

For each variable declared in `env`, the engine resolves the first non-empty
value in this order:

1. The value the user entered or saved for this deployment.
2. For the reserved AI variables, the platform-provided initial value.
3. The manifest `default`.
4. An empty string.

The platform-provided values are initial values only: once the deployment has a
stored value, the engine does not replace it from the platform or the manifest.
Every declared variable is exported to the installer, including an empty one.

## Deployment form and editing

- The app catalog exposes the `env` declarations (names and metadata), never
  deployment values, so the console and portal can render one field per
  variable.
- When creating a deployment, the form starts with each manifest `default` and
  the platform values for the three AI variables. The user may change any field
  before creating.
- A required variable with an empty resolved value blocks creation and later
  saves with a validation message.
- The values belong to the deployment, not to the catalog: changing them changes
  that deployment only and never edits the app definition or another
  deployment.
- The user can change any value at any time after creation from the deployment's
  settings. New values replace the stored ones; the engine uses the latest
  values the next time it renders or re-applies that deployment's environment
  (install, rebuild or migration).
- Secret values are masked in the UI and never returned by deployment views.
  Leaving a secret field blank while editing keeps the stored value; sending a
  new value replaces it.
- When a repository changes an app's `env` declarations, the catalog row
  follows the repository like the other manifest fields. Existing deployments
  keep their stored values; a variable added to the manifest later has no
  stored value yet and resolves through the rules above.

## Installer contract

Before the install script body runs, the engine exports every resolved variable
by its declared name. Migration scripts receive the same environment. A script
reads `$CODX_JUNIOR_AI_URL`, `$CODX_JUNIOR_AI_KEY`, `$CODX_JUNIOR_AI_MODEL` or
any other declared variable like any other shell variable; it must not
hard-code those values.

Values are exported with shell quoting, so they may contain spaces or other
characters. Do not print secret values to stdout/stderr: installer output is
streamed to the log and shown in the deployment view. Write configuration that
contains secrets to a file with restricted permissions instead.

Example:

```bash
install -d -m 700 /etc/my-app
cat > /etc/my-app/ai.env <<EOF
CODX_JUNIOR_AI_URL=$CODX_JUNIOR_AI_URL
CODX_JUNIOR_AI_KEY=$CODX_JUNIOR_AI_KEY
CODX_JUNIOR_AI_MODEL=$CODX_JUNIOR_AI_MODEL
EOF
chmod 600 /etc/my-app/ai.env
```

## Validation

The engine rejects an app whose `env` section:

- is not an object, declares more than 64 variables, or uses an invalid variable
  name;
- has a definition that is not an object, contains an unknown field, or gives a
  field the wrong type or length;
- sets `default` on one of the three reserved AI variables;
- declares some but not all of the three reserved AI variables.

`scripts/validate.sh` checks the same rules locally.
