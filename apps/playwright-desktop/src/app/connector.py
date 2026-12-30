from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from .config import Settings
from .errors import AppError
from .socks5 import failure_reply, handshake, success_reply

logger = logging.getLogger(__name__)


def _secret_value(secret: Any) -> str:
    if secret is None:
        return ""
    getter = getattr(secret, "get_secret_value", None)
    return str(getter() if callable(getter) else secret).strip()


def connector_tokens(settings: Settings) -> list[str]:
    tokens: list[str] = []
    for secret in (settings.connect_token, settings.api_token):
        value = _secret_value(secret)
        if value and value not in tokens:
            tokens.append(value)
    return tokens


def docs_passwords(settings: Settings) -> list[str]:
    passwords: list[str] = []
    for secret in (settings.connect_password, settings.api_token):
        value = _secret_value(secret)
        if value and value not in passwords:
            passwords.append(value)
    return passwords


def connector_token(settings: Settings) -> str:
    """The token shown on the protected connection guide."""

    value = _secret_value(settings.connect_token)
    return value or _secret_value(settings.api_token)


def guide_password(settings: Settings) -> str:
    value = _secret_value(settings.connect_password)
    return value or _secret_value(settings.api_token)


def connector_token_valid(settings: Settings, token: str) -> bool:
    token = str(token or "").strip()
    if not token:
        return False
    return any(hmac.compare_digest(token, expected) for expected in connector_tokens(settings))


def docs_password_valid(settings: Settings, password: str) -> bool:
    password = str(password or "")
    if not password:
        return False
    return any(hmac.compare_digest(password, expected) for expected in docs_passwords(settings))


