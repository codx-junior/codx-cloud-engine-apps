from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import Settings
from .errors import AppError

logger = logging.getLogger(__name__)

CONNECTION_FILE = "browser-connection.json"
TUNNEL_DIR = "browser-tunnel"
SSH_KEY_FILE = "ssh_key"
KNOWN_HOSTS_FILE = "known_hosts"
DEFAULT_LOCAL_PORT = 9222
DEFAULT_REMOTE_HOST = "127.0.0.1"
DEFAULT_REMOTE_PORT = 9222
MAX_PRIVATE_KEY_BYTES = 64 * 1024
MAX_KNOWN_HOSTS_BYTES = 256 * 1024

_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\[\]-]*$")
_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")


@dataclass(frozen=True)
class SshTunnelConfig:
    host: str
    username: str
    port: int = 22
    local_port: int = DEFAULT_LOCAL_PORT
    remote_host: str = DEFAULT_REMOTE_HOST
    remote_port: int = DEFAULT_REMOTE_PORT


@dataclass(frozen=True)
class BrowserConnection:
    mode: str = "managed"
    cdp_url: str = ""
    ssh: SshTunnelConfig | None = None


def validate_cdp_url(value: str) -> str:
    url = (value or "").strip()
    if not url:
        raise AppError("invalid_cdp_url", "Provide a CDP endpoint URL.", status_code=422)
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise AppError("invalid_cdp_url", f"The CDP endpoint URL is invalid: {exc}", status_code=422) from None
    if parsed.scheme not in {"http", "https", "ws", "wss"} or not parsed.hostname:
        raise AppError(
            "invalid_cdp_url",
            "The CDP endpoint must be an absolute http(s) or ws(s) URL.",
            status_code=422,
        )
    if parsed.username or parsed.password:
        raise AppError(
            "invalid_cdp_url",
            "The CDP endpoint URL must not contain credentials.",
            status_code=422,
        )
    return url


def _validate_host(value: str, field: str) -> str:
    host = (value or "").strip()
    if not host or not _HOST_RE.fullmatch(host):
        raise AppError(
            "invalid_browser_connection",
            f"{field} must be a hostname or IP address without spaces or options.",
            status_code=422,
        )
    return host


def _validate_port(value: int, field: str) -> int:
    if not isinstance(value, int) or not 1 <= value <= 65_535:
        raise AppError(
            "invalid_browser_connection",
            f"{field} must be a TCP port between 1 and 65535.",
            status_code=422,
        )
    return value


def validate_ssh_tunnel(ssh: SshTunnelConfig) -> SshTunnelConfig:
    host = _validate_host(ssh.host, "ssh_tunnel.host")
    username = (ssh.username or "").strip()
    if not username or not _USER_RE.fullmatch(username):
        raise AppError(
            "invalid_browser_connection",
            "ssh_tunnel.username must be a plain SSH user name.",
            status_code=422,
        )
    port = _validate_port(ssh.port, "ssh_tunnel.port")
    local_port = _validate_port(ssh.local_port, "ssh_tunnel.local_port")
    if local_port < 1024:
        raise AppError(
            "invalid_browser_connection",
            "ssh_tunnel.local_port must be 1024 or higher.",
            status_code=422,
        )
    remote_host = _validate_host(ssh.remote_host, "ssh_tunnel.remote_host")
    remote_port = _validate_port(ssh.remote_port, "ssh_tunnel.remote_port")
    return SshTunnelConfig(
        host=host,
        username=username,
        port=port,
        local_port=local_port,
        remote_host=remote_host,
        remote_port=remote_port,
    )


