# Playwright Desktop

A Debian 12 KDE desktop you can open in a browser, with a persistent visible browser,
Playwright, an OpenAI-compatible browser agent, page watchers and AI-generated
Playwright tests.
It is an engine app (`image: debian-12`) intended for one trusted operator or a small
team that wants a shared, always-on browser workstation.

## What it does

- **KDE Plasma desktop** on a virtual X display, served through noVNC at
  `/vnc/vnc.html?autoconnect=true&resize=scale`. The control panel opens with a token
  login dialog and then shows the live desktop on the left and browser chat on the
  right in a resizable split (initially 3:1). Settings open in a modal; a VNC password
  protects the desktop unless explicitly disabled.
- **Selectable persistent browser engines**: Google Chrome (default), Chromium,
  Microsoft Edge, Firefox and WebKit. Each engine keeps its own persistent profile.
  Logins, cookies, profile data and downloads survive API restarts; switching engines
  switches to that engine's saved profile. New installs use Chrome, while an existing
  install that already has a Chromium profile and no saved engine choice keeps using
  Chromium to preserve its logins. One engine is active at a time, and switching
  engines restarts the browser. A human can log in or solve a CAPTCHA in the same
  browser the API and agent use.
- **Normal-browser launch for Chrome-family engines**: Chrome, Chromium and Edge are
  started as ordinary browser processes with a persistent profile and a fixed loopback
  remote-debugging port; browser-use and Playwright attach over CDP afterwards. Unlike
  Playwright's own launcher, the process is not started with automation switches, so
  the visible desktop browser looks and behaves like one started by hand. This is the
  same launch pattern the reverse connector uses on the user's computer.
- **Attach your own browser**: instead of using the cloud browser, attach over Chrome
  DevTools Protocol (CDP) to a browser already running on the user's computer. Reach it
  through a VPN route, an existing tunnel, or an SSH local port-forward that the app
  opens to the user's computer with a write-only private key. Commands, screenshots,
  watchers and agent tasks then use the user's real tabs, cookies and profile, and
  disconnecting never shuts that browser down.
- **Reverse connector for NAT and firewalls**: a password-protected `/connect` guide
  shows the deployment tokens and one-line commands. The client script opens
  **outbound** authenticated WebSockets to the app, so the user's computer needs no
  public IP or inbound port. Browser mode starts or reuses a local Chrome/Chromium and
  the app exposes it on a loopback CDP bridge. Proxy mode needs no Chrome and exposes
  the computer's network as a loopback SOCKS5 egress for the app's managed cloud
  browser.
- **Playwright command API** for deterministic navigation, clicking, typing, form
  handling, reading page text and screenshots. The browser tab bar in the chat panel
  shows every open tab; each tab has a screenshot icon after its name, and the captured
  PNG has a download icon.
- **Browser chat** in the control panel: keep a conversation, start a **New chat**
  with clean context, attach files/images, switch browser tabs, and capture
  screenshots. Images are resized server-side to at most 500 KB; text attachments are
  included in the agent prompt and all attachments are supplied to the agent as
  available files.
- **Page watchers** for always-on page monitoring. Store a CSS or JavaScript extractor
  and a comparison rule; the app evaluates it in a managed tab in the persistent
  browser profile and records an event when the value changes, increases, decreases or
  crosses a true/false condition. Events are available through a cursor-based API for
  another codx service to turn into notifications or browser tasks.
- **Natural-language agent tasks** on the persistent browser. Chromium-family engines use
  `browser-use`; Firefox and WebKit use a browser-agnostic Playwright JSON-action agent.
  Each task can select an open tab/session. Tasks in different tabs run concurrently
  in the same persistent browser (each with its own agent controller); tasks on the
  same tab are queued and run in order.
- Unbound agent tasks start in the tab the browser reports as visible/focused. The
  agent is instructed to act only in the active browser (the Connected browser when
  attached), not to fetch pages outside it, and not to auto-navigate to URLs that only
  appear in earlier context. Each unbound task uses a fresh browser-use controller so
  it sees tabs opened by the user after the initial connection. New-tab requests are
  created in that same browser.
- `browser-use` runs in flash mode by default, which removes optional reasoning fields
  from the action JSON for smaller OpenAI-compatible models. Set `AGENT_FLASH_MODE=false`
  to use the full reasoning prompt.
- DeepSeek browser tasks use an adapter that repairs its occasional flattened action
  JSON (`{"tab_id": "..."}` instead of `{"action": [{"switch": {"tab_id": "..."}}]}`),
  retries malformed tool calls with a targeted correction, and records model usage.
  This prevents the task from exhausting browser-use's response-format retries before
  it can switch tabs or open the requested pages.
