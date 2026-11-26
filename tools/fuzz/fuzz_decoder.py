"""Coverage-guided fuzzing of the intake decoder with atheris (ADR 0022, threat T02).

Development and CI only. Runs ``ocricr.ingestion.decoding.decode`` in-process on mutated scans and
fails on anything other than pages or a ``DecodeRejected`` reason: an unexpected exception, a
crash, a hang (``-timeout``) or runaway memory (``-rss_limit_mb``). In production the same code runs
inside the sandboxed decoder process, so a crash found here is a rejected file there, but still a
bug to fix.

    uv run python tools/fuzz/fuzz_decoder.py <corpus dir> -max_total_time=120 -timeout=20 \\
        -rss_limit_mb=2048

The corpus directory is seeded with small valid PNG, JPEG, TIFF and PDF files when empty.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import atheris

with atheris.instrument_imports():
    from ocricr.ingestion.decoding import DecodeRejected, decode
    from ocricr.ingestion.limits import IntakeLimits
    from ocricr.ingestion.sniff import FileKind, detect_kind

from PIL import Image

LIMITS = IntakeLimits(
    max_file_bytes=2 * 1024 * 1024, max_pages=4, max_pixels_per_page=4_000_000, page_seconds=10
)
KINDS = list(FileKind)


def seed(corpus: Path) -> None:
    corpus.mkdir(parents=True, exist_ok=True)
    if any(corpus.iterdir()):
        return
    page = Image.new("L", (120, 160), 240)
    for x in range(10, 110, 10):
        page.putpixel((x, 40), 0)
    variants: dict[str, tuple[str, dict[str, object]]] = {
        "a.png": ("PNG", {}),
        "b.jpg": ("JPEG", {"quality": 80}),
        "c.tif": ("TIFF", {"compression": "tiff_lzw", "save_all": True, "append_images": [page]}),
        "d.pdf": ("PDF", {"resolution": 150}),
    }
    for name, (fmt, params) in variants.items():
        out = io.BytesIO()
        page.save(out, format=fmt, **params)
        (corpus / name).write_bytes(out.getvalue())


def test_one_input(data: bytes) -> None:
    kind = detect_kind(data[:16]) or KINDS[data[0] % len(KINDS)] if data else FileKind.PNG
    try:
        for _page in decode(data, kind, LIMITS):
            pass
    except DecodeRejected:
        pass


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        seed(Path(args[0]))
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
