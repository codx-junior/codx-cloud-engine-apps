# Playwright Desktop

A Debian 12 KDE desktop you can open in a browser, with a persistent visible browser
browser, Playwright, an OpenAI-compatible browser agent and AI-generated Playwright tests.
It is an engine app (`image: debian-12`) intended for one trusted operator or a small
team that wants a shared, always-on browser workstation.

## What it does

- **KDE Plasma desktop** on a virtual X display, served through noVNC at
  `/vnc/vnc.html?autoconnect=true&resize=scale`. The control panel can open it embedded
  in the page or in a new tab. A VNC password protects the desktop unless explicitly
  disabled.
- **Selectable persistent browser engines**: Chromium (default), Google Chrome, Microsoft
  Edge, Firefox and WebKit. Each engine keeps its own persistent profile, so logins,
  cookies, profile data and downloads survive API restarts and browser switching; open
  tabs are not guaranteed to survive a restart. One engine is active at a time, and
  switching engines restarts the browser. A human can log in or solve a CAPTCHA in the
  same browser the API and agent use.
- **Playwright command API** for deterministic navigation, clicking, typing, form
  handling, reading page text and screenshots. The browser screenshot button downloads
  a PNG.
- **Natural-language agent tasks** on the persistent browser. Chromium-family engines use
  `browser-use`; Firefox and WebKit use a browser-agnostic Playwright JSON-action agent.
  Each task can select an open tab/session; multiple tasks can be queued on the same
  tab and run in order.
- **AI-generated pytest-playwright tests**: an OpenAI-compatible model writes a test,
  the app runs it in an isolated headless browser under an unprivileged Unix user, and
  feeds failures back to the model for a bounded number of repair attempts. Failure
  screenshots, video and traces are exposed through the API. The test browser can be
  Chromium, Chrome, Edge, Firefox or WebKit.

## Screenshots

![Embedded KDE desktop in the control panel](docs/embedded-desktop.png)

![Browser engine selector](docs/browser-engine.png)

![Agent task session selector and queued tasks](docs/agent-session-queue.png)

## Deploy

The app is defined by [app.json](app.json) and a self-contained
[install.sh](install.sh). It uses the engine's `debian-12` image and defaults to 4 CPU,
8 GB RAM and 60 GB disk. Deploy it as the `playwright-desktop` app from the official
codx-cloud-engine-apps repository (or from this directory through the engine's
"Create app from git repository" action).

The app has only the standard OpenAI-compatible AI settings. Provide any model that
speaks the chat-completions API; DeepSeek is the default:

| Variable | Default | Purpose |
| --- | --- | --- |
| `AI_BASE_URL` | `https://api.deepseek.com/v1` | OpenAI-compatible chat-completions URL. |
| `AI_API_KEY` | required | OpenAI-compatible API key. |
| `AI_MODEL` | `deepseek-flash` | Chat model used by the browser agent and test generator. |
| `API_TOKEN` | generated | Bearer token for all `/v1` calls. Optional hidden secret; generated tokens are shown in the engine usage output. |
| `VNC_PASSWORD` | generated | Optional hidden VNC password. Six to eight letters or digits. Leave blank to generate a random one, or set to `disabled` to turn off VNC authentication. |

The VNC password can be changed after installation. In the app control panel open the
**Desktop access** card, or call the authenticated API:

```bash
export PW=https://your-app.example.com
export TOKEN=...

curl -sS -X PUT "$PW/v1/desktop/vnc" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"password":"NewPass8"}'

# Explicitly disable VNC authentication (not recommended).
curl -sS -X PUT "$PW/v1/desktop/vnc" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"disabled":true}'
```

Changing the VNC password disconnects current noVNC sessions. Disabling VNC
authentication makes the desktop reachable by anyone who has the URL, so use it only
behind a trusted network or edge restriction. Set a new password to re-enable it.

After installation, the engine usage output contains:

- the app URL and noVNC desktop URL;
- the initial VNC password, or that VNC authentication is disabled;
- the API token;
- the effective model and provider URL, without the key.

### First-install time