- **Runtime AI settings**: the control panel can change the OpenAI-compatible base URL,
  model id and API key without redeploying. The key is write-only and stored mode `0600`
  on the session data volume; saved values override the deployment environment on
  restart.
- **AI-generated pytest-playwright tests**: an OpenAI-compatible model writes a test,
  the app runs it in an isolated headless browser under an unprivileged Unix user, and
  feeds failures back to the model for a bounded number of repair attempts. Failure
  screenshots, video and traces are exposed through the API. The test browser can be
  Chromium, Chrome, Edge, Firefox or WebKit.

## Screenshots

![Embedded KDE desktop in the control panel](docs/embedded-desktop.png)

![Browser engine selector](docs/browser-engine.png)

![Browser chat with open-tab bar and attachments](docs/browser-chat.png)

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
| `AGENT_FLASH_MODE` | `true` | Use browser-use flash mode for simpler action JSON with smaller models. Set to `false` for full reasoning fields. |
| `ATTACHMENT_MAX_BYTES` | `20971520` | Maximum size of one uploaded attachment in bytes. |
| `ATTACHMENT_MAX_TOTAL_BYTES` | `52428800` | Maximum total upload size in one request in bytes. |
| `ATTACHMENT_MAX_COUNT` | `10` | Maximum files uploaded in one request. |
| `ATTACHMENT_IMAGE_MAX_BYTES` | `512000` | Maximum size of a resized image attachment in bytes. |
| `API_TOKEN` | generated | Bearer token for all `/v1` calls. Optional hidden secret; generated tokens are shown in the engine usage output. |
| `PUBLIC_URL` | `https://<CJ_HOSTNAME>` | Public base URL used in `/connect` commands and scripts. Set it when the app is served through a custom domain/path. |
| `VNC_PASSWORD` | generated | Optional hidden VNC password. Six to eight letters or digits. Leave blank to generate a random one, or set to `disabled` to turn off VNC authentication. |
| `BROWSER_CDP_URL` | — | Optional CDP endpoint of an existing browser to attach to instead of launching one. Can also be configured at runtime with `PUT /v1/browser/connection`. |
| `CONNECT_TOKEN` | generated | Token used by the outbound `/scripts/connect.*` client and `/v1/connect/*` WebSocket endpoints. It can open the browser or proxy bridge but is not a general API token. |
| `CONNECT_PASSWORD` | generated | HTTP Basic password for the `/connect` guide. The guide can show the API token, connector token and current VNC password. |
| `CONNECT_PORT` | `9333` | Loopback port on the app server used by the reverse browser (CDP) bridge. |
| `CONNECT_PROXY_PORT` | `9334` | Loopback port on the app server used by the reverse SOCKS5 proxy bridge. |
| `CONNECT_ENABLED` | `true` | Set to `false` to disable the outbound connector, its proxy mode and `/scripts/connect.*` endpoints. |

`AI_BASE_URL`, `AI_API_KEY` and `AI_MODEL` are the deployment defaults. They can be
changed at runtime from the control panel or `PUT /v1/ai`; the saved override lives in
`ai-settings.json` on the session data directory (mode `0600`, including the API key)
and takes precedence over the environment after a restart. The API never returns the
key, only whether one is configured. Provider-specific API keys remain the owner's
responsibility; the app does not test or bill them.

`BROWSER_CDP_URL` is the initial default when no saved browser connection exists. A
connection saved at runtime through the control panel or API takes precedence after a
restart.

The VNC password can be changed after installation. In the app control panel open
**Settings** and the **Desktop access** section, or call the authenticated API:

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

The app declares two persistent folders. `sessions` at
`/var/lib/cj-playwright-desktop` keeps all browser/app session state together; mapping
a persistent engine volume there preserves profiles, downloads and the task database:

| Path | Contents |
| --- | --- |
| `sessions/data/` | KDE home, profiles for every browser engine, browser downloads and screenshots, the agent/test database and agent task history/chats, and the selected browser engine. |
| `sessions/tests/` | Generated pytest files and per-attempt logs, screenshots, video and traces. |

`user-volume` at `/mnt/user-volume` is the account's own volume. Map the volume (or a
folder of it) there so the browser agent can read the user's files and upload them
through page file inputs; for example `Chat/photo.png` in the volume is
`/mnt/user-volume/Chat/photo.png` on the desktop. The portal's automatic app-folder
mapping treats the `user-volume` folder as the whole projects volume; other app
folders each keep their own subfolder.

`cj-playwright-session.service` prepares the session root on every boot: it fixes
ownership and modes for a newly mounted volume, creates the test directories, and
recreates the X authority and KDE defaults when a fresh volume replaces the old data
directory. The session root has to be writable by `cj-playwright-desktop`.

