#!/usr/bin/env python3
"""Outbound connector for Playwright Desktop.

Browser mode starts or reuses a local Chrome-family browser with remote
debugging and exposes it to the app over a loopback CDP bridge. Proxy mode
exposes this computer's network as a SOCKS5 egress for the app's managed cloud
browser. Both use outbound WebSockets, so no inbound port or public IP is
needed on the user's computer.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import getpass
import hashlib
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 64 * 1024 * 1024


class WebSocketError(Exception):
    pass


class WebSocketAuthError(WebSocketError):
    pass


class WebSocketClosed(WebSocketError):
    pass


class WebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self._send_lock = asyncio.Lock()
        self._closed = False

    @classmethod
    async def connect(
        cls,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> "WebSocket":
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"ws", "wss"} or not parsed.hostname:
            raise WebSocketError(f"Not a WebSocket URL: {url}")
        secure = parsed.scheme == "wss"
        host = parsed.hostname
        port = parsed.port or (443 if secure else 80)
        host_header = host
        if ":" in host and not host.startswith("["):
            host_header = f"[{host}]"
        default_port = 443 if secure else 80
        if port != default_port:
            host_header += f":{port}"
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        ssl_context = ssl.create_default_context() if secure else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                host,
                port,
                ssl=ssl_context,
                server_hostname=host if ssl_context else None,
            ),
            timeout=timeout,
        )
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request_headers = {
            "Host": host_header,
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": key,
            "Sec-WebSocket-Version": "13",
            "User-Agent": "playwright-desktop-connector/1",
        }
        if headers:
            request_headers.update(headers)
        lines = [f"GET {target} HTTP/1.1"]
        lines.extend(f"{name}: {value}" for name, value in request_headers.items())
        writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
        await writer.drain()
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
        except Exception:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            raise
        head = raw.decode("iso-8859-1", errors="replace").split("\r\n")
        status_parts = head[0].split(" ", 2)
        status = int(status_parts[1]) if len(status_parts) > 1 and status_parts[1].isdigit() else 0
        if status != 101:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            if status in {401, 403}:
                raise WebSocketAuthError(f"The app rejected the connector token (HTTP {status}).")
            raise WebSocketError(f"The app refused the WebSocket connection (HTTP {status}).")
        response_headers: dict[str, str] = {}
        for line in head[1:]:
            name, separator, value = line.partition(":")
            if separator:
                response_headers[name.strip().lower()] = value.strip()
        expected = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if response_headers.get("sec-websocket-accept") != expected:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            raise WebSocketError("The app returned an invalid WebSocket handshake.")
        sock = writer.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        return cls(reader, writer)

    async def _send(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise WebSocketClosed("The WebSocket is closed.")
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65_536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytearray(payload)
        for index in range(length):
            masked[index] ^= mask[index % 4]
        async with self._send_lock:
            self.writer.write(bytes(header) + bytes(masked))
            await self.writer.drain()

    async def send_text(self, text: str) -> None:
        await self._send(0x1, text.encode("utf-8"))

    async def send_binary(self, data: bytes) -> None:
        await self._send(0x2, data)

    async def ping(self) -> None:
        await self._send(0x9, b"")

    async def recv(self) -> tuple[int, bytes]:
        fragments: list[bytes] = []
        message_opcode: int | None = None
        try:
            while True:
                first, second = await self.reader.readexactly(2)
                fin = bool(first & 0x80)
                opcode = first & 0x0F
                masked = bool(second & 0x80)
                length = second & 0x7F
                if length == 126:
                    length = struct.unpack("!H", await self.reader.readexactly(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
                if length > MAX_MESSAGE:
                    raise WebSocketError("The app sent an oversized WebSocket message.")
                mask = await self.reader.readexactly(4) if masked else None
                data = await self.reader.readexactly(length)
                if mask is not None:
                    data = bytes(value ^ mask[index % 4] for index, value in enumerate(data))
                if opcode == 0x8:
                    raise WebSocketClosed("The app closed the WebSocket.")
                if opcode == 0x9:
                    await self._send(0xA, data)
                    continue
                if opcode == 0xA:
                    continue
                if opcode in {0x1, 0x2}:
                    message_opcode = opcode
                    fragments = [data]
                elif opcode == 0x0:
                    if message_opcode is None:
                        continue
                    fragments.append(data)
                else:
                    continue
                if fin and message_opcode is not None:
                    return message_opcode, b"".join(fragments)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            raise WebSocketClosed("The WebSocket connection ended.") from exc

    async def close(self, code: int = 1000) -> None:
        if self._closed:
            return
        with contextlib.suppress(Exception):
            await self._send(0x8, struct.pack("!H", code))
        self._closed = True
        with contextlib.suppress(Exception):
            self.writer.close()
        with contextlib.suppress(Exception):
            await self.writer.wait_closed()


def config_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "cj-playwright-connect"


def config_path() -> Path:
    return config_dir() / "connector.json"


def load_config() -> dict[str, Any]:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config: dict[str, Any]) -> None:
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            temporary.chmod(0o600)
        temporary.replace(path)
        with contextlib.suppress(OSError):
            path.chmod(0o600)
    except OSError:
        pass


def normalize_app_url(value: str) -> str:
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SystemExit("The app URL must be an absolute http(s) URL.")
    if parsed.username or parsed.password:
        raise SystemExit("The app URL must not contain credentials.")
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "")
    )


def websocket_url(app_url: str, path: str) -> str:
    parsed = urllib.parse.urlsplit(app_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urllib.parse.urlunsplit(
        (scheme, parsed.netloc, parsed.path.rstrip("/") + path, "", "")
    )


def cdp_ready(port: int) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=1.2) as response:
            return response.status == 200
    except Exception:
        return False


def browser_candidates() -> list[Path]:
    env = os.environ.get("PW_CHROME_BIN", "").strip()
    candidates: list[Path] = []
    if env:
        candidates.append(Path(env).expanduser())
    if sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            ]
        )
    elif os.name == "nt":
        roots = [
            os.environ.get("PROGRAMFILES"),
            os.environ.get("PROGRAMFILES(X86)"),
            os.environ.get("LOCALAPPDATA"),
        ]
        for root in roots:
            if not root:
                continue
            base = Path(root)
            candidates.extend(
                [
                    base / "Google" / "Chrome" / "Application" / "chrome.exe",
                    base / "Chromium" / "Application" / "chrome.exe",
                    base / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                ]
            )
    else:
        prefix = Path(os.environ.get("PREFIX", "/usr"))
        candidates.extend(
            [
                Path("/usr/bin/google-chrome"),
                Path("/usr/bin/google-chrome-stable"),
                Path("/usr/bin/chromium"),
                Path("/usr/bin/chromium-browser"),
                Path("/snap/bin/chromium"),
                prefix / "bin" / "chromium",
                prefix / "bin" / "chromium-browser",
            ]
        )
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "msedge",
    ):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    seen: set[str] = set()
    result: list[Path] = []
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            result.append(path)
    return result


async def ensure_local_browser(port: int, *, no_browser: bool, no_sandbox: bool, wait: float) -> None:
    if cdp_ready(port):
        print(f"Using the local browser already listening on 127.0.0.1:{port}.")
        return
    if no_browser:
        raise SystemExit(
            f"No browser is listening on 127.0.0.1:{port}. Start Chrome/Chromium with "
            f"--remote-debugging-port={port} and try again."
        )
    candidates = browser_candidates()
    if not candidates:
        print(
            "No local Chrome/Chromium was found. Install one, or start it with:\n"
            f"  chrome --remote-debugging-port={port} --remote-debugging-address=127.0.0.1 "
            "--user-data-dir=\"$HOME/chrome-automation\"\n"
            "You can also set PW_CHROME_BIN to the browser executable.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    executable = candidates[0]
    profile = config_dir() / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    if (
        sys.platform.startswith("linux")
        and not os.environ.get("DISPLAY")
        and not os.environ.get("WAYLAND_DISPLAY")
    ):
        print(
            "No graphical display is available. Run the connector from a desktop "
            "session (on ChromeOS use the Linux Terminal app; on Termux start "
            "Termux:X11 first), or pass --no-browser with a browser already "
            "listening on the debug port.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    command = [
        str(executable),
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if no_sandbox or os.environ.get("PW_CHROME_NO_SANDBOX", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        command.extend(["--no-sandbox", "--disable-setuid-sandbox"])
    kwargs: dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200
    else:
        kwargs["start_new_session"] = True
    print(f"Starting local browser: {executable}")
    print(f"  profile: {profile}")
    subprocess.Popen(command, **kwargs)
    deadline = asyncio.get_running_loop().time() + wait
    while asyncio.get_running_loop().time() < deadline:
        if cdp_ready(port):
            print(f"Local browser is ready on 127.0.0.1:{port}.")
            return
        await asyncio.sleep(0.25)
    print(
        f"The browser did not open 127.0.0.1:{port} within {wait:g} seconds.\n"
        "Make sure you are using a desktop session (for ChromeOS, the Linux "
        "Terminal app). If the sandbox prevents startup, run with "
        "PW_CHROME_NO_SANDBOX=1.",
        file=sys.stderr,
    )
    raise SystemExit(1)


def prompt_token() -> str:
    try:
        token = getpass.getpass("Connector token (from the app's /connect guide): ").strip()
    except (EOFError, KeyboardInterrupt):
        token = ""
    if not token:
        raise SystemExit(
            "A connector token is required. Copy it from the protected /connect "
            "page on the Playwright Desktop deployment."
        )
    return token


def resolve_token(app_url: str, explicit: str, config: dict[str, Any]) -> tuple[str, bool]:
    connections = config.get("connections")
    if not isinstance(connections, dict):
        connections = {}
    stored = ""
    entry = connections.get(app_url)
    if isinstance(entry, dict):
        stored = str(entry.get("token") or "")
    if explicit:
        return explicit, False
    if stored:
        return stored, False
    return prompt_token(), True


def remember_token(app_url: str, token: str, browser_port: int) -> None:
    config = load_config()
    connections = config.get("connections")
    if not isinstance(connections, dict):
        connections = {}
    connections[app_url] = {"token": token, "browser_port": browser_port}
    config["connections"] = connections
    save_config(config)


def forget_token(app_url: str) -> None:
    config = load_config()
    connections = config.get("connections")
    if not isinstance(connections, dict) or app_url not in connections:
        return
    connections.pop(app_url, None)
    config["connections"] = connections
    save_config(config)


async def connect_control(app_url: str, token: str, mode: str = "browser") -> WebSocket:
    if mode == "proxy":
        url = websocket_url(app_url, "/v1/connect/control?mode=proxy&activate=0")
    else:
        url = websocket_url(app_url, "/v1/connect/control?activate=1")
    return await WebSocket.connect(
        url,
        headers={"Authorization": f"Bearer {token}"},
    )


async def pipe_stream(stream_id: str, app_url: str, token: str, browser_port: int) -> None:
    websocket: WebSocket | None = None
    writer: asyncio.StreamWriter | None = None
    try:
        websocket = await WebSocket.connect(
            websocket_url(
                app_url,
                "/v1/connect/stream/" + urllib.parse.quote(stream_id, safe=""),
            ),
            headers={"Authorization": f"Bearer {token}"},
        )
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", browser_port),
            timeout=10,
        )

        async def tcp_to_ws() -> None:
            assert websocket is not None
            while True:
                data = await reader.read(65_536)
                if not data:
                    return
                await websocket.send_binary(data)

        async def ws_to_tcp() -> None:
            assert websocket is not None
            assert writer is not None
            while True:
                opcode, data = await websocket.recv()
                if opcode == 0x2 and data:
                    writer.write(data)
                    await writer.drain()

        tasks = {asyncio.create_task(tcp_to_ws()), asyncio.create_task(ws_to_tcp())}
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                task.result()
    except Exception as exc:
        print(f"Browser stream stopped: {exc}", file=sys.stderr)
    finally:
        if websocket is not None:
            await websocket.close()
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def pipe_proxy_stream(
    stream_id: str,
    app_url: str,
    token: str,
    host: str,
    port: int,
    control: WebSocket,
) -> None:
    """Open the destination from this computer and tunnel it to the app."""
    websocket: WebSocket | None = None
    writer: asyncio.StreamWriter | None = None
    reader: asyncio.StreamReader | None = None
    try:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port),
                timeout=20,
            )
        except Exception as exc:
            with contextlib.suppress(Exception):
                await control.send_text(
                    json.dumps(
                        {
                            "type": "stream_error",
                            "id": stream_id,
                            "message": f"Could not connect to {host}:{port}: {exc}",
                        }
                    )
                )
            return
        websocket = await WebSocket.connect(
            websocket_url(
                app_url,
                "/v1/connect/stream/" + urllib.parse.quote(stream_id, safe=""),
            ),
            headers={"Authorization": f"Bearer {token}"},
        )

        async def tcp_to_ws() -> None:
            assert websocket is not None
            assert reader is not None
            while True:
                data = await reader.read(65_536)
                if not data:
                    return
                await websocket.send_binary(data)

        async def ws_to_tcp() -> None:
            assert websocket is not None
            assert writer is not None
            while True:
                opcode, data = await websocket.recv()
                if opcode == 0x2 and data:
                    writer.write(data)
                    await writer.drain()

        tasks = {asyncio.create_task(tcp_to_ws()), asyncio.create_task(ws_to_tcp())}
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                task.result()
    except Exception as exc:
        print(f"Proxy stream stopped: {exc}", file=sys.stderr)
    finally:
        if websocket is not None:
            await websocket.close()
        if writer is not None:
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def drive_control(
    control: WebSocket,
    app_url: str,
    token: str,
    browser_port: int,
    mode: str = "browser",
) -> None:
    tasks: set[asyncio.Task[Any]] = set()
    ping_stop = asyncio.Event()

    async def ping_loop() -> None:
        while not ping_stop.is_set():
            try:
                await asyncio.wait_for(ping_stop.wait(), timeout=20)
            except asyncio.TimeoutError:
                with contextlib.suppress(Exception):
                    await control.ping()

    pinger = asyncio.create_task(ping_loop())
    try:
        while True:
            opcode, data = await control.recv()
            if opcode != 0x1:
                continue
            try:
                message = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            kind = message.get("type")
            if kind == "hello":
                app_name = message.get("app") or "Playwright Desktop"
                if message.get("mode") == "proxy":
                    print(
                        f"Connected to {app_name} as a network proxy "
                        f"(SOCKS5 bridge 127.0.0.1:{message.get('proxy_port')})."
                    )
                else:
                    print(
                        f"Connected to {app_name} "
                        f"(bridge port {message.get('bridge_port')})."
                    )
            elif kind == "open":
                stream_id = str(message.get("id") or "")
                if not stream_id:
                    continue
                target = message.get("target")
                if isinstance(target, dict):
                    host = str(target.get("host") or "")
                    try:
                        port = int(target.get("port") or 0)
                    except (TypeError, ValueError):
                        port = 0
                    if not host or not 1 <= port <= 65_535:
                        with contextlib.suppress(Exception):
                            await control.send_text(
                                json.dumps(
                                    {
                                        "type": "stream_error",
                                        "id": stream_id,
                                        "message": "Invalid proxy target.",
                                    }
                                )
                            )
                        continue
                    task = asyncio.create_task(
                        pipe_proxy_stream(stream_id, app_url, token, host, port, control)
                    )
                elif mode == "proxy":
                    with contextlib.suppress(Exception):
                        await control.send_text(
                            json.dumps(
                                {
                                    "type": "stream_error",
                                    "id": stream_id,
                                    "message": "Missing proxy target.",
                                }
                            )
                        )
                    continue
                else:
                    task = asyncio.create_task(
                        pipe_stream(stream_id, app_url, token, browser_port)
                    )
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            elif kind == "notice":
                prefix = "Warning: " if message.get("level") == "warning" else ""
                print(prefix + str(message.get("message") or ""))
            elif kind == "error":
                print(
                    "The app reported a connector error: "
                    + str(message.get("message") or message.get("code") or "unknown"),
                    file=sys.stderr,
                )
    finally:
        ping_stop.set()
        pinger.cancel()
        await asyncio.gather(pinger, return_exceptions=True)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def maintain_connection(args: argparse.Namespace) -> None:
    app_url = normalize_app_url(args.app_url)
    explicit = str(args.token or os.environ.get("PW_CONNECT_TOKEN") or "").strip()
    config = load_config()
    token, prompted = resolve_token(app_url, explicit, config)
    delay = 1.0
    while True:
        if args.mode != "proxy":
            await ensure_local_browser(
                args.browser_port,
                no_browser=args.no_browser,
                no_sandbox=args.no_sandbox,
                wait=args.browser_wait,
            )
        try:
            control = await connect_control(app_url, token, args.mode)
        except WebSocketAuthError as exc:
            if explicit:
                print(str(exc), file=sys.stderr)
                raise SystemExit(2)
            print(str(exc), file=sys.stderr)
            forget_token(app_url)
            token = prompt_token()
            prompted = True
            continue
        except Exception as exc:
            print(
                f"Could not reach {app_url}: {exc}. Retrying in {delay:g}s...",
                file=sys.stderr,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
            continue
        delay = 1.0
        remember_token(app_url, token, args.browser_port)
        if prompted:
            print(f"Token saved for {app_url} in {config_path()}.")
        if args.mode == "proxy":
            print(
                "The app can now route its managed browser through this computer. "
                "Press Ctrl+C to stop the connector."
            )
        else:
            print("The app can now use this computer's browser. Press Ctrl+C to stop the connector.")
        try:
            await drive_control(control, app_url, token, args.browser_port, args.mode)
        except WebSocketClosed:
            pass
        except Exception as exc:
            print(f"Connector connection ended: {exc}", file=sys.stderr)
        finally:
            await control.close()
        print("Reconnecting to the app...")
        await asyncio.sleep(1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Connect this computer's Chrome/Chromium browser, or its network as a "
            "SOCKS5 proxy, to Playwright Desktop."
        )
    )
    parser.add_argument(
        "--app-url",
        default=os.environ.get("PW_APP_URL", ""),
        help="Playwright Desktop base URL (for example https://browser.example.com/).",
    )
    parser.add_argument(
        "--token",
        default="",
        help="Connector token from the app's protected /connect guide.",
    )
    parser.add_argument(
        "--mode",
        choices=("browser", "proxy"),
        default=os.environ.get("PW_CONNECT_MODE", "browser").strip().lower() or "browser",
        help=(
            "browser (default) attaches this computer's browser over CDP; "
            "proxy exposes this computer's network as a SOCKS5 egress for the "
            "app's managed cloud browser."
        ),
    )
    parser.add_argument(
        "--browser-port",
        type=int,
        default=9222,
        help="Local Chrome remote-debugging port (default: 9222; unused in proxy mode).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Require a browser already listening on --browser-port instead of starting one.",
    )
    parser.add_argument(
        "--no-sandbox",
        action="store_true",
        help="Pass --no-sandbox when starting a local browser (for restricted containers).",
    )
    parser.add_argument(
        "--browser-wait",
        type=float,
        default=20.0,
        help="Seconds to wait for a newly started local browser.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.app_url:
        print("--app-url is required.", file=sys.stderr)
        return 2
    try:
        asyncio.run(maintain_connection(args))
    except KeyboardInterrupt:
        print("\nConnector stopped.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
