"""An in-process stand-in for clamd's socket protocol (ADR 0041), for tests without the container.

It flags any upload containing ``MARKER`` (a synthetic test pattern, not malware), as the stack's
``deploy/compose/clamav/ocricr-test.ndb`` does for the real clamd. ``reply`` overrides the answer to
``INSTREAM``; ``mode`` makes it misbehave.
"""

from __future__ import annotations

import contextlib
import socket
import socketserver
import struct
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

MARKER = b"OCRICR-SYNTHETIC-MALWARE-TEST"
SIGNATURE = "Ocricr.Test.Synthetic-1.UNOFFICIAL"
VERSION = "ClamAV 1.5.5/27850/Sat Nov 28 09:12:00 2026"

Mode = Literal["normal", "close", "hang", "garbage", "unterminated"]


class _Handler(socketserver.BaseRequestHandler):
    server: FakeClamd

    def handle(self) -> None:
        sock: socket.socket = self.request
        sock.settimeout(5)
        command = _read_command(sock)
        self.server.commands.append(command)
        mode = self.server.mode
        if mode == "close":
            return
        if mode == "hang":
            self.server.release.wait(10)
            return
        if command == b"zVERSION":
            sock.sendall(self.server.version.encode() + b"\0")
        elif command == b"zPING":
            sock.sendall(b"PONG\0")
        elif command == b"zINSTREAM":
            data = _read_stream(sock, self.server.max_stream)
            self.server.scanned.append(data)
            if data is None:
                sock.sendall(b"INSTREAM size limit exceeded. ERROR\0")
                return
            if mode == "garbage":
                sock.sendall(b"\xff\xfe nonsense\0")
            elif mode == "unterminated":
                sock.sendall(b"stream: OK")
            elif self.server.reply is not None:
                sock.sendall(self.server.reply.encode() + b"\0")
            elif MARKER in data:
                sock.sendall(f"stream: {SIGNATURE} FOUND".encode() + b"\0")
            else:
                sock.sendall(b"stream: OK\0")
        else:
            sock.sendall(b"UNKNOWN COMMAND\0")


def _read_command(sock: socket.socket) -> bytes:
    data = b""
    while not data.endswith(b"\0"):
        part = sock.recv(1)
        if not part:
            break
        data += part
    return data.rstrip(b"\0")


def _read_stream(sock: socket.socket, limit: int) -> bytes | None:
    data = b""
    while True:
        size = struct.unpack(">I", _exact(sock, 4))[0]
        if size == 0:
            return data
        data += _exact(sock, size)
        if len(data) > limit:
            return None


def _exact(sock: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise ConnectionError
        data += part
    return data


class FakeClamd(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: Path) -> None:
        super().__init__(str(path), _Handler)
        self.path = path
        self.mode: Mode = "normal"
        self.reply: str | None = None
        self.version = VERSION
        self.max_stream = 1 << 30
        self.commands: list[bytes] = []
        self.scanned: list[bytes | None] = []
        self.release = threading.Event()


@contextlib.contextmanager
def fake_clamd(directory: Path) -> Iterator[FakeClamd]:
    server = FakeClamd(directory / "clamd.sock")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
