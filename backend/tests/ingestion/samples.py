"""Synthetic test files for the intake path, generated at test time (no binary fixtures in git).

Valid scans in every supported format and layout, and a corpus of hostile files: decompression
bombs, lying headers, truncation, polyglots, PDF active content, encryption, deep nesting and
page floods.
"""

from __future__ import annotations

import io
import struct
import zlib
from collections.abc import Callable

import numpy as np
from PIL import Image
from pypdf import PdfReader, PdfWriter

# ---------------------------------------------------------------- valid scans


def form_image(mode: str = "L", size: tuple[int, int] = (850, 1100)) -> Image.Image:
    """A page with some structure (boxes and strokes), so re-encoding is checked on real content."""
    w, h = size
    array = np.full((h, w), 245, dtype=np.uint8)
    array[100:110, 50 : w - 50] = 20
    array[200:400, 100:110] = 30
    array[300:320, 200:600] = 60
    gray = Image.fromarray(array, "L")
    if mode == "L":
        return gray
    if mode == "1":
        return gray.point(lambda v: 255 if v > 128 else 0).convert("1")
    rgb = Image.merge("RGB", (gray, gray.point(lambda v: min(255, v + 10)), gray))
    return rgb if mode == "RGB" else rgb.convert(mode)


def encode(image: Image.Image, fmt: str, **params: object) -> bytes:
    out = io.BytesIO()
    image.save(out, format=fmt, **params)
    return out.getvalue()


def png(mode: str = "L", dpi: int = 300) -> bytes:
    return encode(form_image(mode), "PNG", dpi=(dpi, dpi))


def png16() -> bytes:
    array = (np.asarray(form_image("L"), dtype=np.uint16) * 257).astype(np.uint16)
    return encode(Image.fromarray(array), "PNG", dpi=(300, 300))  # uint16 → mode I;16


def jpeg(mode: str = "RGB") -> bytes:
    return encode(form_image(mode), "JPEG", quality=92, dpi=(300, 300))


def tiff(pages: int = 2, compression: str = "tiff_lzw") -> bytes:
    frames = [form_image("L") for _ in range(pages)]
    return encode(
        frames[0],
        "TIFF",
        save_all=True,
        append_images=frames[1:],
        compression=compression,
        dpi=(300, 300),
    )


def pdf(pages: int = 2, mode: str = "L", dpi: int = 300) -> bytes:
    """Scanner-style PDF: one image per page (JPEG for grey/colour, CCITT G4 for bitonal)."""
    frames = [form_image(mode) for _ in range(pages)]
    return encode(frames[0], "PDF", save_all=True, append_images=frames[1:], resolution=dpi)


# ---------------------------------------------------------------- raw PDF building


def raw_pdf(objects: list[bytes], root: int = 1, trailer_extra: bytes = b"") -> bytes:
    """Assemble numbered objects (1-based) into a PDF with a correct cross-reference table."""
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(
        b"trailer\n<< /Size %d /Root %d 0 R %s>>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, root, trailer_extra, xref)
    )
    return out.getvalue()


def stream(dictionary: bytes, data: bytes) -> bytes:
    return b"<< " + dictionary + b" /Length %d >>\nstream\n" % len(data) + data + b"\nendstream"


def pdf_with(
    catalog_extra: bytes = b"",
    page_extra: bytes = b"",
    extra: list[bytes] | None = None,
    media_box: bytes = b"[0 0 612 792]",
) -> bytes:
    """One page showing a Flate image, with extra catalog/page entries and extra objects (6+)."""
    pixels = np.asarray(form_image("L", (600, 776)))
    image = stream(
        b"/Type /XObject /Subtype /Image /Width 600 /Height 776 /ColorSpace /DeviceGray "
        b"/BitsPerComponent 8 /Filter /FlateDecode",
        zlib.compress(pixels.tobytes()),
    )
    content = stream(b"", b"q 576 0 0 745 18 23 cm /Im1 Do Q")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R " + catalog_extra + b">>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox "
        + media_box
        + b" /Resources << /XObject << /Im1 4 0 R >> >> /Contents 5 0 R "
        + page_extra
        + b">>",
        image,
        content,
        *(extra or []),
    ]
    return raw_pdf(objects)