The session volume is mounted as virtio-9p. SQLite therefore uses its rollback journal
instead of WAL, whose shared-memory mapping is not supported on 9p, and the API service
sets `GSETTINGS_BACKEND=memory` so Chromium's dconf shared-memory backend does not abort
on the same filesystem. A database left in WAL mode by an older release is moved aside
at startup (as `app.sqlite3.broken-*`) and recreated automatically.

If a volume is mapped over an existing server, the files already in
`/var/lib/cj-playwright-desktop` on the root disk are hidden by the mount. Map the
volume before the first session or copy the existing `data/` and `tests/` content into
the volume first.

## First use

1. Open the app URL. It shows a token login dialog; enter the deployment API token.
   The token is stored only in that browser's `localStorage`.
2. The main workspace opens with the live **Desktop** (noVNC) on the left and
   **Browser chat** on the right. The noVNC iframe URL includes the current VNC password
   so the desktop connects automatically. Drag the divider to resize the chat panel; the
   initial split is 3:1.
3. Open **Settings** in the top bar. In the **Persistent browser** section choose the
   browser engine (Google Chrome is the default; Chromium is the fallback when Chrome is
   not installed), then press **Start browser**. Use the **Desktop access** section to
   set a new VNC password or disable VNC authentication.
4. To drive a browser already running on your own computer, use **Settings › Browser
   connection**: choose **My own browser**, start Chrome with `--remote-debugging-port`,
   and give the app a VPN/CDP URL or an SSH tunnel.
5. For a computer behind NAT or a provider firewall, open **Connection guide**
   (`/connect`) and run the one-line connector from that computer. The guide is
   protected with `CONNECT_PASSWORD` and shows the connector token and commands.
6. Use **Browser chat** for agent tasks. The generated Playwright test section is not
   shown in the control panel; the test APIs remain available under `/v1/tests`.

Alternatively, open the noVNC link directly. The KDE session and the persistent browser
are independent of the control panel.

## API overview

All `/v1` routes other than `/v1/llm-guide` need `Authorization: Bearer <API_TOKEN>`
or `X-API-Key: <API_TOKEN>`. `GET /llms.txt` and `GET /v1/llm-guide` are public and
contain a fuller client guide; `GET /docs` is OpenAPI UI.

| Method and route | Purpose |
| --- | --- |
| `GET /v1/desktop` | Desktop URL, whether VNC authentication is enabled, and the current VNC password for the authenticated control panel. |
| `PUT /v1/desktop/vnc` | Set a new VNC password (`{"password":"..."}`) or disable VNC authentication (`{"disabled":true}`). |
| `GET /v1/browser` | Persistent browser status, current engine, available engines, pages and command names. |
| `GET /v1/browser/connection` | Managed/external mode, effective CDP URL, redacted SSH-tunnel status and reverse-connector status (browser CDP or proxy mode). |
| `PUT /v1/browser/connection` | Save the managed browser choice, a direct CDP endpoint, or an SSH tunnel to the user's computer. |
| `GET /v1/ai` | Current AI base URL, model, whether an API key is configured, and whether the values come from saved settings or the environment. |
| `PUT /v1/ai` | Change the AI base URL/model and optionally replace the write-only API key. |
| `GET /connect` | Password-protected (HTTP Basic) connection guide with tokens and one-line client commands. |
| `GET /scripts/connect.sh` | POSIX client installer/launcher for Linux, macOS, ChromeOS Linux and Termux. Add `?mode=proxy` for the reverse SOCKS5 proxy. |
| `GET /scripts/connect.ps1` | Windows PowerShell client launcher. Add `?mode=proxy` for the reverse SOCKS5 proxy. |
| `GET /scripts/connect.py` | The Python connector client (standard library only). |
| `PUT /v1/browser/engine` | Select and switch the persistent browser engine (`chromium`, `chrome`, `msedge`, `firefox` or `webkit`). |
| `POST /v1/browser/start` | Launch the persistent browser on the desktop. |
| `POST /v1/browser/commands` | Run a Playwright command (`goto`, `click`, `fill`, `read_page`, `screenshot`, ...). |
| `GET /v1/browser/pages` | List tabs. |
| `GET /v1/browser/pages/{page_id}` | Read page text and links. |
| `GET /v1/browser/screenshot` | PNG screenshot bytes. |
| `POST /v1/watchers` | Register a page watcher (URL, extractor, rule, interval). |
| `GET /v1/watchers` | List all page watchers and their health. |
| `GET /v1/watchers/{id}` | Read one watcher, including its last value and baseline state. |
| `PATCH /v1/watchers/{id}` | Edit, pause or resume a watcher. |
| `DELETE /v1/watchers/{id}` | Remove a watcher and its stored events. |
| `POST /v1/watchers/preview` | Run an extractor against a URL without creating a watcher. |
| `POST /v1/watchers/{id}/test` | Run the stored watcher extractor without changing its baseline. |
| `GET /v1/watch-events` | Read watcher events after a cursor. |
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
# active tab. Tasks on different tabs run concurrently; tasks on the same page_id
# are queued and run in order.
curl -sS -X POST "$PW/v1/agent/tasks" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"input":"Return the page title.","page_id":2}'

