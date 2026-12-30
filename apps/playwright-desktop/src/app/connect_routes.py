from __future__ import annotations

import base64
import binascii
import re
import shlex
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, Response, WebSocket
from fastapi.responses import FileResponse, HTMLResponse

from .connect_page import render_connect_page
from .connector import (
    connector_token,
    connector_token_valid,
    docs_password_valid,
    guide_password,
)
from .desktop import current_vnc_password, vnc_auth_enabled

router = APIRouter()
STATIC_DIR = Path(__file__).resolve().parent / "static"
SCRIPTS_DIR = STATIC_DIR / "scripts"
_HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]+$")


def _public_base(request: Request) -> str:
    configured = str(getattr(request.app.state.settings, "public_url", "") or "").strip()
    if configured:
        return configured.rstrip("/")
    proto = (
        request.headers.get("x-forwarded-proto")
        or request.url.scheme
        or "http"
    ).split(",")[0].strip().lower()
    if proto not in {"http", "https"}:
        proto = request.url.scheme or "http"
    host = (
        request.headers.get("x-forwarded-host")
        or request.headers.get("host")
        or request.url.netloc
    ).strip()
    if not host or not _HOST_RE.fullmatch(host):
        host = request.url.netloc
    return f"{proto}://{host}".rstrip("/")


def _basic_password(request: Request) -> str:
    header = str(request.headers.get("authorization") or "")
    scheme, separator, encoded = header.partition(" ")
    if not separator or scheme.lower() != "basic":
        return ""
    try:
        decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return ""
    _, separator, password = decoded.partition(":")
    return password if separator else ""


def _unauthorized() -> Response:
    return Response(
        status_code=401,
        content="Authentication required.",
        media_type="text/plain",
        headers={
            "WWW-Authenticate": 'Basic realm="Playwright Desktop connection guide", charset="UTF-8"',
            "Cache-Control": "no-store",
        },
    )


def _websocket_token(websocket: WebSocket) -> str:
    header = str(websocket.headers.get("authorization") or "")
    scheme, separator, token = header.partition(" ")
    if separator and scheme.lower() == "bearer":
        return token.strip()
    return str(websocket.headers.get("x-connect-token") or "").strip()


@router.get("/connect", include_in_schema=False)
async def connect_guide(request: Request) -> Response:
    settings = request.app.state.settings
    if not docs_password_valid(settings, _basic_password(request)):
        return _unauthorized()
    token = connector_token(settings)
    return HTMLResponse(
        render_connect_page(
            base_url=_public_base(request),
            api_token=settings.api_token.get_secret_value(),
            connect_token=token,
            connect_password=guide_password(settings),
            vnc_password=current_vnc_password(settings),
            vnc_auth_enabled=vnc_auth_enabled(settings),
            connect_port=settings.connect_port,
            connect_proxy_port=settings.connect_proxy_port,
            connect_enabled=settings.connect_enabled,
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/scripts/connect.py", include_in_schema=False)
async def connect_python_script(request: Request) -> Response:
    if not request.app.state.settings.connect_enabled:
        return Response(status_code=404)
    path = SCRIPTS_DIR / "connect.py"
    return FileResponse(
        path,
        media_type="text/x-python; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


def _script_mode(request: Request) -> str:
    mode = str(request.query_params.get("mode") or "browser").strip().lower()
    return mode if mode in {"browser", "proxy"} else ""


@router.get("/scripts/connect.sh", include_in_schema=False)
async def connect_shell_script(request: Request) -> Response:
    if not request.app.state.settings.connect_enabled:
        return Response(status_code=404)
    mode = _script_mode(request)
    if not mode:
        return Response(status_code=400, content="Unsupported connector mode.")
    template = (SCRIPTS_DIR / "connect.sh").read_text(encoding="utf-8")
    rendered = (
        template.replace("__APP_URL__", shlex.quote(_public_base(request)))
        .replace("__MODE__", mode)
    )
    return Response(
        content=rendered,
        media_type="text/x-shellscript; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/scripts/connect.ps1", include_in_schema=False)
async def connect_powershell_script(request: Request) -> Response:
    if not request.app.state.settings.connect_enabled:
        return Response(status_code=404)
    mode = _script_mode(request)
    if not mode:
        return Response(status_code=400, content="Unsupported connector mode.")
    template = (SCRIPTS_DIR / "connect.ps1").read_text(encoding="utf-8")
    base = "'" + _public_base(request).replace("'", "''") + "'"
    rendered = template.replace("__APP_URL__", base).replace("__MODE__", mode)
    return Response(
        content=rendered,
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@router.websocket("/v1/connect/control")
async def connect_control(websocket: WebSocket) -> None:
    settings = websocket.app.state.settings
    if not connector_token_valid(settings, _websocket_token(websocket)):
        await websocket.close(code=4401, reason="Invalid connector token")
        return
    activate = str(websocket.query_params.get("activate", "1")).strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    mode = str(websocket.query_params.get("mode") or "browser").strip().lower()
    if mode not in {"browser", "proxy"}:
        await websocket.close(code=4400, reason="Invalid connector mode")
        return
    await websocket.app.state.connector.connect_control(
        websocket, activate=activate, mode=mode
    )


@router.websocket("/v1/connect/stream/{stream_id}")
async def connect_stream(websocket: WebSocket, stream_id: str) -> None:
    settings = websocket.app.state.settings
    if not connector_token_valid(settings, _websocket_token(websocket)):
        await websocket.close(code=4401, reason="Invalid connector token")
        return
    await websocket.app.state.connector.serve_stream(websocket, stream_id)
