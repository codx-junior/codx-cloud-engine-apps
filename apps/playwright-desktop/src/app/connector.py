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
    """Reverse CDP bridge for a browser running on the user's computer.

    The client opens one control WebSocket to this app. For every CDP TCP
    connection the app makes on its own loopback bridge port, the app asks the
    client (over the control WebSocket) to open one additional outbound stream
    WebSocket. The client connects that stream to its local browser's CDP port.
    No inbound port is needed on the user's computer.
    """

    def __init__(self, settings: Settings, browser: Any) -> None:
        self.settings = settings
        self.browser = browser
        self._control: WebSocket | None = None
        self._control_send_lock = asyncio.Lock()
        self._control_lock = asyncio.Lock()
        self._server: asyncio.AbstractServer | None = None
        self._pending: dict[str, dict[str, Any]] = {}
        self._streams: set[WebSocket] = set()
        self._error = ""
        self._activity = ""

    @property
    def control_connected(self) -> bool:
        return self._control is not None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.settings.connect_enabled),
            "running": bool(self._server is not None),
            "control_connected": self.control_connected,
            "port": self.settings.connect_port,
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

    async def _stop_bridge(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            with contextlib.suppress(Exception):
                await server.wait_closed()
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
        await self._stop_bridge()

    async def connect_control(self, websocket: WebSocket, *, activate: bool = True) -> None:
        await websocket.accept()
        try:
            async with self._control_lock:
                await self._shutdown_current()
                self._error = ""
                self._activity = "starting"
                await self._start_bridge()
                self._control = websocket
                self._activity = "connected"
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
                            if payload.get("type") == "ping":
                                await self._send_control({"type": "pong"})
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
                    self._control = None
                    self._activity = "disconnected"
                    await self._stop_bridge()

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

    async def serve_stream(self, websocket: WebSocket, stream_id: str) -> None:
        await websocket.accept()
        entry = self._pending.pop(stream_id, None)
        if entry is None:
            await websocket.close(code=4404, reason="Unknown connector stream")
            return
        future: asyncio.Future[bool] = entry["future"]
        if not future.done():
            future.set_result(True)
        self._streams.add(websocket)
        writer: asyncio.StreamWriter = entry["writer"]
        reader: asyncio.StreamReader = entry["reader"]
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