curl -sS -X POST "$PW/v1/tests" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/","goal":"Verify the page title is Example Domain."}'
```

The browser is shared. Commands can run while agent tasks are active (for example to
open a tab for another chat); use `page_id` to address the tab you mean. Agent tasks on
different tabs run concurrently, each with its own browser-use controller focused on
that tab, while tasks on the same tab wait for each other. All controllers share the
same persistent profile and cookies. Switching the browser engine still waits for the
active tasks because it restarts the browser. Tests run separately in isolated headless
browsers and do not contend for the desktop browser.

## Attach the user's own browser

The cloud browser is still the default. For duties that already live in the user's
browser session, the app can instead drive a Chrome-family browser running on the user's
computer over CDP. Start a separate Chrome profile with remote debugging on that
computer and keep it open:

```bash
google-chrome --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-automation"
```

The app needs a network path to that debug port. The first three routes below use the
`PUT /v1/browser/connection` API; the reverse connector is provided for computers
behind NAT and provider firewalls:

1. **VPN** — both sides can reach each other over the VPN; set `cdp_url` to the
   computer's VPN address, for example `http://10.8.0.5:9222`.
2. **Existing tunnel** — the user runs their own SSH or VPN tunnel and enters the
   resulting CDP URL.
3. **App-managed SSH tunnel** — the app runs
   `ssh -N -L 127.0.0.1:<local_port>:<remote_host>:<remote_port> user@host` to the
   user's computer with a write-only private key, then connects to its own localhost.
4. **Reverse connector** — the one-line client on the user's computer opens outbound
   authenticated WebSockets to the app. The app creates a loopback CDP bridge and
   switches its browser connection to it automatically. No inbound port, public IP,
   SSH server, or VPN route on the user's computer is needed.

Direct VPN or existing-tunnel configuration:

```bash
curl -sS -X PUT "$PW/v1/browser/connection" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"mode":"external","cdp_url":"http://10.8.0.5:9222"}'
```

App-managed SSH tunnel configuration:

```bash
curl -sS -X PUT "$PW/v1/browser/connection" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
    "mode":"external",
    "ssh_tunnel":{
      "host":"my-laptop.example.com",
      "port":22,
      "username":"me",
      "private_key":"-----BEGIN OPENSSH PRIVATE KEY-----\n...",
      "local_port":9222,
      "remote_host":"127.0.0.1",
      "remote_port":9222
    }
  }'
```

The app ignores `cdp_url` while an SSH tunnel is configured and connects to
`http://127.0.0.1:<local_port>`. `private_key` is required on the first save and can be
omitted on later edits to keep the saved key. It is stored mode `0600` under the
session data directory and is never returned by the API. Password authentication is not
supported; use a dedicated unencrypted key. `known_hosts` is optional. Without it, SSH
uses `StrictHostKeyChecking=accept-new`, records the host key on first connection and
then treats it as pinned; supply a known_hosts block to pin an expected key up front.
Send `"known_hosts": ""` when changing to a different SSH host to clear the old pinned
block and accept the new host on first use.

`GET /v1/browser/connection` reports the mode, effective CDP URL and redacted tunnel
state. `GET /v1/browser` also includes it, and its `engine` is `external` while the
attachment is active. `POST /v1/browser/start` opens the tunnel if needed and attaches.
`external` is a status/engine-list entry, not a target for `PUT /v1/browser/engine`;
calling that endpoint with `external` is rejected with a readable 409. Choose a managed
engine (or save a managed connection) to switch back.
Repointing, switching back to a managed browser or selecting a normal engine through
`PUT /v1/browser/engine` stops the tunnel, disconnects from the user's browser and
removes the saved SSH key.

### Reverse connector behind NAT

For a computer that cannot accept inbound connections, use the outbound connector
instead. Open the password-protected **Connection guide**:

```text
https://<your-app-host>/connect
```

The guide uses HTTP Basic with `CONNECT_PASSWORD` (new deployments) or the API token as
a fallback for older deployments. It shows the API token, connector token, current
known VNC password, and copy-ready commands. The client script starts or reuses a local
Chrome/Chromium with remote debugging and its own persistent profile, then opens an
outbound WebSocket to the app. The app runs a loopback CDP bridge on
`CONNECT_PORT` (default `9333`), switches the browser connection to that bridge, and
treats the attached browser exactly like a direct external CDP endpoint.

