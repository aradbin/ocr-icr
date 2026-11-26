"""Run the decoder in a fresh, limited child process per file (ADR 0022, threat T02).

The child gets an empty environment, isolated Python (``-I``), its own session, no inherited file
descriptors except stdin and stdout, and sets its own resource limits before reading the file. The
parent enforces wall-clock time per page and kills the child's whole process group on timeout.
"""

from __future__ import annotations

import contextlib
import os
import queue
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from typing import Final, Protocol

from ocricr.ingestion.decoding import DecodedPage, DecodeRejected
from ocricr.ingestion.limits import IntakeLimits
from ocricr.ingestion.protocol import ProtocolError, Reader, iter_response, write_request
from ocricr.ingestion.sniff import FileKind

_CHILD: Final = [sys.executable, "-I", "-m", "ocricr.ingestion.decoder_child"]
_STARTUP_SECONDS: Final = 30.0
"""Extra time for the child to import its libraries."""


class Decoder(Protocol):
    def decode(self, data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
        """Pages of the file; raises ``DecodeRejected`` with a reason if it can't be decoded."""
        ...


class _Reader(threading.Thread):
    """Moves decoded pages from the child's stdout into a queue, so the parent can time out."""

    def __init__(self, stream: Reader) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self.items: queue.Queue[DecodedPage | BaseException | None] = queue.Queue()

    def run(self) -> None:
        try:
            for page in iter_response(self._stream):
                self.items.put(page)
            self.items.put(None)
        except BaseException as exc:  # noqa: BLE001 - handed to the parent thread
            self.items.put(exc)


class SandboxDecoder:
    """Decodes in a child process of this one. Used inside the decoder service container."""

    def __init__(self, *, startup_seconds: float = _STARTUP_SECONDS) -> None:
        self._startup = startup_seconds

    def decode(self, data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
        if len(data) > limits.max_file_bytes:
            raise DecodeRejected("file_too_large")
        child = subprocess.Popen(  # noqa: S603 - fixed command, our own interpreter
            _CHILD,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={},
            start_new_session=True,
            close_fds=True,
        )
        if child.stdin is None or child.stdout is None:  # pipes were requested above
            raise DecodeRejected("decode_failed")
        try:
            try:
                write_request(child.stdin, data, kind, limits)
                child.stdin.close()
            except BrokenPipeError:
                pass  # the child ended early; its exit is reported below
            reader = _Reader(child.stdout)
            reader.start()
            timeout = self._startup + limits.page_seconds
            while True:
                try:
                    item = reader.items.get(timeout=timeout)
                except queue.Empty:
                    raise DecodeRejected("decode_timeout") from None
                if item is None:
                    return
                if isinstance(item, DecodeRejected):
                    raise item
                if isinstance(item, ProtocolError):
                    raise DecodeRejected(self._exit_reason(child)) from None
                if isinstance(item, BaseException):
                    raise DecodeRejected("decode_failed") from None
                yield item
                timeout = limits.page_seconds
        finally:
            self._kill(child)

    @staticmethod
    def _exit_reason(child: subprocess.Popen[bytes]) -> str:
        try:
            code = child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            return "decode_failed"
        if code in (-signal.SIGXCPU, -signal.SIGKILL):
            return "decode_timeout"
        return "decode_failed"

    @staticmethod
    def _kill(child: subprocess.Popen[bytes]) -> None:
        if child.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
        child.wait()
        for stream in (child.stdin, child.stdout):
            if stream is not None and not stream.closed:
                stream.close()