KDE pulls in hundreds of packages, and the app installs Chromium, Firefox, WebKit,
Google Chrome and Microsoft Edge. The installer uses `eatmydata`,
`dpkg --force-unsafe-io` and `uv` for the one-time package/venv/browser setup. This
is heavier than a Chromium-only install; allow up to roughly 15 minutes on a clean
CJ33 and more on a slow or contended host. The engine's default app-install monitor
is 30 minutes. The speed flags trade crash durability
during the one-time setup for speed; a host crash mid-install can leave apt/dpkg state
incomplete, so redeploy the app or rerun the installer. Runtime services write normally
afterwards.

If a very slow host does exceed the engine's monitor, wait for
`/var/lib/cj-app/state` on the guest to become `done`, then redeploy or update the app.
The second run is faster because the KDE packages are already on the disk. Operators
can also raise `CJ_APP_INSTALL_TIMEOUT_MS`.

The app declares one persistent folder, `sessions`, at
`/var/lib/cj-playwright-desktop`. Map a persistent engine volume to that folder to keep
all session state together:

| Path | Contents |
| --- | --- |
| `sessions/data/` | KDE home, profiles for every browser engine, browser downloads and screenshots, the agent/test database and agent task history/chats, and the selected browser engine. |
| `sessions/tests/` | Generated pytest files and per-attempt logs, screenshots, video and traces. |

`cj-playwright-session.service` prepares the session root on every boot: it fixes
ownership and modes for a newly mounted volume, creates the test directories, and
recreates the X authority and KDE defaults when a fresh volume replaces the old data
directory. The session root has to be writable by `cj-playwright-desktop`.

If a volume is mapped over an existing server, the files already in
`/var/lib/cj-playwright-desktop` on the root disk are hidden by the mount. Map the
volume before the first session or copy the existing `data/` and `tests/` content into
the volume first.

## First use

1. Open the app URL. It serves a small control panel with links to the KDE desktop,
   `/docs` and `/llms.txt`.
2. Paste the API token and save it in the browser. The token is only stored in that
   browser's `localStorage`.
3. In the **Persistent browser** card choose the browser engine (Chromium is the
   default), then press **Start browser**. Open the **KDE desktop** card to view it
   embedded in the page (or open it in a new tab) and enter the VNC password to log into
   whatever services you need. Use the **Desktop access** card to set a new VNC password
   or disable VNC authentication.
4. Use the control panel or API for agent tasks and Playwright tests.

Alternatively, open the noVNC link directly. The KDE session and the persistent browser
are independent of the control panel.

## API overview

All `/v1` routes other than `/v1/llm-guide` need `Authorization: Bearer <API_TOKEN>`
or `X-API-Key: <API_TOKEN>`. `GET /llms.txt` and `GET /v1/llm-guide` are public and
contain a fuller client guide; `GET /docs` is OpenAPI UI.

| Method and route | Purpose |
| --- | --- |
| `GET /v1/desktop` | Desktop URL, link information and whether VNC authentication is enabled. |
| `PUT /v1/desktop/vnc` | Set a new VNC password (`{"password":"..."}`) or disable VNC authentication (`{"disabled":true}`). |
| `GET /v1/browser` | Persistent browser status, current engine, available engines, pages and command names. |
| `PUT /v1/browser/engine` | Select and switch the persistent browser engine (`chromium`, `chrome`, `msedge`, `firefox` or `webkit`). |
| `POST /v1/browser/start` | Launch the persistent browser on the desktop. |
| `POST /v1/browser/commands` | Run a Playwright command (`goto`, `click`, `fill`, `read_page`, `screenshot`, ...). |
| `GET /v1/browser/pages` | List tabs. |
| `GET /v1/browser/pages/{page_id}` | Read page text and links. |
| `GET /v1/browser/screenshot` | PNG screenshot bytes. |
| `POST /v1/agent/tasks` | Submit a natural-language browser task; optional `page_id` selects an open tab/session. |
| `GET /v1/agent/tasks/{id}` | Poll task status and final response. |
| `POST /v1/agent/tasks/{id}/cancel` | Cancel a queued/running task. |
| `POST /v1/tests` | Generate and run a pytest-playwright test from a URL and goal; optional `browser` selects the test browser (default `chromium`). |
| `GET /v1/tests/{id}` | Poll test, code, attempts and artifacts. |
| `GET /v1/tests/{id}/artifacts/{path}` | Download a screenshot, video, trace or log. |