def pdf_drawn_with_bitonal_image(width: int, height: int, *, nested: bool = False) -> bytes:
    """An A4 page with a drawn line and a 1-bit image of ``width`` x ``height`` points, as a pasted
    signature (small) or a scan with a text layer (page-sized). ``nested``: placed by a scaled form
    XObject, as flattening a signature does."""
    place = b"%d 0 0 %d 0 0 cm" % (width, height)
    draw = b"q /Fm0 Do Q" if nested else b"q " + place + b" /Im0 Do Q"
    image = stream(
        b"/Type /XObject /Subtype /Image /Width 104 /Height 30 /BitsPerComponent 1"
        b" /ColorSpace /DeviceGray",
        b"\xaa" * (13 * 30),
    )
    form = stream(
        b"/Type /XObject /Subtype /Form /BBox [0 0 1 1] /Matrix [%d 0 0 %d 0 0]"
        b" /Resources << /XObject << /Im0 5 0 R >> >>" % (width, height),
        b"q 1 0 0 1 0 0 cm /Im0 Do Q",
    )
    return raw_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
            b" /Resources << /XObject << /Im0 5 0 R /Fm0 6 0 R >> >> >>",
            stream(b"", b"50 700 m 500 700 l S " + draw),
            image,
            form,
        ]
    )


def pdf_fillable(widget: bytes, appearance: bytes = b"") -> bytes:
    """A page with one fillable field: ``widget`` are its entries, ``appearance`` what it draws."""
    return raw_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R /AcroForm << /Fields [4 0 R] >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Annots [4 0 R] >>",
            b"<< /Type /Annot /Subtype /Widget /T (f) /F 4 /Rect [100 100 300 120]"
            b" /AP << /N 5 0 R >> " + widget + b" >>",
            stream(b"/Type /XObject /Subtype /Form /BBox [0 0 200 20]", appearance),
        ]
    )


def pdf_strips() -> bytes:
    """A page built from two image strips (some scanners do this)."""
    top = np.asarray(form_image("L", (600, 388)))
    bottom = np.asarray(form_image("L", (600, 388)))[::-1]
    images = [
        stream(
            b"/Type /XObject /Subtype /Image /Width 600 /Height 388 /ColorSpace /DeviceGray "
            b"/BitsPerComponent 8 /Filter /FlateDecode",
            zlib.compress(part.tobytes()),
        )
        for part in (top, bottom)
    ]
    content = stream(b"", b"q 576 0 0 372 18 395 cm /A Do Q q 576 0 0 372 18 23 cm /B Do Q")
    return raw_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /XObject << /A 4 0 R /B 5 0 R >> >> /Contents 6 0 R >>",
            *images,
            content,
        ]
    )


