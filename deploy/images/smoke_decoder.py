"""Decode a synthetic page through a running decoder container (ADR 0022, 0033).

uv run python deploy/images/smoke_decoder.py /path/to/decoder.sock

The page is drawn here (synthetic, no real data). Exit status 0 when a PNG decodes to one page and
a corrupt file is refused with a reason; the decoder must stay healthy after the refusal.
"""

from __future__ import annotations

import io
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw

from ocricr.ingestion.api import DecodeRejected, FileKind, IntakeLimits, SocketDecoder


def page() -> bytes:
    image = Image.new("L", (1240, 1754), 255)
    ImageDraw.Draw(image).rectangle((100, 100, 1140, 300), outline=0, width=4)
    out = io.BytesIO()
    image.save(out, format="PNG", dpi=(150, 150))
    return out.getvalue()


def main(socket_path: Path) -> int:
    deadline = time.monotonic() + 30
    while not socket_path.exists():
        if time.monotonic() > deadline:
            sys.stderr.write("decoder socket did not appear\n")
            return 1
        time.sleep(0.2)
    decoder, limits = SocketDecoder(socket_path), IntakeLimits()
    pages = list(decoder.decode(page(), FileKind.PNG, limits))
    if len(pages) != 1 or (pages[0].width, pages[0].height) != (1240, 1754):
        sys.stderr.write("unexpected decode result\n")
        return 1
    try:
        list(decoder.decode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, FileKind.PNG, limits))
    except DecodeRejected as exc:
        refused = str(exc.reason)
    else:
        sys.stderr.write("a corrupt file was accepted\n")
        return 1
    again = list(decoder.decode(page(), FileKind.PNG, limits))
    sys.stdout.write(
        f"decoded 1 page; corrupt file refused ({refused}); still healthy: {len(again)}\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