Example:

```bash
export PW=https://your-app.example.com
export TOKEN=...

curl -sS -X POST "$PW/v1/browser/commands" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"command":"goto","url":"https://example.com/","wait_until":"load"}'

# Optional page_id selects an open tab from GET /v1/browser; omit it to use the
# active tab. Multiple tasks can target the same page_id and are queued.
curl -sS -X POST "$PW/v1/agent/tasks" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"input":"Return the page title.","page_id":2}'

curl -sS -X POST "$PW/v1/tests" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/","goal":"Verify the page title is Example Domain."}'
```

The browser is shared. An agent task waits for a running command, but a command returns
HTTP 409 `task_busy` while an agent task is running. Multiple agent tasks can be queued;
they are serialized through the same persistent browser, and each can target the same
open tab with `page_id`. Tests run separately in isolated headless browsers and do not
contend for the desktop browser.

## Architecture

Services installed on the guest:

| Unit | Role |
| --- | --- |
| `cj-playwright-session.service` | Boot-time root helper that prepares ownership and defaults for the session root or a newly mounted session volume. |
| `cj-playwright-xvfb.service` | Xvfb virtual display on `:1`, protected with an X authority cookie. |
| `cj-playwright-kde.service` | `startplasma-x11` inside a private D-Bus session. |
| `cj-playwright-x11vnc.service` | x11vnc on `127.0.0.1:5901`. VNC password authentication is enabled unless the operator explicitly disables it. |
| `cj-playwright-novnc.service` | websockify serving the noVNC web client on `127.0.0.1:6080`. |
| `cj-playwright-desktop.service` | FastAPI/Uvicorn API on `127.0.0.1:8000`. |
| `nginx` | Public port 80: API at `/`, noVNC under `/vnc/`. |

The API user is `cj-playwright-desktop`; KDE, Xvfb, Chrome, the API and the agent run
as that user. The generated-test runner is a separate system user,
`cj-playwright-runner`, in group `cj-playwright-runs`. The API invokes a fixed
`/opt/cj-playwright-desktop/bin/run-test` helper for that user through a narrow
`/etc/sudoers.d/cj-playwright-desktop` rule. The helper does not receive the API
process environment, and the runner user cannot read the app's root-only
`/etc/cj-playwright-desktop/app.env`.

The single session root is shared only as far as the layout requires:
`sessions/data` is owned by the app user with mode `0700`, while `sessions/tests` is
mode `2770` for the runner group. The runner can traverse the session root to reach
test files but cannot read browser profiles, the database or agent chats.

The API can replace the VNC password or toggle VNC authentication through a separate
root-owned `set-vnc-auth` helper, reached by a narrow sudo rule. The new password is
passed over the helper's stdin, never on the sudo command line. Changes restart x11vnc
so current noVNC sessions must reconnect.

The generated test is a pytest-playwright file. It runs headless with
`--tracing=retain-on-failure`, `--video=retain-on-failure` and
`--screenshot=only-on-failure`. Artifacts live under the test job's attempt folder.

Chromium, Chrome and Edge are launched through browser-use's `BrowserSession` with
headless mode off, then Playwright connects over CDP. Firefox and WebKit are launched as
Playwright persistent contexts and are driven by the app's browser-agnostic JSON-action
agent. The Chromium-family agent uses `browser-use==0.13.14` intentionally: it is
action-based rather than executing model-written Python in the API process. Tests
generated by the model are isolated in the separate runner account and can run against
Chromium, Chrome, Edge, Firefox or WebKit.

## Security and operating notes

- This is a single-tenant workstation. The desktop, browser profiles and persistent
  logins are shared by everyone who has the VNC password or the API token. Use one
  deployment per person or team.
