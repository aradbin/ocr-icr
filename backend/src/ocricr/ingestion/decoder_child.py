"""The decoder process: ``python -I -m ocricr.ingestion.decoder_child`` (ADR 0022).

Reads one request from stdin, applies its resource limits to itself, decodes, writes pages to
stdout and exits. One process per file, so a parser bug can't affect the next file. Libraries are
imported before the limits are set; after that, the process can't open more files, write any file,
grow beyond its memory limit, run past its CPU budget or dump core.
"""

from __future__ import annotations

import resource
import sys

# Import every parser before limiting file descriptors and memory.
import numpy  # noqa: F401
import PIL.Image
import PIL.JpegImagePlugin
import PIL.PngImagePlugin
import PIL.TiffImagePlugin
import pypdfium2  # noqa: F401

from ocricr.ingestion.decoding import DecodeRejected, decode
from ocricr.ingestion.protocol import read_request, write_end, write_page

PIL.Image.init()


def _limit(kind: int, value: int) -> None:
    _, hard = resource.getrlimit(kind)
    target = value if hard == resource.RLIM_INFINITY else min(value, hard)
    resource.setrlimit(kind, (target, target))


def main() -> int:
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    try:
        kind, limits = read_request(stdin)
    except Exception:  # noqa: BLE001 - a malformed request ends the process with a reason
        write_end(stdout, reason="decoder_protocol_error")
        return 2
    _limit(resource.RLIMIT_CORE, 0)
    _limit(resource.RLIMIT_FSIZE, 0)
    _limit(resource.RLIMIT_NOFILE, 16)
    _limit(resource.RLIMIT_AS, limits.memory_bytes)
    _limit(resource.RLIMIT_CPU, int(limits.page_seconds * (limits.max_pages + 1)))
    try:
        frame = stdin.read(5)
        length = int.from_bytes(frame[1:5], "big")
        if frame[:1] != b"D" or length > limits.max_file_bytes:
            write_end(
                stdout, reason="file_too_large" if frame[:1] == b"D" else "decoder_protocol_error"
            )
            return 2
        data = stdin.read(length)
        pages = 0
        for page in decode(data, kind, limits):
            write_page(stdout, page)
            pages += 1
        write_end(stdout, pages=pages)
        return 0
    except DecodeRejected as rejected:
        write_end(stdout, reason=rejected.reason)
        return 1
    except MemoryError:
        write_end(stdout, reason="decoder_memory_exceeded")
        return 1


if __name__ == "__main__":
    sys.exit(main())
