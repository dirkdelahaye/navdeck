"""Minimal websocket client for Home Assistant's websocket API (standard library only).

RFC 6455, client side, no extensions. It speaks just enough for HA's API: text/binary
frames, ping/pong, close, fragmented messages. Used by ``assist.py`` (push-to-talk) and by
``bridge.py`` (live entity state via ``subscribe_entities``); the test servers reuse the
frame helpers.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import select
import socket
import ssl
import struct
import threading
import urllib.parse
from typing import Any

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 8, 9, 10
MAX_MESSAGE = 16 << 20



class WSError(Exception):
    pass


def encode_frame(opcode: int, payload: bytes, *, mask: bool = True) -> bytes:
    """One final frame. Clients must mask (RFC 6455 5.3); servers must not."""
    head = bytearray([0x80 | opcode])
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head.append(mbit | n)
    elif n < 1 << 16:
        head.append(mbit | 126)
        head += struct.pack("!H", n)
    else:
        head.append(mbit | 127)
        head += struct.pack("!Q", n)
    if not mask:
        return bytes(head) + payload
    key = os.urandom(4)
    return bytes(head) + key + _xor(payload, key)


def _xor(data: bytes, key: bytes) -> bytes:
    if not data:
        return b""
    k = (key * (len(data) // 4 + 1))[: len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(len(data), "big")


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


class FrameReader:
    """Buffered frame reader over a socket (shared by the client and the test server)."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.buf = bytearray()

    def _fill(self) -> None:
        data = self.sock.recv(65536)
        if not data:
            raise WSError("connection closed")
        self.buf += data

    def read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def read_until(self, delim: bytes, limit: int = 65536) -> bytes:
        while True:
            i = self.buf.find(delim)
            if i >= 0:
                out = bytes(self.buf[: i + len(delim)])
                del self.buf[: i + len(delim)]
                return out
            if len(self.buf) > limit:
                raise WSError("header too long")
            self._fill()

    def read_frame(self) -> tuple[bool, int, bytes]:
        b0, b1 = self.read_exact(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack("!H", self.read_exact(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self.read_exact(8))[0]
        if n > MAX_MESSAGE:
            raise WSError(f"frame too large ({n} bytes)")
        key = self.read_exact(4) if b1 & 0x80 else b""
        payload = self.read_exact(n)
        if key:
            payload = _xor(payload, key)
        return bool(b0 & 0x80), b0 & 0x0F, payload


class WebSocket:
    def __init__(self, sock: socket.socket, reader: FrameReader | None = None) -> None:
        self.sock = sock
        self.reader = reader or FrameReader(sock)
        self._send_lock = threading.Lock()

    @classmethod
    def connect(cls, url: str, *, timeout: float = 10.0, verify_tls: bool = True) -> "WebSocket":
        u = urllib.parse.urlsplit(url)
        if u.scheme not in ("ws", "wss"):
            raise WSError(f"not a websocket url: {url}")
        host = u.hostname or ""
        port = u.port or (443 if u.scheme == "wss" else 80)
        sock = socket.create_connection((host, port), timeout=timeout)
        try:
            if u.scheme == "wss":
                ctx = ssl.create_default_context()
                if not verify_tls:
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                sock = ctx.wrap_socket(sock, server_hostname=host)
            key = base64.b64encode(os.urandom(16)).decode()
            hostport = u.netloc.rsplit("@", 1)[-1]
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                          "Sec-WebSocket-Version: 13\r\n\r\n").encode())
            ws = cls(sock)
            head = ws.reader.read_until(b"\r\n\r\n").decode("latin-1")
            lines = head.split("\r\n")
            if " 101 " not in lines[0] + " ":
                raise WSError(f"handshake refused: {lines[0]}")
            hdrs = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:] if ln)}
            if hdrs.get("sec-websocket-accept") != accept_key(key):
                raise WSError("bad Sec-WebSocket-Accept")
            return ws
        except BaseException:
            sock.close()
            raise

    def send(self, opcode: int, payload: bytes) -> None:
        with self._send_lock:
            self.sock.sendall(encode_frame(opcode, payload))

    def send_json(self, obj: Any) -> None:
        self.send(OP_TEXT, json.dumps(obj).encode("utf-8"))

    def readable(self, timeout: float) -> bool:
        if self.reader.buf:
            return True
        if isinstance(self.sock, ssl.SSLSocket) and self.sock.pending():
            return True
        r, _, _ = select.select([self.sock], [], [], timeout)
        return bool(r)

    def recv(self) -> tuple[int, bytes]:
        """Next complete data message (text/binary). Answers pings; raises on close."""
        parts: list[bytes] = []
        first_op = None
        while True:
            fin, op, payload = self.reader.read_frame()
            if op == OP_PING:
                self.send(OP_PONG, payload)
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                try:
                    self.send(OP_CLOSE, payload[:2])
                except OSError:
                    pass
                raise WSError("closed by server")
            if op != OP_CONT:
                first_op = op
            parts.append(payload)
            if fin:
                return first_op if first_op is not None else OP_TEXT, b"".join(parts)

    def recv_json(self) -> Any:
        while True:
            op, payload = self.recv()
            if op == OP_TEXT:
                return json.loads(payload)

    def close(self) -> None:
        try:
            self.send(OP_CLOSE, struct.pack("!H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def ws_url(ha_url: str) -> str:
    u = urllib.parse.urlsplit(ha_url.rstrip("/"))
    scheme = "wss" if u.scheme == "https" else "ws"
    return urllib.parse.urlunsplit((scheme, u.netloc, u.path + "/api/websocket", "", ""))


class HAAuthInvalid(WSError):
    """Home Assistant refused the token (``auth_invalid``)."""


def ha_authenticate(ws: WebSocket, token: str) -> dict:
    """Do HA's auth handshake. Raises ``HAAuthInvalid`` on a rejected token. The token is
    only ever sent, never logged or put in an exception message."""
    hello = ws.recv_json()
    if hello.get("type") != "auth_required":
        raise WSError(f"unexpected greeting {hello.get('type')!r}")
    ws.send_json({"type": "auth", "access_token": token})
    auth = ws.recv_json()
    if auth.get("type") == "auth_invalid":
        raise HAAuthInvalid("auth_invalid")
    if auth.get("type") != "auth_ok":
        raise WSError(f"unexpected auth reply {auth.get('type')!r}")
    return auth
