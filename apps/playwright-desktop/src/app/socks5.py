"""Minimal server-side SOCKS5 CONNECT handshake for the reverse proxy bridge."""

from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass


class Socks5Error(Exception):
    """The client did not complete a valid no-authentication CONNECT request."""


@dataclass(frozen=True)
class Socks5Target:
    host: str
    port: int


def _reply(code: int) -> bytes:
    # VER, REP, RSV, ATYP=IPv4, BND.ADDR=0.0.0.0, BND.PORT=0
    return b"\x05" + bytes([code]) + b"\x00\x01" + b"\x00" * 4 + b"\x00\x00"


def success_reply() -> bytes:
    return _reply(0x00)


def failure_reply(code: int = 0x01) -> bytes:
    return _reply(code)


async def handshake(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> Socks5Target:
    """Read the no-auth greeting and CONNECT request, then return its target.

    The greeting is answered here so the client can send its request. The
    success reply is deliberately left to the caller: it must only be sent
    after the reverse tunnel to the target has been established.
    """

    header = await reader.readexactly(2)
    version, method_count = header
    if version != 0x05:
        raise Socks5Error("Unsupported SOCKS version.")
    methods = await reader.readexactly(method_count)
    if 0x00 not in methods:
        writer.write(b"\x05\xff")
        await writer.drain()
        raise Socks5Error("The client did not offer no-authentication SOCKS5.")
    writer.write(b"\x05\x00")
    await writer.drain()

    version, command, reserved, address_type = await reader.readexactly(4)
    if version != 0x05 or reserved != 0x00:
        writer.write(failure_reply(0x01))
        await writer.drain()
        raise Socks5Error("Invalid SOCKS5 request.")
    if command != 0x01:
        writer.write(failure_reply(0x07))
        await writer.drain()
        raise Socks5Error("Only SOCKS5 CONNECT is supported.")

    if address_type == 0x01:
        host = socket.inet_ntoa(await reader.readexactly(4))
    elif address_type == 0x04:
        host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
    elif address_type == 0x03:
        length = (await reader.readexactly(1))[0]
        if length == 0:
            writer.write(failure_reply(0x01))
            await writer.drain()
            raise Socks5Error("Empty SOCKS5 domain name.")
        raw = await reader.readexactly(length)
        try:
            host = raw.decode("ascii")
        except UnicodeDecodeError:
            writer.write(failure_reply(0x01))
            await writer.drain()
            raise Socks5Error("Invalid SOCKS5 domain name.") from None
    else:
        writer.write(failure_reply(0x08))
        await writer.drain()
        raise Socks5Error("Unsupported SOCKS5 address type.")

    port = int.from_bytes(await reader.readexactly(2), "big")
    if not 1 <= port <= 65_535:
        writer.write(failure_reply(0x01))
        await writer.drain()
        raise Socks5Error("Invalid SOCKS5 target port.")
    return Socks5Target(host=host, port=port)