# ---------------------------------------------------------------- hostile files


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png_lying_dimensions(width: int = 100_000, height: int = 100_000) -> bytes:
    """A PNG that claims 10 gigapixels in its header and carries a tiny payload."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(b"\x00" * 1000))
        + _chunk(b"IEND", b"")
    )


def png_zlib_bomb() -> bytes:
    """A genuine 9,000 x 9,000 blank image: 81 MP that compresses to a few hundred kilobytes."""
    row = b"\x00" + b"\x00" * 9000
    data = zlib.compress(row * 9000, 9)
    ihdr = struct.pack(">IIBBBBB", 9000, 9000, 8, 0, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", data) + _chunk(b"IEND", b"")
    )


def jpeg_lying_dimensions() -> bytes:
    data = bytearray(jpeg("L"))
    for marker in (b"\xff\xc0", b"\xff\xc2"):
        at = data.find(marker)
        if at >= 0:
            struct.pack_into(">HH", data, at + 5, 65000, 65000)
            return bytes(data)
    raise AssertionError("no SOF marker")


def tiff_lying_dimensions() -> bytes:
    data = bytearray(encode(form_image("L", (64, 64)), "TIFF"))
    assert data[:2] == b"II"
    ifd = struct.unpack_from("<I", data, 4)[0]
    for i in range(struct.unpack_from("<H", data, ifd)[0]):
        entry = ifd + 2 + 12 * i
        tag, kind = struct.unpack_from("<HH", data, entry)
        if tag in (256, 257):  # ImageWidth, ImageLength
            if kind == 3:
                struct.pack_into("<H", data, entry + 8, 60000)
            else:
                struct.pack_into("<I", data, entry + 8, 60000)
    return bytes(data)


def tiff_page_flood(pages: int) -> bytes:
    tiny = Image.new("L", (8, 8), 255)
    return encode(tiny, "TIFF", save_all=True, append_images=[tiny] * (pages - 1))


def truncated(data: bytes, keep: float = 0.5) -> bytes:
    return data[: int(len(data) * keep)]


def magic_then_garbage(magic: bytes) -> bytes:
    return magic + bytes(range(256)) * 8


def polyglot_pdf_zip() -> bytes:
    zip_part = b"PK\x03\x04" + b"\x00" * 26 + b"payload.sh" + b"#!/bin/sh\necho owned\n"
    return pdf(1) + zip_part


def png_with_trailing_html() -> bytes:
    return png() + b"<html><script>alert('MARKER-HTML-PAYLOAD')</script></html>"


def pdf_javascript() -> bytes:
    js = (
        b"<< /Type /Action /S /JavaScript "
        b"/JS (app.alert('MARKER-JS'); this.submitForm('http://127.0.0.1:9/')) >>"
    )
    return pdf_with(
        catalog_extra=b"/OpenAction 6 0 R /Names << /JavaScript << /Names [(a) 6 0 R] >> >> ",
        extra=[js],
    )


def pdf_launch(target: str) -> bytes:
    action = b"<< /Type /Action /S /Launch /F (" + target.encode() + b") /Win << /F (cmd.exe) >> >>"
    return pdf_with(catalog_extra=b"/OpenAction 6 0 R ", extra=[action])


def pdf_uri_and_external(url: str) -> bytes:
    link = (
        b"<< /Type /Annot /Subtype /Link /Rect [0 0 612 792] /A << /S /URI /URI ("
        + url.encode()
        + b") >> >>"
    )
    external = (
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 10 10] /Ref << /F << /FS /URL /F ("
        + url.encode()
        + b") >> /Page 0 >> /Length 0 >>\nstream\n\nendstream"
    )
    return pdf_with(page_extra=b"/Annots [6 0 R] ", extra=[link, external])


def pdf_encrypted(user_password: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf(1))))
    writer.encrypt(
        user_password=user_password,
        owner_password="owner-not-real",  # noqa: S106 - synthetic test file
        algorithm="AES-256",
    )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def pdf_deep_nesting(depth: int = 50_000) -> bytes:
    nested = b"[" * depth + b"]" * depth
    return pdf_with(catalog_extra=b"/Deep " + nested + b" ")


def pdf_page_flood(pages: int) -> bytes:
    kids = b" ".join(b"%d 0 R" % (3 + i) for i in range(pages))
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>"
    return raw_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % pages,
            *[page] * pages,
        ]
    )


def pdf_huge_page() -> bytes:
    return pdf_with(media_box=b"[0 0 14400 14400]")


HOSTILE: dict[str, tuple[Callable[[], bytes], set[str]]] = {
    # name: (builder, acceptable outcomes: reasons, or "pages" if decoding may succeed)
    "png_lying_dimensions": (png_lying_dimensions, {"image_too_large"}),
    "png_zlib_bomb": (png_zlib_bomb, {"image_too_large"}),
    "jpeg_lying_dimensions": (jpeg_lying_dimensions, {"image_too_large"}),
    "tiff_lying_dimensions": (tiff_lying_dimensions, {"image_too_large"}),
    "tiff_page_flood": (lambda: tiff_page_flood(201), {"too_many_pages"}),
    "png_truncated": (lambda: truncated(png()), {"decode_failed"}),
    "jpeg_truncated": (lambda: truncated(jpeg(), 0.3), {"decode_failed", "pages"}),
    "tiff_truncated": (lambda: truncated(tiff()), {"decode_failed"}),
    "pdf_truncated": (lambda: truncated(pdf()), {"decode_failed", "pages"}),
    "png_garbage": (lambda: magic_then_garbage(b"\x89PNG\r\n\x1a\n"), {"decode_failed"}),
    "jpeg_garbage": (lambda: magic_then_garbage(b"\xff\xd8\xff"), {"decode_failed"}),
    "tiff_garbage": (lambda: magic_then_garbage(b"II*\x00"), {"decode_failed"}),
    "pdf_garbage": (lambda: magic_then_garbage(b"%PDF-1.7\n"), {"decode_failed"}),
    "polyglot_pdf_zip": (polyglot_pdf_zip, {"pages", "decode_failed"}),
    "png_trailing_html": (png_with_trailing_html, {"pages"}),
    "pdf_javascript": (pdf_javascript, {"pages"}),
    "pdf_encrypted_empty_password": (lambda: pdf_encrypted(""), {"pdf_encrypted"}),
    "pdf_encrypted_password": (lambda: pdf_encrypted("not-a-real-pw"), {"pdf_encrypted"}),
    "pdf_deep_nesting": (pdf_deep_nesting, {"pages", "decode_failed"}),
    "pdf_page_flood": (lambda: pdf_page_flood(201), {"too_many_pages"}),
    "pdf_huge_page": (pdf_huge_page, {"image_too_large"}),
}
