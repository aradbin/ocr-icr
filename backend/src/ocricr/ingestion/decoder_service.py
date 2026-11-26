"""The decoder service and its client (ADR 0022, threat T02).

The service runs in its own container: no network, no credentials, read-only filesystem,
non-root, all capabilities dropped. It listens on a Unix socket in a volume shared with the workers,
and decodes each request in a fresh limited child process (``SandboxDecoder``). Workers use
``SocketDecoder``.

``python -m ocricr.ingestion.decoder_service <socket path>`` starts the service.
"""

from __future__ import annotations

import contextlib
import os
import socket
import socketserver
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.ingestion.decoding import DecodedPage, DecodeRejected
from ocricr.ingestion.limits import HARD_CAPS, IntakeLimits
from ocricr.ingestion.protocol import (
    ProtocolError,
    expect,
    iter_response,
    read_request,
    write_end,
    write_page,
    write_request,
)
from ocricr.ingestion.sandbox import SandboxDecoder
from ocricr.ingestion.sniff import FileKind

log = get_logger(__name__)
_MARGIN: Final = 30.0


class _Handler(socketserver.StreamRequestHandler):
    server: DecoderServer

    def handle(self) -> None:
        try:
            kind, limits = read_request(self.rfile)
            limits.within(HARD_CAPS)
            data = expect(self.rfile, b"D")
        except Exception:  # noqa: BLE001 - malformed request: answer with a reason, never a trace
            write_end(self.wfile, reason="decoder_protocol_error")
            return
        with self.server.slots:
            pages = 0
            try:
                for page in self.server.decoder.decode(data, kind, limits):
                    write_page(self.wfile, page)
                    pages += 1
            except DecodeRejected as rejected:
                write_end(self.wfile, reason=rejected.reason)
                log.info("decoder.rejected", kind=kind, reason=SafeStr(rejected.reason))
                return
            except (BrokenPipeError, ConnectionResetError):
                return  # the client went away
        write_end(self.wfile, pages=pages)
        log.info("decoder.decoded", kind=kind, pages=pages)


class DecoderServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, socket_path: Path, *, max_concurrent: int = 2) -> None:
        with contextlib.suppress(FileNotFoundError):
            socket_path.unlink()
        super().__init__(str(socket_path), _Handler)
        socket_path.chmod(0o660)  # workers share the decoder's group
        self.decoder = SandboxDecoder()
        self.slots = threading.BoundedSemaphore(max_concurrent)


class SocketDecoder:
    """The worker's side: sends a file to the decoder service and streams the pages back."""

    def __init__(self, socket_path: Path) -> None:
        self._path = socket_path

    def decode(self, data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(limits.page_seconds + _MARGIN)
            try:
                sock.connect(str(self._path))
            except OSError:
                raise DecodeRejected("decoder_unavailable") from None
            with sock.makefile("rwb") as stream:
                try:
                    write_request(stream, data, kind, limits)
                    yield from iter_response(stream)
                except (ProtocolError, OSError):
                    raise DecodeRejected("decoder_unavailable") from None


def main() -> None:
    from ocricr.core.log import configure_logging

    configure_logging(level="INFO", strict=False)
    path = Path(sys.argv[1])
    os.umask(0o007)
    with DecoderServer(path) as server:
        log.info("decoder.started")
        server.serve_forever()


if __name__ == "__main__":
    main()