Linux, macOS, ChromeOS Linux container, and Termux:

```bash
curl -fsSL https://<your-app-host>/scripts/connect.sh | sh -
```

Windows PowerShell:

```powershell
irm https://<your-app-host>/scripts/connect.ps1 | iex
```

#### Proxy mode: use the user's computer as the cloud browser's network

The same connector can run without Chrome and turn the user's computer into the outbound
network path for the app's managed cloud browser:

```bash
curl -fsSL "https://<your-app-host>/scripts/connect.sh?mode=proxy" | sh -
```

```powershell
irm "https://<your-app-host>/scripts/connect.ps1?mode=proxy" | iex
```

Proxy mode still opens only outbound authenticated WebSockets. The app runs a loopback
SOCKS5 bridge on `CONNECT_PROXY_PORT` (default `9334`), switches its browser connection
to the managed cloud browser, and starts or restarts that browser with
`--proxy-server=socks5://127.0.0.1:<port>`, `--proxy-bypass-list=<-loopback>` and
`--disable-quic`. The user's computer needs Python 3 but not Chrome or a browser
profile. It does not close the user's local browser. Proxy mode uses the managed cloud
browser's persistent profile, not the local browser's profile; sign in again in the cloud
browser if that profile lacks the session.

The connected command must stay running. If the computer already has a browser-mode
connector, starting proxy mode replaces that control session and the app stops driving
the local browser. Traffic from the cloud browser leaves through the user's internet
connection; sites see the user's IP, and the app and its agents can reach TCP hosts
reachable from that computer. Use this only on a computer and network the deployment is
allowed to use, and stop the connector to revoke it. When the proxy disconnects, the app
drops the proxy setting; if the managed browser was idle it closes, otherwise it closes
before its next use. Later browser launches do not use the proxy. If an agent task is
active when proxy mode connects, the app reports that the browser is busy; finish the
task and rerun the connector.

On first use the command prompts for the **Connector token** from the guide and saves
it mode `0600` in the user's config directory. To skip the prompt, set
`PW_CONNECT_TOKEN` in the environment. The Python client uses only the standard
library. The Windows script needs Python 3; it prints an install hint if it cannot find
it. ChromeOS's native Chrome is not exposed to the Linux terminal; run the command in
the ChromeOS Linux container with Chromium installed. Native Android Chrome cannot be
attached; Termux + Termux:X11 + Chromium is experimental, while the app's managed cloud
browser remains the normal Android option.

The client connects to the app's public HTTPS name, so `CONNECT_PORT` and
`CONNECT_PROXY_PORT` stay on `127.0.0.1` and are never published. The client token can
open either the browser or proxy bridge but cannot read the API or run tasks; the API
token works as a connector token as well. Only one connector control session is active
at a time; a new connection replaces the old one, regardless of mode. Stopping a
browser-mode connector leaves the app's browser connection pointed at the loopback
bridge until the user switches back to a managed profile. The local browser is not shut
down. Stopping a proxy-mode connector drops the proxy and closes the managed browser it
was using (or closes it before its next use if a task was still running). Activating a
connector replaces the saved browser connection, including any saved external SSH tunnel
or SSH key; the `/connect` guide and the runtime API are the places to restore another
connection.

The user's browser keeps its real profile, history, cookies and open tabs. Closing or
switching the app connection only disconnects the CDP controller; it does not shut that
browser down. Commands, screenshots, page watchers and agent tasks all use the attached
browser. A watcher's managed tab opens in that browser like any other tab. The app
cannot read files on the user's computer; uploads still need files in the mapped
`/mnt/user-volume` on the cloud desktop. Downloads from an attached browser stay in
that computer's download folder rather than the app's cloud downloads directory.

Prefer an official API, export, webhook, notification or connector when one exists.
Use the attached browser for the user's own logged-in duties when no supported API
covers the task. Do not try to defeat CAPTCHAs, access controls or anti-bot challenges,
and do not automate where a site's terms prohibit it; report the block and stop for a
human login or sanctioned integration.

`AGENT_MAX_CONCURRENT_TASKS` (default `4`) caps how many agent tasks the service runs
at once; extra tasks stay queued.

## Sites that challenge the managed browser

Cloudflare and similar bot-protection systems may challenge a browser because of its
automation fingerprint, its network/IP, or the site's own rules. The managed
Chrome-family browser now starts the installed Chrome binary as a normal profile with a
fixed loopback debug port. That removes Playwright's automation switches and matches the
connector's launch, which avoids many false positives. It does not defeat CAPTCHAs,
access controls, or network/IP blocks, and the app never tries to bypass them.

