"""Framed messages between the worker, the decoder service and the decoder process (ADR 0022).

A frame is a 1-byte type, a 4-byte big-endian length and the payload. Request: ``R`` (JSON: file
kind and limits) then ``D`` (file bytes). Response: per page ``M`` (JSON metadata) then ``I`` (PNG
bytes), and finally ``E`` (JSON: ``{"pages": n}`` or ``{"reason": "<code>"}``). Payloads never
contain error text from libraries, only code-defined reasons.
"""

from __future__ import annotations

import json
import struct
from collections.abc import Iterator
from typing import Any, Final, Protocol

from ocricr.ingestion.decoding import DecodedPage, DecodeRejected
from ocricr.ingestion.limits import IntakeLimits
from ocricr.ingestion.sniff import FileKind

_HEADER: Final = struct.Struct(">cI")
MAX_FRAME: Final = 1024 * 1024 * 1024
"""No frame may exceed 1 GiB (the hard cap on files is 500 MB; a page PNG is far smaller)."""


class ProtocolError(Exception):
    pass


class Reader(Protocol):
    def read(self, size: int = ..., /) -> bytes: ...


class Writer(Protocol):
    def write(self, data: bytes, /) -> int: ...

    def flush(self) -> None: ...


def write_frame(out: Writer, kind: bytes, payload: bytes) -> None:
    out.write(_HEADER.pack(kind, len(payload)))
    out.write(payload)


def read_frame(stream: Reader) -> tuple[bytes, bytes] | None:
    """The next frame, or None at a clean end of stream."""
    header = _read_exact(stream, _HEADER.size, allow_eof=True)
    if header is None:
        return None
    kind, length = _HEADER.unpack(header)
    if length > MAX_FRAME:
        raise ProtocolError("frame too large")
    payload = _read_exact(stream, length, allow_eof=False)
    if payload is None:  # unreachable: allow_eof=False raises instead
        raise ProtocolError("stream ended inside a frame")
    return kind, payload


def _read_exact(stream: Reader, size: int, *, allow_eof: bool) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            if allow_eof and remaining == size:
                return None
            raise ProtocolError("stream ended inside a frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def expect(stream: Reader, kind: bytes) -> bytes:
    frame = read_frame(stream)
    if frame is None or frame[0] != kind:
        raise ProtocolError("unexpected frame")
    return frame[1]


def write_request(out: Writer, data: bytes, kind: FileKind, limits: IntakeLimits) -> None:
    write_frame(out, b"R", json.dumps({"kind": kind.value, "limits": limits.as_dict()}).encode())
    write_frame(out, b"D", data)
    out.flush()


def read_request(stream: Reader) -> tuple[FileKind, IntakeLimits]:
    request: dict[str, Any] = json.loads(expect(stream, b"R"))
    return FileKind(request["kind"]), IntakeLimits.from_dict(request["limits"])


def write_page(out: Writer, page: DecodedPage) -> None:
    meta = {
        "source_index": page.source_index,
        "width": page.width,
        "height": page.height,
        "mode": page.mode,
        "source_bits": page.source_bits,
        "dpi_x": page.dpi_x,
        "dpi_y": page.dpi_y,
    }
    write_frame(out, b"M", json.dumps(meta).encode())
    write_frame(out, b"I", page.png)
    out.flush()


def write_end(out: Writer, *, pages: int | None = None, reason: str | None = None) -> None:
    body = {"pages": pages} if reason is None else {"reason": reason}
    write_frame(out, b"E", json.dumps(body).encode())
    out.flush()


def iter_response(stream: Reader) -> Iterator[DecodedPage]:
    """Yield pages from a response stream; raise ``DecodeRejected`` on a reason; ``ProtocolError``
    if the stream ends early or is malformed."""
    while True:
        frame = read_frame(stream)
        if frame is None:
            raise ProtocolError("response ended without an end frame")
        kind, payload = frame
        if kind == b"E":
            end: dict[str, Any] = json.loads(payload)
            if "reason" in end:
                raise DecodeRejected(str(end["reason"]))
            return
        if kind != b"M":
            raise ProtocolError("unexpected frame")
        meta: dict[str, Any] = json.loads(payload)
        png = expect(stream, b"I")
        yield DecodedPage(
            int(meta["source_index"]),
            int(meta["width"]),
            int(meta["height"]),
            str(meta["mode"]),
            int(meta["source_bits"]),
            meta["dpi_x"],
            meta["dpi_y"],
            png,
        )
