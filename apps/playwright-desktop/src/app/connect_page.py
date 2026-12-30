from __future__ import annotations

import html
import shlex
from typing import Any


def _code(value: str, element_id: str = "") -> str:
    id_attr = f' id="{html.escape(element_id)}"' if element_id else ""
    return f"<code{id_attr}>{html.escape(value)}</code>"


def render_connect_page(
    *,
    base_url: str,
    api_token: str,
    connect_token: str,
    connect_password: str,
    vnc_password: str,
    vnc_auth_enabled: bool,
    connect_port: int,
    connect_proxy_port: int,
    connect_enabled: bool,
) -> str:
    base = base_url.rstrip("/")
    no_vnc = f"{base}/vnc/vnc.html?autoconnect=true&resize=scale"
    linux_command = f"curl -fsSL {base}/scripts/connect.sh | sh -"
    linux_token_command = (
        f"curl -fsSL {base}/scripts/connect.sh | "
        f"PW_CONNECT_TOKEN={shlex.quote(connect_token)} sh -"
    )
    windows_command = f"irm {base}/scripts/connect.ps1 | iex"
    powershell_token = connect_token.replace("'", "''")
    windows_token_command = (
        f"$env:PW_CONNECT_TOKEN='{powershell_token}'; irm {base}/scripts/connect.ps1 | iex"
    )
    proxy_linux_command = f'curl -fsSL "{base}/scripts/connect.sh?mode=proxy" | sh -'
    proxy_linux_token_command = (
        f'curl -fsSL "{base}/scripts/connect.sh?mode=proxy" | '
        f"PW_CONNECT_TOKEN={shlex.quote(connect_token)} sh -"
    )
    proxy_windows_command = f'irm "{base}/scripts/connect.ps1?mode=proxy" | iex'
    proxy_windows_token_command = (
        f"$env:PW_CONNECT_TOKEN='{powershell_token}'; "
        f'irm "{base}/scripts/connect.ps1?mode=proxy" | iex'
    )
    if vnc_auth_enabled:
        if vnc_password:
            vnc_line = _code(vnc_password, "vnc-password")
        else:
            vnc_line = (
                "Not stored by the app. Use the initial value in the engine usage "
                "output, or set a new one under <strong>Desktop access</strong>."
            )
    else:
        vnc_line = (
            "<strong>VNC authentication is disabled.</strong> Anyone with the "
            "desktop URL can connect; set a password under Desktop access."
        )
    if not connect_enabled:
        status = (
            '<p class="warning"><strong>The connector is disabled on this '
            "deployment.</strong> Set <code>CONNECT_ENABLED=true</code> or leave "
            "it unset and redeploy.</p>"
        )
    else:
        status = (
            f'<p class="hint">The default connector exposes your local browser through '
            f"this app's loopback CDP bridge on port <code>{connect_port}</code>. "
            f"Proxy mode exposes your computer's network through a loopback SOCKS5 "
            f"bridge on port <code>{connect_proxy_port}</code> for the managed cloud "
            "browser. Both modes use outbound WebSockets, so they work behind NAT "
            "and provider firewalls; no inbound port is opened on your computer.</p>"
        )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Playwright Desktop connection guide</title>
  <style>
    :root {{ color-scheme: dark; --bg:#090d16; --card:#111827; --line:#243044; --muted:#94a3b8; --accent:#38bdf8; --ok:#86efac; --warn:#fbbf24; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; background:radial-gradient(1000px 560px at 10% -10%,#12314a 0%,var(--bg) 58%); color:#e5edf7; font-family:ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; line-height:1.55; }}
    main {{ width:min(1120px,94vw); margin:30px auto 60px; }}
    h1 {{ font-size:24px; margin:0 0 6px; }} h1 span {{ color:var(--accent); }}
    h2 {{ font-size:17px; margin:22px 0 8px; }}
    p {{ margin:8px 0; }} a {{ color:var(--accent); }}
    .top {{ display:flex; gap:12px; flex-wrap:wrap; margin:0 0 18px; font-size:13px; }}
    .top a {{ border:1px solid var(--line); border-radius:999px; padding:6px 11px; text-decoration:none; background:#0d1522; }}
    .card {{ border:1px solid var(--line); border-radius:15px; padding:16px 18px; background:rgba(17,24,39,.88); margin:14px 0; }}
    .hint {{ color:var(--muted); font-size:13px; }}
    .warning {{ color:var(--warn); font-size:13px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    td {{ border-bottom:1px solid var(--line); padding:8px 6px; vertical-align:top; }}
    td:first-child {{ width:190px; color:var(--muted); }}
    code {{ font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:12px; background:#070c15; border:1px solid #1b2a3e; border-radius:5px; padding:1px 5px; overflow-wrap:anywhere; }}
    pre {{ margin:9px 0 0; padding:12px; background:#070c15; border:1px solid #1b2a3e; border-radius:9px; overflow:auto; font-size:12px; line-height:1.5; }}
    pre code {{ background:transparent; border:0; padding:0; }}
    .row {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
    button {{ cursor:pointer; border:1px solid #1e4e73; border-radius:8px; background:#0c4a6e; color:#e0f2fe; padding:6px 10px; font:inherit; font-size:12px; }}
    button:hover {{ background:#075985; }}
    ul {{ margin:8px 0 0; padding-left:20px; }} li {{ margin:5px 0; font-size:13px; }}
    .ok {{ color:var(--ok); }}
  </style>
</head>
<body>
<main>
  <h1>Playwright <span>Desktop</span> connection guide</h1>
  <p class="hint">This page is protected by the connection-guide password. It contains live credentials for this deployment; do not share it.</p>
  <div class="top">
    <a href="/">Control panel</a>
    <a href="/docs">API docs</a>
    <a href="/llms.txt">LLM guide</a>
    <a href="{html.escape(no_vnc)}">Open KDE desktop</a>
  </div>

  <section class="card">
    <h2>Deployment credentials</h2>
    <table>
      <tr><td>App URL</td><td>{_code(base + '/')}</td></tr>
      <tr><td>Desktop (noVNC)</td><td>{_code(no_vnc)}</td></tr>
      <tr><td>VNC password</td><td>{vnc_line}</td></tr>
      <tr><td>API token</td><td><div class="row">{_code(api_token, 'api-token')}<button type="button" data-copy="api-token">Copy</button></div></td></tr>
      <tr><td>Connector token</td><td><div class="row">{_code(connect_token, 'connector-token')}<button type="button" data-copy="connector-token">Copy</button></div></td></tr>
      <tr><td>Connection-guide password</td><td>{_code(connect_password, 'guide-password')}<span class="hint"> (the HTTP Basic password for this page)</span></td></tr>
    </table>
    <p class="hint">The connector token can open this app's browser or proxy bridges only; it cannot read the API, control the desktop, or run agent tasks. The API token can do those things. Treat both as secrets.</p>
  </section>

  <section class="card">
    <h2>Connect in one line</h2>
    {status}
    <p class="hint">Start your local Chrome/Chromium with remote debugging first, or let the connector start a dedicated profile for you. Sign in to your accounts in that browser. On first use the connector asks for the <strong>connector token</strong> above and remembers it on this computer.</p>
    <p><strong>Linux, macOS, ChromeOS Linux container, and Termux</strong></p>
    <pre><code>{html.escape(linux_command)}</code></pre>
    <p class="hint">Non-interactive one-liner using the token directly:</p>
    <pre><code>{html.escape(linux_token_command)}</code></pre>
    <p><strong>Windows PowerShell</strong></p>
    <pre><code>{html.escape(windows_command)}</code></pre>
    <p class="hint">Non-interactive PowerShell one-liner:</p>
    <pre><code>{html.escape(windows_token_command)}</code></pre>
    <p class="hint">The Windows script needs Python 3; if it is missing, the script prints the install command. On ChromeOS, run the Linux command inside the Terminal app / Linux container. The connector starts a local Chromium/Chrome with its own profile if the debug port is not already open.</p>
  </section>

  <section class="card">
    <h2>Use this computer as the network proxy</h2>
    <p class="hint">Proxy mode does not launch Chrome. It makes this computer the outbound network path for the app's managed cloud browser. The app opens a loopback SOCKS5 bridge on <strong>127.0.0.1:{connect_proxy_port}</strong>, switches to its managed browser if needed, and restarts that browser through the proxy. You only need Python 3; Chrome is not required.</p>
    <p><strong>Linux, macOS, ChromeOS Linux container, and Termux</strong></p>
    <pre><code>{html.escape(proxy_linux_command)}</code></pre>
    <p class="hint">Non-interactive one-liner using the token directly:</p>
    <pre><code>{html.escape(proxy_linux_token_command)}</code></pre>
    <p><strong>Windows PowerShell</strong></p>
    <pre><code>{html.escape(proxy_windows_command)}</code></pre>
    <p class="hint">Non-interactive PowerShell one-liner:</p>
    <pre><code>{html.escape(proxy_windows_token_command)}</code></pre>
    <ul>
      <li>Keep this command running. Closing it, pressing Ctrl+C, or losing the connection stops the proxy; the app stops using it and closes the managed browser it had restarted.</li>
      <li>Proxy mode switches the app to its managed cloud browser. It stops driving any browser connected in the normal browser mode; your local browser is not closed.</li>
      <li>Proxy mode uses the managed cloud browser's own persistent profile and cookies, not your local Chrome profile. Sign in again there if the cloud profile does not already have the session; your local browser and its tabs are untouched.</li>
      <li>If an agent task is already running, finish it and rerun this command so the cloud browser can restart through the proxy.</li>
      <li>The cloud browser's web traffic leaves through this computer's internet connection. Sites see this computer's IP, and the app and its agents can reach hosts reachable from this computer. Only run this on a computer and network you trust, and stop the connector to revoke access.</li>
    </ul>
  </section>

  <section class="card">
    <h2>What the connector does</h2>
    <ul>
      <li>Starts a local Chrome/Chromium with <code>--remote-debugging-port=9222</code> and a dedicated profile when needed, or uses the browser already listening there.</li>
      <li>Connects outbound to <strong>{html.escape(base)}</strong> over authenticated WebSockets; your computer needs no public IP or inbound firewall rule.</li>
      <li>The app opens a loopback CDP bridge on <strong>127.0.0.1:{connect_port}</strong> and switches its browser connection to that bridge.</li>
      <li>Browser chats, screenshots, page watchers, and agent tasks then use your local browser's real tabs, cookies, and profile.</li>
      <li>The local browser stays open when the connector stops. The app's browser setting remains pointed at the bridge until you change it back in <a href="/">the control panel</a>.</li>
    </ul>
  </section>

  <section class="card">
    <h2>Manual local browser start</h2>
    <p class="hint">The connector automatically starts a dedicated profile if it can find a browser. For manual setup, use a non-default profile:</p>
    <pre><code>google-chrome --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="$HOME/chrome-automation"</code></pre>
    <pre><code>chromium --remote-debugging-port=9222 --remote-debugging-address=127.0.0.1 --user-data-dir="$HOME/chrome-automation"</code></pre>
    <p class="hint">On macOS use <code>"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"</code>; on Windows use the Chrome executable path. Chrome 136+ requires a non-default <code>--user-data-dir</code> for remote debugging.</p>
    <p class="hint"><strong>Android:</strong> native Android Chrome cannot be attached this way. Termux plus Termux:X11 and Chromium is experimental; use the app's managed cloud browser for regular Android use.</p>
  </section>

  <section class="card">
    <h2>Security and limits</h2>
    <ul>
      <li>Treat the connector token and API token like passwords. This guide is protected; it is not meant to be shared or indexed.</li>
      <li>The CDP bridge listens only on the app server's loopback. Do not expose port 9222 or the bridge port publicly.</li>
      <li>Prefer official APIs, exports, notifications, or webhooks when a service provides them. Use the browser for your own logged-in duties when no supported API covers the work.</li>
      <li>Do not use this to bypass CAPTCHAs, access controls, or anti-bot challenges, or where a site's terms prohibit automation.</li>
      <li>Proxy mode makes this computer an internet egress for the app's managed browser. Any client with the API token can use that network path while the connector is connected. Stop the proxy connector when it is not needed.</li>
      <li>The browser connector supports Chrome/Chromium/Edge family browsers over CDP. Firefox and WebKit cannot be attached this way.</li>
    </ul>
  </section>
</main>
<script>
  document.querySelectorAll('button[data-copy]').forEach((button) => {{
    button.addEventListener('click', async () => {{
      const target = document.getElementById(button.dataset.copy);
      if (!target) return;
      try {{
        await navigator.clipboard.writeText(target.textContent || '');
        const old = button.textContent;
        button.textContent = 'Copied';
        setTimeout(() => {{ button.textContent = old; }}, 1200);
      }} catch (_) {{}}
    }});
  }});
</script>
</body>
</html>
"""


def connect_page_bytes(**kwargs: Any) -> bytes:
    return render_connect_page(**kwargs).encode("utf-8")