- If a login page shows a CAPTCHA or human-verification challenge, open the KDE desktop
  over noVNC, complete it manually in the visible browser, and let the profile save the
  cookies. Then retry the agent task.
- If a site blocks the cloud host's network/IP, no browser launch flag changes that.
  Use the reverse connector on your own computer: browser mode drives your local
  browser, while proxy mode keeps the managed cloud browser but sends its traffic
  through your network. Upwork's Cloudflare protection, for example, rejects this app
  host's datacenter IP even for a normal Chrome launch; a proxy-mode connector uses your
  own egress.

## Page watchers

A **watcher** is a stored page rule that runs inside this app. It is closer to a
managed userscript than to a webhook: its extractor is evaluated in a real tab in the
current persistent browser profile, so it can see pages behind saved logins. It is not
installed in the user's everyday browser and needs no Greasemonkey or extension
installation. The extractor runs in the page with the page's own access, but it never
receives the app's API token or deployment credentials.

Each watcher owns a dedicated tab. The tab appears in the live browser and in
`GET /v1/browser/pages`. If a person closes it, the runtime opens it again at the
watcher's URL. The tab uses the saved profile; its title and page are visible on the
desktop. A watcher does not take over a browser-chat tab.

### Extractor and rule

An extractor returns a value; a rule compares that value with the previous baseline.

CSS extractor:

```json
{
  "type": "css",
  "selector": ".price",
  "as": "text"
}
```

`as` can be `text`, `html`, `value`, `attribute` (with `attribute`), `count` or
`exists`. `all: true` returns an array for the per-node modes. A JavaScript expression
extractor receives the page context and must return a JSON-serializable value:

```json
{
  "type": "expression",
  "expression": "() => Number(document.querySelector('.price').textContent.replace(/[^0-9.]/g, ''))"
}
```

Rules (`operator`):

| Operator | Fires when |
| --- | --- |
| `changed` | The value differs from the previous value. |
| `increased` | The numeric value is greater than the previous value. |
| `decreased` | The numeric value is less than the previous value. |
| `became_true` | The value was falsey and is now truthy. |
| `became_false` | The value was truthy and is now falsey. |

`increased` and `decreased` need numbers; use `Number(...)` in an expression when the
page exposes text. A watch for "price below 100" can return a boolean from the
expression and use `became_true`, so that a later rise and fall can fire again.

The first successfully extracted value becomes the **baseline** and does not create
an event. Later checks create at most one event when the rule fires. The baseline is
updated on every successful check, including when a cooldown suppresses the event, so
suppressed changes are not replayed later. The cooldown is measured from the last
emitted event.

Observation must be continuous for a comparison to be meaningful. If a check fails,
returns no value, leaves the URL scope, or the runtime has to reopen its tab, the
baseline is discarded. The next successful value is a fresh baseline and does not emit.
A deliberate `refresh_seconds` reload is still part of continuous observing and can
emit. A service restart starts every enabled watcher with a fresh baseline, so changes
that happened while the app or browser was down are not reported later as new.

An expression returning `undefined` means "no value on this check"; the watcher has
no current baseline. `null` is a real value. A CSS selector that is missing returns no
value for the per-node modes, but `count` returns `0` and `exists` returns `false`.
Use `count` or `exists` when disappearance or a new item is the event.

### Pages, scope and health

The watcher opens `url` and evaluates it every `interval_seconds` (default 30).
`refresh_seconds` optionally reloads the managed tab before a check when that interval
has elapsed. Without it, the watcher reads the live DOM; useful for single-page apps
that update themselves.

By default the tab must stay on the starting origin. Set `url_pattern` to a regular
expression (matched with `re.search`) when the flow legitimately spans origins, for
example a sign-in host and the application host. If the tab is outside scope, the
watcher does not evaluate the page; it reports `needs_attention` with the current host.
Finish signing in in the watched tab or return it to the target page, and checks resume
when the URL is in scope. A watcher never infers what happened while it was offline.

State values:

- `pending` — waiting for the first check;
- `watching` — the extractor is running and the baseline is current;
- `waiting` — the extractor returned no value on the last check;
- `needs_attention` — the page is outside the allowed URL scope;
- `error` — the last check failed (selector, page load, expression or wrong value type);
- `paused` — disabled by the client.

`has_baseline` is true only while `last_value` is a valid comparison baseline. Pending,
waiting, out-of-scope and error states clear it. Clients should use that flag rather
than treating a non-null `last_value` as current.

