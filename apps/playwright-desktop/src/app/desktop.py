from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
from pathlib import Path

from .config import Settings
from .errors import AppError

VNC_PASSWORD_RE = re.compile(r"^[A-Za-z0-9]{6,8}$")


def vnc_auth_enabled(settings: Settings) -> bool:
    return not settings.vnc_auth_disabled_file.exists()


def _vnc_state_file(settings: Settings) -> Path:
    return settings.data_dir / "vnc-auth-state.json"


def current_vnc_password(settings: Settings) -> str:
    """Return the current VNC password when the app can know it.

    The installer records the initial value in the root-only app environment;
    runtime changes through set_vnc_auth update a mode-0600 state file. The
    password is used by the password-protected connection guide and by the
    authenticated control panel, which builds the noVNC iframe URL with it.
    It is never returned by an unauthenticated route.
    """

    if not vnc_auth_enabled(settings):
        return ""
    try:
        state = json.loads(_vnc_state_file(settings).read_text(encoding="utf-8"))
        password = str(state.get("password") or "")
        if password:
            return password
    except (OSError, ValueError, TypeError):
        pass
    if settings.vnc_password is not None:
        return settings.vnc_password.get_secret_value()
    return ""


def _record_vnc_password(settings: Settings, password: str) -> None:
    path = _vnc_state_file(settings)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps({"password": password}) + "\n",
            encoding="utf-8",
        )
        with contextlib.suppress(OSError):
            temporary.chmod(0o600)
        temporary.replace(path)
        with contextlib.suppress(OSError):
            path.chmod(0o600)
    except OSError:
        # The connection guide simply shows "not available" if this write fails.
        pass


async def set_vnc_auth(
    settings: Settings,
    *,
    password: str | None = None,
    disabled: bool = False,
) -> bool:
    """Apply a VNC authentication change through the root-owned helper."""

    if disabled and password is not None:
        raise AppError(
            "invalid_input",
            "Provide either password or disabled=true, not both.",
            status_code=422,
        )
    if not disabled and (not password or not VNC_PASSWORD_RE.fullmatch(password)):
        raise AppError(
            "invalid_input",
            "VNC password must be 6-8 letters or digits.",
            status_code=422,
        )

    stdin_data = b"disabled\n" if disabled else f"password\n{password}\n".encode()
    try:
        process = await asyncio.create_subprocess_exec(
            "sudo",
            "-n",
            settings.vnc_auth_helper,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
    except Exception as exc:
        raise AppError(
            "vnc_update_failed",
            f"Could not start the VNC authentication helper: {exc}",
            status_code=502,
        ) from None

    try:
        output, _ = await asyncio.wait_for(process.communicate(stdin_data), timeout=30)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=5)
        raise AppError(
            "vnc_update_failed",
            "The VNC authentication helper timed out.",
            status_code=504,
        ) from None
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGKILL)
        raise

    if process.returncode != 0:
        message = (output or b"").decode("utf-8", "replace").strip()
        if len(message) > 1_000:
            message = message[-1_000:]
        raise AppError(
            "vnc_update_failed",
            f"VNC authentication update failed: {message or 'helper returned an error'}",
            status_code=502,
        )
    _record_vnc_password(settings, "" if disabled else str(password or ""))
    return not disabled