class ConnectorService:
    """Reverse bridge to a user's computer.

    In browser mode the client opens one control WebSocket and the app exposes
    the client's local Chrome over a loopback CDP bridge. In proxy mode the app
    exposes a loopback SOCKS5 bridge and the client opens the destination TCP
    connection for every stream. No inbound port is needed on the user's
    computer.
    """

    def __init__(self, settings: Settings, browser: Any) -> None:
        self.settings = settings
        self.browser = browser
        self._control: WebSocket | None = None
        self._control_send_lock = asyncio.Lock()
        self._control_lock = asyncio.Lock()
        self._server: asyncio.AbstractServer | None = None
        self._proxy_server: asyncio.AbstractServer | None = None
        self._pending: dict[str, dict[str, Any]] = {}
        self._streams: set[WebSocket] = set()
        self._error = ""
        self._activity = ""
        self._mode = ""

    @property
    def control_connected(self) -> bool:
        return self._control is not None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.settings.connect_enabled),
            "running": bool(self._server is not None or self._proxy_server is not None),
            "control_connected": self.control_connected,
            "port": self.settings.connect_port,
            "mode": self._mode or "browser",
            "proxy_port": self.settings.connect_proxy_port,
            "proxy_running": self._proxy_server is not None,
            "streams": len(self._streams),
            "pending": len(self._pending),
            "error": self._error,
            "activity": self._activity,
        }

    async def close(self) -> None:
        async with self._control_lock:
            await self._shutdown_current()

    async def _start_bridge(self) -> None:
        if not self.settings.connect_enabled:
            raise AppError(
                "connector_disabled",
                "The browser connector is disabled on this deployment.",
                status_code=409,
            )
        if self._server is not None:
            return
        if self.settings.connect_port < 1:
            raise AppError("invalid_connector_port", "The connector port is invalid.", status_code=409)
        try:
            self._server = await asyncio.start_server(
                self._handle_local_connection,
                "127.0.0.1",
                self.settings.connect_port,
            )
        except OSError as exc:
            raise AppError(
                "connector_port_unavailable",
                f"The connector bridge port 127.0.0.1:{self.settings.connect_port} is unavailable: {exc}",
                status_code=409,
            ) from None
        logger.info("Browser connector bridge listening on 127.0.0.1:%s", self.settings.connect_port)

    async def _start_proxy_bridge(self) -> None:
        if not self.settings.connect_enabled:
            raise AppError(
                "connector_disabled",
                "The browser connector is disabled on this deployment.",
                status_code=409,
            )
        if self._proxy_server is not None:
            return
        if self.settings.connect_proxy_port < 1:
            raise AppError(
                "invalid_connector_port", "The connector proxy port is invalid.", status_code=409
            )
        if self.settings.connect_proxy_port == self.settings.connect_port:
            raise AppError(
                "connector_port_conflict",
                "The connector proxy port must differ from the browser bridge port.",
                status_code=409,
            )
        try:
            self._proxy_server = await asyncio.start_server(
                self._handle_proxy_connection,
                "127.0.0.1",
                self.settings.connect_proxy_port,
            )
        except OSError as exc:
            raise AppError(
                "connector_port_unavailable",
                f"The connector proxy port 127.0.0.1:{self.settings.connect_proxy_port} is unavailable: {exc}",
                status_code=409,
            ) from None
        logger.info(
            "Browser connector proxy bridge listening on 127.0.0.1:%s",
            self.settings.connect_proxy_port,
        )

    async def _stop_bridges(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
        proxy_server, self._proxy_server = self._proxy_server, None
        if proxy_server is not None:
            proxy_server.close()
            with contextlib.suppress(Exception):
                await proxy_server.wait_closed()
        pending = list(self._pending.values())
        self._pending.clear()
        for entry in pending:
            future = entry.get("future")
            if future is not None and not future.done():
                with contextlib.suppress(Exception):
                    future.set_result(False)
            writer = entry.get("writer")
            if writer is not None:
                with contextlib.suppress(Exception):
                    writer.close()
        streams = list(self._streams)
        self._streams.clear()
        for websocket in streams:
            with contextlib.suppress(Exception):
                await websocket.close(code=1011, reason="The browser connector disconnected")

    async def _shutdown_current(self) -> None:
        control, self._control = self._control, None
        if control is not None:
            with contextlib.suppress(Exception):
                await control.close(code=4409, reason="A newer connector session replaced this one")
        await self._stop_bridges()
        self._mode = ""

    async def connect_control(
        self, websocket: WebSocket, *, activate: bool = True, mode: str = "browser"
    ) -> None:
        mode = mode if mode in {"browser", "proxy"} else "browser"
        await websocket.accept()
        try:
            async with self._control_lock:
                previous_mode = self._mode
                await self._shutdown_current()
                if previous_mode == "proxy" and mode != "proxy":
                    with contextlib.suppress(Exception):
                        await self.browser.clear_proxy()
                self._error = ""
                self._activity = "starting"
                if mode == "proxy":
                    await self._start_proxy_bridge()
                else:
                    await self._start_bridge()
                self._mode = mode
                self._control = websocket
                self._activity = "connected"
                if mode == "proxy":
                    await self._send_control(
                        {
                            "type": "hello",
                            "app": "Playwright Desktop",
                            "mode": "proxy",
                            "proxy_port": self.settings.connect_proxy_port,
                        }
                    )
                    await self._activate_proxy_connector()
                else:
                    await self._send_control(
                        {
                            "type": "hello",
                            "app": "Playwright Desktop",
                            "bridge_port": self.settings.connect_port,
                            "mode": "reverse-cdp",
                        }
                    )
                    if activate:
                        await self._activate_connected_browser()
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                if message.get("type") == "websocket.receive":
                    text = message.get("text")
                    if text:
                        with contextlib.suppress(Exception):
                            payload = json.loads(text)
                            kind = payload.get("type")
                            if kind == "ping":
                                await self._send_control({"type": "pong"})
                            elif kind == "stream_error":
                                self._fail_stream(str(payload.get("id") or ""))
        except WebSocketDisconnect:
            pass
        except AppError as exc:
            with contextlib.suppress(Exception):
                await websocket.send_text(
                    json.dumps({"type": "error", "code": exc.code, "message": exc.message})
                )
            with contextlib.suppress(Exception):
                await websocket.close(code=1011, reason=exc.code[:120])
        except Exception:
            logger.warning("Browser connector control connection failed", exc_info=True)
            with contextlib.suppress(Exception):
                await websocket.close(code=1011, reason="Connector failure")
        finally:
            async with self._control_lock:
                if self._control is websocket:
                    was_proxy = self._mode == "proxy"
                    self._control = None
                    self._mode = ""
                    self._activity = "disconnected"
                    await self._stop_bridges()
                    if was_proxy:
                        # Serialize this with a fast reconnect: the next control
                        # connection waits here, then applies its own mode.
                        with contextlib.suppress(Exception):
                            await self.browser.clear_proxy()

    async def _activate_proxy_connector(self) -> None:
        proxy_url = f"socks5://127.0.0.1:{self.settings.connect_proxy_port}"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(20.0, self.settings.browser_start_timeout_seconds + 15.0)
        waiting_notice = False
        while True:
            try:
                await self.browser.activate_proxy(proxy_url)
                break
            except AppError as exc:
                active_tasks = bool(getattr(self.browser, "active_agent_tasks", ()))
                # A service restart starts BROWSER_AUTOSTART at the same time the
                # outbound connector reconnects.  Wait for that short browser
                # start/switch to finish instead of giving up and leaving the
                # managed browser on the wrong network.
                if (
                    exc.code in {"task_busy", "browser_busy"}
                    and not active_tasks
                    and loop.time() < deadline
                ):
                    if not waiting_notice:
                        waiting_notice = True
                        with contextlib.suppress(Exception):
                            await self._send_control(
                                {
                                    "type": "notice",
                                    "level": "info",
                                    "message": (
                                        "Proxy connected; waiting for the browser to "
                                        "finish starting so it can restart through your network."
                                    ),
                                }
                            )
                    await asyncio.sleep(0.5)
                    continue
                self._error = exc.message
                await self._send_control(
                    {
                        "type": "notice",
                        "level": "warning",
                        "message": (
                            "The proxy connector is connected, but the app could not route "
                            f"its managed browser through it: {exc.message}"
                        ),
                    }
                )
                return
            except Exception as exc:
                self._error = str(exc)
                logger.warning("Could not activate the browser proxy connector", exc_info=True)
                await self._send_control(
                    {
                        "type": "notice",
                        "level": "warning",
                        "message": (
                            "The proxy connector is connected, but browser activation "
                            f"failed: {exc}"
                        ),
                    }
                )
                return
        self._error = ""
        await self._send_control(
            {
                "type": "notice",
                "level": "info",
                "message": (
                    "Managed browser traffic now exits through this computer via "
                    f"the SOCKS5 bridge {proxy_url}."
                ),
            }
        )

    async def _activate_connected_browser(self) -> None:
        url = f"http://127.0.0.1:{self.settings.connect_port}"
        try:
            await self.browser.activate_connector(url)
        except AppError as exc:
            self._error = exc.message
            await self._send_control(
                {
                    "type": "notice",
                    "level": "warning",
                    "message": (
                        "The connector is connected, but the app could not switch to it: "
                        f"{exc.message}"
                    ),
                }
            )
            return
        except Exception as exc:
            self._error = str(exc)
            logger.warning("Could not activate the browser connector", exc_info=True)
            await self._send_control(
                {
                    "type": "notice",
                    "level": "warning",
                    "message": f"The connector is connected, but browser activation failed: {exc}",
                }
            )
            return
        self._error = ""
        await self._send_control(
            {
                "type": "notice",
                "level": "info",
                "message": (
                    f"App browser connection switched to the local browser bridge at {url}."
                ),
            }
        )

    async def _send_control(self, payload: dict[str, Any]) -> None:
        control = self._control
        if control is None:
            raise AppError("connector_not_connected", "No connector is connected.", status_code=409)
        async with self._control_send_lock:
            await control.send_text(json.dumps(payload))

    async def _handle_local_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        control = self._control
        if control is None:
            writer.close()
            return
        if len(self._pending) + len(self._streams) >= self.settings.connect_max_streams:
            with contextlib.suppress(Exception):
                writer.close()
            return
        stream_id = secrets.token_urlsafe(18)
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[stream_id] = {
            "reader": reader,
            "writer": writer,
            "future": future,
            "kind": "cdp",
        }
        try:
            await self._send_control({"type": "open", "id": stream_id})
        except Exception:
            self._pending.pop(stream_id, None)
            if not future.done():
                future.set_result(False)
            with contextlib.suppress(Exception):
                writer.close()
            return
        try:
            accepted = await asyncio.wait_for(future, timeout=15.0)
        except asyncio.TimeoutError:
            accepted = False
        if not accepted:
            self._pending.pop(stream_id, None)
            with contextlib.suppress(Exception):
                writer.close()

    def _fail_stream(self, stream_id: str) -> None:
        entry = self._pending.get(stream_id)
        if entry is None:
            return
        future = entry.get("future")
        if future is not None and not future.done():
            future.set_result(False)

    async def _handle_proxy_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        control = self._control
        if control is None:
            with contextlib.suppress(Exception):
                writer.close()
            return
        if len(self._pending) + len(self._streams) >= self.settings.connect_max_streams:
            with contextlib.suppress(Exception):
                writer.close()
            return
        try:
            target = await asyncio.wait_for(handshake(reader, writer), timeout=15.0)
        except Exception:
            with contextlib.suppress(Exception):
                writer.close()
            return
        stream_id = secrets.token_urlsafe(18)
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[stream_id] = {
            "reader": reader,
            "writer": writer,
            "future": future,
            "kind": "proxy",
        }
        try:
            await self._send_control(
                {
                    "type": "open",
                    "id": stream_id,
                    "target": {"host": target.host, "port": target.port},
                }
            )
        except Exception:
            self._pending.pop(stream_id, None)
            if not future.done():
                future.set_result(False)
            with contextlib.suppress(Exception):
                writer.write(failure_reply(0x01))
                await writer.drain()
            with contextlib.suppress(Exception):
                writer.close()
            return
        try:
            accepted = await asyncio.wait_for(future, timeout=15.0)
        except asyncio.TimeoutError:
            accepted = False
        if not accepted:
            self._pending.pop(stream_id, None)
            with contextlib.suppress(Exception):
                writer.write(failure_reply(0x01))
                await writer.drain()
            with contextlib.suppress(Exception):
                writer.close()

    async def serve_stream(self, websocket: WebSocket, stream_id: str) -> None:
        await websocket.accept()
        entry = self._pending.pop(stream_id, None)
        if entry is None:
            await websocket.close(code=4404, reason="Unknown connector stream")
            return
        future: asyncio.Future[bool] = entry["future"]
        kind = str(entry.get("kind") or "cdp")
        writer: asyncio.StreamWriter = entry["writer"]
        reader: asyncio.StreamReader = entry["reader"]
        self._streams.add(websocket)
        if kind == "proxy":
            try:
                writer.write(success_reply())
                await writer.drain()
            except Exception:
                if not future.done():
                    future.set_result(False)
                self._streams.discard(websocket)
                with contextlib.suppress(Exception):
                    writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
                with contextlib.suppress(Exception):
                    await websocket.close()
                return
        if not future.done():
            future.set_result(True)
        try:
            await self._pipe_stream(reader, writer, websocket)
        finally:
            self._streams.discard(websocket)
            with contextlib.suppress(Exception):
                writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            with contextlib.suppress(Exception):
                if websocket.client_state.name != "DISCONNECTED":
                    await websocket.close()

    async def _pipe_stream(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        websocket: WebSocket,
    ) -> None:
        async def tcp_to_ws() -> None:
            while True:
                data = await reader.read(65_536)
                if not data:
                    return
                await websocket.send_bytes(data)

        async def ws_to_tcp() -> None:
            while True:
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    return
                data = message.get("bytes")
                if data:
                    writer.write(data)
                    await writer.drain()

        tasks = {
            asyncio.create_task(tcp_to_ws()),
            asyncio.create_task(ws_to_tcp()),
        }
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    task.result()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