Changing `url`, `url_pattern`, `extractor`, `operator` or `enabled` resets the baseline
and closes the managed tab. Changing only the name, interval or cooldown keeps the
current baseline. A stale check cannot overwrite a newer watcher revision.

### API

```bash
# Register a price-change watcher.
curl -sS -X POST "$PW/v1/watchers" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
    "name": "Price change",
    "url": "https://shop.example.com/product",
    "extractor": {"type": "css", "selector": ".price", "as": "text"},
    "operator": "changed",
    "interval_seconds": 30
  }'

# Register a new-message watcher using the number of matching items.
curl -sS -X POST "$PW/v1/watchers" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
    "name": "New inbox message",
    "url": "https://app.example.com/inbox",
    "extractor": {"type": "css", "selector": ".message", "as": "count"},
    "operator": "increased",
    "interval_seconds": 30
  }'

# Poll from a cursor. Keep next_after as the cursor for the next request.
curl -sS "$PW/v1/watch-events?after=0&limit=100" \
  -H "Authorization: Bearer $TOKEN"
```

`POST /v1/watchers/preview` runs an extractor against a URL without storing a watcher.
`POST /v1/watchers/{id}/test` runs the stored extractor without changing its baseline
or emitting an event. `GET /v1/watch-events` returns ascending event IDs,
`next_after` and `has_more`; an optional `watcher_id` filters the stream. There is no
acknowledgement: keep the last consumed ID. Events are retained for
`WATCHER_EVENT_RETENTION_DAYS` (default 30) and are removed with their watcher.

`MAX_WATCHERS` (default 100) limits registered watchers and
`WATCHER_EVALUATE_TIMEOUT_SECONDS` (default 15) bounds one extractor evaluation.
Enabled watchers start the persistent browser when needed, even when
`BROWSER_AUTOSTART` is false. The watcher runner lives in the API service; it does not
add another systemd unit.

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
| `nginx` | Public port 80: API at `/`, noVNC under `/vnc/`, outbound connector WebSockets under `/v1/connect/` with long idle timeouts. |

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

The browser connection feature uses the `openssh-client` package on the app host. The
API process starts `ssh` with a fixed argument list, a key credential file owned by the
app user and a `known_hosts` file under the session data directory. No separate
systemd unit or root helper is installed for tunnels; the tunnel runs as a child of the
API process and is stopped when the connection is closed or retargeted.

The reverse connector runs in the same API process. It opens a loopback listener only
while a client control WebSocket is connected. Browser mode listens for CDP on
`CONNECT_PORT` and pairs each local connection with an outbound stream WebSocket from
the client. Proxy mode listens for SOCKS5 on `CONNECT_PROXY_PORT`; each CONNECT target
is sent over the control WebSocket and the client opens that destination TCP connection
before opening its stream. The connector client scripts (`connect.sh`, `connect.ps1`,
`connect.py`) support both modes and the `/connect` guide documents them; they live in
the app's static source and are embedded in `install.sh`; nginx proxies the WebSocket
paths with `Upgrade`/`Connection` headers and a 12-hour read timeout.

The generated test is a pytest-playwright file. It runs headless with
`--tracing=retain-on-failure`, `--video=retain-on-failure` and
`--screenshot=only-on-failure`. Artifacts live under the test job's attempt folder.

Chrome, Chromium and Edge are launched directly by the app with a persistent profile
and a fixed loopback remote-debugging port, then browser-use and Playwright attach over
CDP. The launched process has no Playwright automation switches and no
`--enable-automation`; the same command-line shape is used by the reverse connector on
the user's computer. Firefox and WebKit are launched as Playwright persistent contexts
and are driven by the app's browser-agnostic JSON-action agent. The Chromium-family
agent uses `browser-use==0.13.14` intentionally: it is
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
- Page watcher expressions are trusted code supplied through the authenticated API.
  They execute in the watched page and can read or fetch anything that page can; they
  do not receive the deployment API token. Prefer CSS extractors where they express
  the rule, and only allow trusted clients to register watchers.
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
- An attached browser is the user's own session. Its tabs, cookies, saved logins and
  open pages are visible to anyone who can use the app's API token or noVNC. The app
  does not close that browser, but the agent can navigate, click and type in the
  allowed tabs. Only attach a browser and profile that the deployment is allowed to
  control. Direct CDP URLs may be private and VPN-only by design; do not expose the
  user's debug port or the app's API token to untrusted networks.
- SSH tunnel private keys are write-only through the API, stored mode `0600`, and never
  returned in status responses. Use a dedicated key for this app. Host keys are
  accepted on first use and pinned for later connections unless a known_hosts block is
  supplied. Password-based SSH authentication is not supported.