def validate_connection(connection: BrowserConnection) -> BrowserConnection:
    mode = (connection.mode or "").strip().lower()
    if mode not in {"managed", "external"}:
        raise AppError(
            "invalid_browser_connection",
            "Connection mode must be 'managed' or 'external'.",
            status_code=422,
        )
    if mode == "managed":
        if connection.ssh is not None:
            raise AppError(
                "invalid_browser_connection",
                "An SSH tunnel requires connection mode 'external'.",
                status_code=422,
            )
        return BrowserConnection(mode="managed", cdp_url=validate_cdp_url(connection.cdp_url) if connection.cdp_url else "")
    cdp_url = validate_cdp_url(connection.cdp_url) if (connection.cdp_url or "").strip() else ""
    ssh = validate_ssh_tunnel(connection.ssh) if connection.ssh is not None else None
    if not cdp_url and ssh is None:
        raise AppError(
            "invalid_browser_connection",
            "An external browser needs a CDP URL or an SSH tunnel.",
            status_code=422,
        )
    return BrowserConnection(mode="external", cdp_url=cdp_url, ssh=ssh)


def effective_cdp_url(connection: BrowserConnection) -> str:
    if connection.mode != "external":
        return ""
    if connection.ssh is not None:
        return f"http://127.0.0.1:{connection.ssh.local_port}"
    return connection.cdp_url


def connection_file(settings: Settings) -> Path:
    return settings.data_dir / CONNECTION_FILE


def tunnel_dir(settings: Settings) -> Path:
    return settings.data_dir / TUNNEL_DIR


def ssh_key_file(settings: Settings) -> Path:
    return tunnel_dir(settings) / SSH_KEY_FILE


def known_hosts_file(settings: Settings) -> Path:
    return tunnel_dir(settings) / KNOWN_HOSTS_FILE


def has_private_key(settings: Settings) -> bool:
    try:
        return ssh_key_file(settings).is_file() and ssh_key_file(settings).stat().st_size > 0
    except OSError:
        return False


def has_known_hosts(settings: Settings) -> bool:
    try:
        return known_hosts_file(settings).is_file() and known_hosts_file(settings).stat().st_size > 0
    except OSError:
        return False


def ssh_available() -> bool:
    return shutil.which("ssh") is not None


def _connection_from_dict(data: Any) -> BrowserConnection:
    if not isinstance(data, dict):
        raise ValueError("connection configuration must be an object")
    ssh_data = data.get("ssh")
    ssh = None
    if isinstance(ssh_data, dict):
        ssh = SshTunnelConfig(
            host=str(ssh_data.get("host") or ""),
            username=str(ssh_data.get("username") or ""),
            port=int(ssh_data.get("port") or 22),
            local_port=int(ssh_data.get("local_port") or DEFAULT_LOCAL_PORT),
            remote_host=str(ssh_data.get("remote_host") or DEFAULT_REMOTE_HOST),
            remote_port=int(ssh_data.get("remote_port") or DEFAULT_REMOTE_PORT),
        )
    connection = BrowserConnection(
        mode=str(data.get("mode") or "managed"),
        cdp_url=str(data.get("cdp_url") or ""),
        ssh=ssh,
    )
    return validate_connection(connection)


def load_browser_connection(settings: Settings) -> BrowserConnection:
    path = connection_file(settings)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return _connection_from_dict(data)
        except Exception:
            logger.warning(
                "The saved browser connection is invalid; falling back to a managed browser.",
                exc_info=True,
            )
            return BrowserConnection()
    configured = (settings.browser_cdp_url or "").strip()
    if configured:
        try:
            return validate_connection(BrowserConnection(mode="external", cdp_url=configured))
        except AppError:
            logger.warning("BROWSER_CDP_URL is not a valid CDP endpoint; ignoring it.")
    return BrowserConnection()