- The VNC protocol password is limited to 8 characters. Keep the app behind the engine
  edge, use a strong API token, and restrict access at the network or edge layer when
  possible. The API token does not protect `/vnc/`; the VNC password does, unless VNC
  authentication was explicitly disabled. Disabling it makes the desktop visible to
  anyone with the URL.
- The persistent browser and agent run with access to the active browser profile and
  logged-in accounts. The agent receives web content that may contain prompt
  injection. Only let clients you trust submit agent tasks, and require the agent to
  act only on explicit instructions.
- Agent actions are not approval-gated. A task can navigate, click and type as
  soon as it runs. If you are automating a logged-in account, watch it through noVNC
  or use a restricted account; use the browser command API when you need a deterministic,
  step-by-step workflow.
- Generated tests are untrusted model output run under the separate `cj-playwright-runner`
  account. They can use the network, but they cannot read the app env file, the browser
  profile or the API token. They have no X display access.
- Browser navigation is restricted to http(s). The agent is also guarded against
  `file:`, `chrome:` and similar privileged schemes. Private/network URLs are allowed
  because testing internal applications is a primary use case.
- The VNC password can be changed at runtime through the control panel or
  `PUT /v1/desktop/vnc`; VNC authentication can also be explicitly disabled there.
  There is still no API to reset browser profiles, delete tasks or rotate
  `API_TOKEN`. Rotate the API token by updating the deployment environment and
  reinstalling/redeploying; changing it requires a service restart and invalidates the
  old token.
- `API_TOKEN` and `VNC_PASSWORD` are generated at install time when left blank. Set them
  explicitly in the deployment environment if clients and desktop users must keep the
  same credentials across a reinstall or a rebuild of the root disk. The initial VNC
  password is printed in the usage output; later changes are made at runtime.
- The Chromium-family agent uses browser-use 0.13's action set; the Firefox/WebKit
  agent uses a constrained JSON action schema. Neither executes generated Python. The
  generated tests run as isolated code; that is a different trust boundary.

## Development

The install script is generated from the source tree:

```bash
python3 build_install.py
bash -n install.sh
```

`install.sh` embeds `src/` as a deterministic base64 tar.gz. The engine only ships the
install script to the guest, so sibling files are not needed during installation.

Backend tests use Playwright Chromium locally and do not need KDE, a model, or the
production test-runner user:

```bash
python3 -m venv /tmp/pwdesk-test-venv
/tmp/pwdesk-test-venv/bin/pip install -r src/requirements.txt pytest httpx
/tmp/pwdesk-test-venv/bin/python -m playwright install chromium
/tmp/pwdesk-test-venv/bin/python -m pytest -q tests
```

The tests cover authentication, request validation, the browser command API against a
local page with real headless Chromium, screenshots, test-job generation/artifact flow,
repair retries and the agent queue with mocked execution. The engine deployment also
exercises the real DeepSeek-compatible agent and test-runner user on KDE.

## Limitations

- No multi-user VM isolation, RDP server or desktop audio.
- One active persistent browser at a time. Each engine keeps a separate profile and
  switching engines restarts the browser, so open tabs are lost while logins persist.
  Agent tasks can select an open tab/session and are serialized; two agents do not run
  simultaneously on the same browser. Tab-level locking is not implemented, so a human
  using the desktop can still race an API call.
- AI test generation currently targets public flows. It does not hand the persistent
  browser's cookies or logins to generated tests. Use an agent task for authenticated
  flows or a dedicated test account.
- Test generation does not crawl the page before asking the model; supply known
  selectors/constraints in `context` when needed. Failure repair is bounded by
  `max_attempts`.
- Firefox and WebKit agent tasks use the text-only JSON-action agent rather than
  browser-use. They operate on the current tab and are intentionally more conservative
  than the Chromium-family agent; complex multi-tab flows may work better in Chromium,
  Chrome or Edge.
- There is no server-side cleanup of old screenshots, videos, traces or generated code.
  The persistent `sessions/tests` area grows with use.
