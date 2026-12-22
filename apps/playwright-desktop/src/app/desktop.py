from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal

from .config import Settings
from .errors import AppError

VNC_PASSWORD_RE = re.compile(r"^[A-Za-z0-9]{6,8}$")


def vnc_auth_enabled(settings: Settings) -> bool:
    return not settings.vnc_auth_disabled_file.exists()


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
    return not disabled

