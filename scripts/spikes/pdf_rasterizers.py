"""PDF spike for ADR 0023: render with PDFium (pypdfium2) vs extract the scan image with pypdf.

Synthetic, scanner-style PDFs only. For each layout, checks that the page comes out at the scan's
own resolution, the right way up and with all of its content, and times both approaches.
Development only.

    uv run python scripts/spikes/pdf_rasterizers.py
"""

from __future__ import annotations

import io
import json
import time
import zlib
from collections.abc import Callable

import numpy as np
from PIL import Image
from pypdf import PdfReader

from ocricr.ingestion.decoding import decode
from ocricr.ingestion.limits import DEFAULT_LIMITS
from ocricr.ingestion.sniff import FileKind

W, H = 850, 1100  # 300 DPI on a 204 x 264 pt page


def truth() -> np.ndarray:
    a = np.full((H, W), 245, np.uint8)
    a[100:110, 50:800] = 20
    a[200:900, 100:110] = 30
    a[300:320, 200:600] = 60
    a[1000:1050, 700:800] = 0  # bottom-right mark tells orientation
    return a


def pillow_pdf(mode: str) -> bytes:
    img = Image.fromarray(truth())
    if mode == "1":
        img = img.point(lambda v: 255 if v > 128 else 0).convert("1")
    out = io.BytesIO()
    img.save(out, "PDF", resolution=300)
    return out.getvalue()


def raw(objects: list[bytes]) -> bytes:
    out = io.BytesIO(b"")
    out.write(b"%PDF-1.7\n")
    offsets = []
    for n, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % n + body + b"\nendobj\n")
    x = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for o in offsets:
        out.write(b"%010d 00000 n \n" % o)
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, x)
    )
    return out.getvalue()


def img_stream(a: np.ndarray) -> bytes:
    h, w = a.shape
    data = zlib.compress(a.tobytes())
    return (
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Filter /FlateDecode /Length %d >>\nstream\n"
        % (w, h, len(data))
        + data
        + b"\nendstream"
    )


def page(resources: bytes, content: bytes, extra: bytes = b"") -> list[bytes]:
    return [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 204 264] /Resources "
        + resources
        + b" /Contents 4 0 R "
        + extra
        + b">>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]


def flate_single() -> bytes:
    objs = page(b"<< /XObject << /I 5 0 R >> >>", b"q 204 0 0 264 0 0 cm /I Do Q")
    return raw([*objs, img_stream(truth())])


def strips() -> bytes:
    t = truth()
    objs = page(
        b"<< /XObject << /A 5 0 R /B 6 0 R >> >>",
        b"q 204 0 0 132 0 132 cm /A Do Q q 204 0 0 132 0 0 cm /B Do Q",
    )
    return raw([*objs, img_stream(t[:550]), img_stream(t[550:])])


def rotated() -> bytes:
    """Scanned sideways: stored landscape, /Rotate 90 makes it portrait."""
    landscape = np.rot90(truth(), 1).copy()
    objs = page(b"<< /XObject << /I 5 0 R >> >>", b"q 264 0 0 204 0 0 cm /I Do Q", b"/Rotate 90 ")
    objs[2] = objs[2].replace(b"[0 0 204 264]", b"[0 0 264 204]")
    return raw([*objs, img_stream(landscape)])


def with_stamp_annotation() -> bytes:
    ap = (
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 50 20] /Length 30 >>\n"
        b"stream\n0 g 0 0 50 20 re f\nendstream"
    )
    annot = b"<< /Type /Annot /Subtype /Stamp /Rect [10 10 60 30] /AP << /N 7 0 R >> >>"
    objs = page(
        b"<< /XObject << /I 5 0 R >> >>", b"q 204 0 0 264 0 0 cm /I Do Q", b"/Annots [6 0 R] "
    )
    return raw([*objs, img_stream(truth()), annot, ap])


def pdfium_render(data: bytes) -> np.ndarray:
    """The product's own path (ocricr.ingestion.decoding): native resolution, rounding pixel cut."""
    (first, *_) = decode(data, FileKind.PDF, DEFAULT_LIMITS)
    return np.asarray(Image.open(io.BytesIO(first.png)).convert("L"))


def pypdf_extract(data: bytes) -> np.ndarray:
    images = PdfReader(io.BytesIO(data)).pages[0].images
    largest = max(images, key=lambda i: i.image.width * i.image.height)
    return np.asarray(largest.image.convert("L"))


def score(out: np.ndarray, expected: np.ndarray) -> dict[str, object]:
    if out.shape != expected.shape:
        return {"ok": False, "why": f"size {out.shape[1]}x{out.shape[0]}, expected {W}x{H}"}
    diff = float(np.abs(out.astype(int) - expected.astype(int)).mean())
    return {"ok": diff < 3.0, "mean_abs_diff": round(diff, 2)}


def main() -> None:
    expected = truth()
    bitonal = np.where(expected > 128, 255, 0).astype(np.uint8)
    cases: dict[str, tuple[Callable[[], bytes], np.ndarray]] = {
        "jpeg_single_image": (lambda: pillow_pdf("L"), expected),
        "ccitt_bitonal": (lambda: pillow_pdf("1"), bitonal),
        "flate_single_image": (flate_single, expected),
        "two_strips": (strips, expected),
        "rotate_90": (rotated, expected),
        "stamp_annotation": (with_stamp_annotation, expected),
    }
    results: dict[str, dict[str, object]] = {}
    for name, (build, want) in cases.items():
        data = build()
        row: dict[str, object] = {}
        for label, fn in (("pdfium", pdfium_render), ("pypdf", pypdf_extract)):
            t = time.perf_counter()
            try:
                out = fn(data)
                r = score(out, want)
            except Exception as e:  # noqa: BLE001 - recorded as a failure of the candidate
                r = {"ok": False, "why": type(e).__name__}
            r["ms"] = round(1000 * (time.perf_counter() - t), 1)
            row[label] = r
        results[name] = row
    print(json.dumps(results, indent=1))  # noqa: T201 - command-line report


if __name__ == "__main__":
    main()