def _write_private(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.parent.chmod(0o700)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(content)
    with contextlib.suppress(OSError):
        temporary.chmod(0o600)
    temporary.replace(path)


def save_browser_connection(
    settings: Settings,
    connection: BrowserConnection,
    *,
    private_key: str | None = None,
    known_hosts: str | None = None,
) -> BrowserConnection:
    """Persist a connection and its write-only SSH material.

    Private keys and known_hosts blocks are never written into the JSON file
    and are never returned by the API. An omitted key or known_hosts value
    keeps the currently saved file, so editing the host does not require
    sending the secret again.
    """

    validated = validate_connection(connection)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    directory = tunnel_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        directory.chmod(0o700)

    if validated.ssh is not None:
        key_path = ssh_key_file(settings)
        if private_key is not None and private_key.strip():
            content = private_key.encode("utf-8")
            if len(content) > MAX_PRIVATE_KEY_BYTES or b"PRIVATE KEY" not in content:
                raise AppError(
                    "invalid_ssh_key",
                    "Paste an unencrypted OpenSSH or PEM private key (it must contain a PRIVATE KEY block).",
                    status_code=422,
                )
            _write_private(key_path, content)
        elif not has_private_key(settings):
            raise AppError(
                "ssh_key_required",
                "Provide an SSH private key for the tunnel. The app uses key-based authentication only.",
                status_code=422,
            )
        if known_hosts is not None:
            if known_hosts.strip():
                content = known_hosts.encode("utf-8")
                if len(content) > MAX_KNOWN_HOSTS_BYTES:
                    raise AppError(
                        "invalid_known_hosts",
                        "The supplied SSH known_hosts block is too large.",
                        status_code=422,
                    )
                _write_private(known_hosts_file(settings), content)
            else:
                with contextlib.suppress(OSError):
                    known_hosts_file(settings).unlink()
    else:
        for path in (ssh_key_file(settings), known_hosts_file(settings)):
            with contextlib.suppress(OSError):
                path.unlink()
        with contextlib.suppress(OSError):
            directory.rmdir()

    payload = {
        "mode": validated.mode,
        "cdp_url": validated.cdp_url,
        "ssh": (
            {
                "host": validated.ssh.host,
                "username": validated.ssh.username,
                "port": validated.ssh.port,
                "local_port": validated.ssh.local_port,
                "remote_host": validated.ssh.remote_host,
                "remote_port": validated.ssh.remote_port,
            }
            if validated.ssh is not None
            else None
        ),
    }
    _write_private(
        connection_file(settings),
        (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    return validated


def ssh_tunnel_command(settings: Settings, ssh: SshTunnelConfig) -> list[str]:
    binary = shutil.which("ssh")
    if not binary:
        raise AppError(
            "ssh_unavailable",
            "The OpenSSH client is not installed on the Playwright Desktop server.",
            status_code=409,
        )
    key_path = ssh_key_file(settings)
    if not has_private_key(settings):
        raise AppError(
            "ssh_key_missing",
            "The SSH tunnel has no saved private key.",
            status_code=409,
        )
    remote_host = ssh.remote_host
    if ":" in remote_host and not remote_host.startswith("["):
        remote_host = f"[{remote_host}]"
    target_host = ssh.host
    if ":" in target_host and not target_host.startswith("["):
        target_host = f"[{target_host}]"
    pinned = has_known_hosts(settings)
    return [
        binary,
        "-F",
        "/dev/null",
        "-N",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ForwardX11=no",
        "-o",
        "PermitLocalCommand=no",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        f"UserKnownHostsFile={known_hosts_file(settings)}",
        "-o",
        f"StrictHostKeyChecking={'yes' if pinned else 'accept-new'}",
        "-i",
        str(key_path),
        "-L",
        f"127.0.0.1:{ssh.local_port}:{remote_host}:{ssh.remote_port}",
        "-p",
        str(ssh.port),
        f"{ssh.username}@{target_host}",
    ]


def connection_view(
    settings: Settings,
    connection: BrowserConnection,
    *,
    tunnel: "SshTunnel | None" = None,
    browser_running: bool = False,
) -> dict[str, Any]:
    ssh = connection.ssh
    return {
        "mode": connection.mode,
        "external": connection.mode == "external",
        "cdp_url": connection.cdp_url,
        "effective_cdp_url": effective_cdp_url(connection),
        "browser_running": browser_running,
        "ssh_available": ssh_available(),
        "ssh_tunnel": (
            {
                "configured": True,
                "running": bool(tunnel and tunnel.alive),
                "host": ssh.host,
                "port": ssh.port,
                "username": ssh.username,
                "local_port": ssh.local_port,
                "local_url": f"http://127.0.0.1:{ssh.local_port}",
                "remote_host": ssh.remote_host,
                "remote_port": ssh.remote_port,
                "has_private_key": has_private_key(settings),
                "host_key_verification": "pinned" if has_known_hosts(settings) else "first_use",
                "error": tunnel.error if tunnel else "",
            }
            if ssh is not None
            else None
        ),
    }


def snapshot_connection_files(settings: Settings) -> dict[str, bytes | None]:
    paths = {
        "connection": connection_file(settings),
        "key": ssh_key_file(settings),
        "known_hosts": known_hosts_file(settings),
    }
    snapshot: dict[str, bytes | None] = {}
    for name, path in paths.items():
        try:
            snapshot[name] = path.read_bytes()
        except OSError:
            snapshot[name] = None
    return snapshot


def restore_connection_files(settings: Settings, snapshot: dict[str, bytes | None]) -> None:
    paths = {
        "connection": connection_file(settings),
        "key": ssh_key_file(settings),
        "known_hosts": known_hosts_file(settings),
    }
    for name, path in paths.items():
        content = snapshot.get(name)
        if content is None:
            with contextlib.suppress(OSError):
                path.unlink()
        else:
            _write_private(path, content)
    with contextlib.suppress(OSError):
        if not any(path.exists() for path in paths.values()):
            tunnel_dir(settings).rmdir()


class SshTunnel:
    """A local SSH port-forward from the app host to the user's CDP endpoint."""

    def __init__(self, settings: Settings, ssh: SshTunnelConfig) -> None:
        self.settings = settings
        self.ssh = ssh
        self._process: Any = None
        self._stderr = ""
        self._stderr_task: asyncio.Task[Any] | None = None
        self._wait_task: asyncio.Task[Any] | None = None
        self._stopping = False
        self.error = ""

    @property
    def alive(self) -> bool:
        process = self._process
        return bool(process is not None and process.returncode is None)

    async def start(self, *, timeout_seconds: float = 30.0) -> None:
        if self.alive:
            return
        await self.stop()
        self._stopping = False
        self.error = ""
        self._stderr = ""
        command = ssh_tunnel_command(self.settings, self.ssh)
        self._process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        self._stderr_task = asyncio.create_task(
            self._drain_stderr(), name=f"ssh-tunnel-stderr-{self.ssh.local_port}"
        )
        self._wait_task = asyncio.create_task(
            self._watch_exit(), name=f"ssh-tunnel-exit-{self.ssh.local_port}"
        )
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while asyncio.get_running_loop().time() < deadline:
            if not self.alive:
                await self._wait_tasks()
                raise AppError(
                    "ssh_tunnel_failed",
                    f"The SSH tunnel to {self.ssh.host} exited before it became ready: "
                    f"{self.error or 'no error output'}",
                    status_code=502,
                )
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", self.ssh.local_port),
                    timeout=1.0,
                )
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(0.15)
                continue
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            return
        await self.stop()
        raise AppError(
            "ssh_tunnel_timeout",
            f"The SSH tunnel to {self.ssh.host}:{self.ssh.port} did not become ready in "
            f"{timeout_seconds:g} seconds.",
            status_code=504,
        )

    async def _drain_stderr(self) -> None:
        process = self._process
        stream = getattr(process, "stderr", None)
        if stream is None:
            return
        try:
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    return
                self._stderr = (self._stderr + chunk.decode("utf-8", errors="replace"))[-4_000:]
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("could not read SSH tunnel stderr", exc_info=True)

    async def _watch_exit(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            code = await process.wait()
        except asyncio.CancelledError:
            raise
        if not self._stopping:
            detail = " ".join(self._stderr.split())
            self.error = (
                f"The SSH tunnel exited with code {code}"
                + (f": {detail}" if detail else ".")
            )

    async def _wait_tasks(self) -> None:
        for task in (self._wait_task, self._stderr_task):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await asyncio.wait_for(asyncio.shield(task), timeout=1.0)

    async def stop(self) -> None:
        self._stopping = True
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                process.kill()
                with contextlib.suppress(Exception):
                    await process.wait()
        tasks = [task for task in (self._wait_task, self._stderr_task) if task is not None]
        self._wait_task = None
        self._stderr_task = None
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