- The `/connect` guide is an owner-facing secret page: its HTTP Basic password
  (`CONNECT_PASSWORD`, or `API_TOKEN` as a fallback) reveals the API token, the
  connector token and the current known VNC password. Protect and rotate those values.
  The app records the current VNC password in a mode-0600 state file under its data
  directory (including changes made through `PUT /v1/desktop/vnc`) so the guide and the
  authenticated control panel can use it. The control panel receives it from
  `GET /v1/desktop` to build the noVNC iframe URL with the password; unauthenticated
  routes never return it.
- The connector token (`CONNECT_TOKEN`) opens the browser or proxy bridge, not the
  general API. The public `/scripts/connect.*` files embed no credentials; the client
  prompts for the token and stores it mode `0600` in the user's config directory. The
  loopback bridge ports (`CONNECT_PORT` and `CONNECT_PROXY_PORT`) are not published.
  The connector uses outbound WebSockets to the app's normal HTTPS endpoint, so it does
  not require a public IP or inbound firewall rule on the user's computer.
- A browser-mode connector can drive the local browser's existing tabs and sessions.
  Only run it with a dedicated browser profile the deployment is allowed to control.
  A proxy-mode connector makes the computer's network the managed browser's egress; any
  client with the API token can then use a network path from that computer. Only connect
  a computer and network the deployment is allowed to use, and stop the proxy when it is
  not needed. One control session is active at a time; a new connection replaces the old
  one.
- Runtime AI settings are write-only for the API key: `GET /v1/ai` returns only whether
  a key is configured. The saved override stores the key in mode-0600
  `ai-settings.json` on the data directory, so anyone who can read the app data or make
  authenticated API calls can use or replace that AI credential. Use a dedicated key
  when possible and remove the app data when decommissioning the deployment.
- `API_TOKEN`, `VNC_PASSWORD`, `CONNECT_TOKEN` and `CONNECT_PASSWORD` are generated at
  install time when left blank. Set them explicitly in the deployment environment if
  clients and desktop users must keep the same credentials across a reinstall or a
  rebuild of the root disk. The initial credentials are printed in the usage output;
  later VNC changes are made at runtime.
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
repair retries, the concurrent agent queue (different tabs run in parallel, the same
tab stays ordered) and page watchers (baseline, price change, new-item count, preview
and cursor pagination) with mocked execution where appropriate. They also cover the
external-browser connection against a real headless Chrome CDP endpoint, credential
redaction/validation, the SSH tunnel command/lifecycle, the protected connection
guide/scripts, runtime AI-settings persistence/redaction, and the reverse WebSocket
connector attaching a real headless Chrome through a temporary app server. The engine
deployment also exercises the real DeepSeek-compatible agent and test-runner user on
KDE.

## Limitations

- No multi-user VM isolation, RDP server or desktop audio.
- One active persistent browser at a time. Each engine keeps a separate profile and
  switching engines restarts the browser, so open tabs are lost while logins persist.
  Agent tasks on different tabs run concurrently through separate CDP controllers;
  tasks on the same tab are serialized. The controllers share the profile, so a human
  using the desktop can still race an API call on the same tab.
- A site's CAPTCHA, access-control challenge, or IP/network block is not something the
  app defeats. The managed browser can look like a normal Chrome process, but a human
  may still need to sign in or solve a challenge over noVNC, and sites that block the
  cloud host's IP require the connected browser or a network path through the user's
  machine.
- The attached-browser mode works with Chrome-family CDP endpoints. Firefox, WebKit and
  other non-CDP browsers cannot be attached. The app takes over the existing context;
  it cannot isolate an attached browser from the user's other tabs, extensions or
  normal browsing. The app cannot read arbitrary files on the user's computer, so page
  uploads still need files copied to the mapped `/mnt/user-volume`.
- The reverse connector's browser mode is Chrome-family/CDP only and one control
  session is active at a time. Proxy mode forwards TCP through SOCKS5; it does not
  forward UDP. It is tested with the Chromium-family managed browsers (the default
  engine); Firefox and WebKit use Playwright's proxy option. Its client scripts require
  Python 3; Windows has a PowerShell wrapper that finds it. Native Android Chrome cannot
  be attached; Termux + X11 + Chromium is experimental. The connector stores its token
  in the client config directory and the app stores no list of connected client devices.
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
- Page watchers poll the DOM on their interval. They are not installed extensions and
  have no MutationObserver/background-service-worker API; use a small expression and a
  short interval when sub-second latency matters. They do not observe anything while
  the app, browser or watched tab is not running, and do not replay changes that
  happened during that gap. Engine switches and service restarts reopen the managed
  tabs from their configured URLs.
- There is no server-side cleanup of old screenshots, videos, traces or generated code.
  The persistent `sessions/tests` area grows with use.
