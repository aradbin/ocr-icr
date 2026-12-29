"""Decoding of untrusted scans into normalized page images (ADRs 0022, 0023; threats T01 to T04).

This module parses attacker-controlled bytes. It runs **only inside the sandboxed decoder process**
(``ocricr.ingestion.sandbox``), never in the worker or the API.

Rules:

- The parser is chosen from the sniffed type, and Pillow is told to use only that parser.
- Page count and pixel dimensions are read from headers and checked **before** any pixel data is
  decoded.
- PDFs are rasterized with PDFium only. No JavaScript engine exists in the build, forms are never
  initialized, and nothing is fetched: actions, links and external references are never followed.
  Encrypted PDFs are refused.
- Every page leaves as a fresh lossless PNG (8-bit grayscale or RGB). Nothing of the original
  container, metadata or trailing bytes survives the re-encoding.

Failures raise ``DecodeRejected`` with a code-defined reason; exception text from the libraries is
never passed on.
"""

from __future__ import annotations

import io
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, Final

import numpy as np
from PIL import Image, ImageFile

from ocricr.ingestion.limits import HARD_CAPS, IntakeLimits
from ocricr.ingestion.sniff import FileKind

PDF_DEFAULT_DPI: Final = 300.0
PDF_DPI_RANGE: Final = (72.0, 600.0)
SCAN_COVERAGE: Final = 0.5
"""Share of a PDF page its images cover, below which a page with text or drawings is no scan."""
_PILLOW_FORMATS: Final = {FileKind.PNG: "PNG", FileKind.JPEG: "JPEG", FileKind.TIFF: "TIFF"}
_BITS: Final = {"1": 1, "L": 8, "P": 8, "RGB": 8, "RGBA": 8, "LA": 8, "CMYK": 8, "YCbCr": 8}


class DecodeRejected(Exception):  # noqa: N818 - a routed outcome, not a programming error
    """The file can't be turned into pages. ``reason`` is a code-defined error kind."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class DecodedPage:
    source_index: int
    """0-based position in the file."""
    width: int
    height: int
    mode: str
    """``L`` (8-bit grayscale) or ``RGB``."""
    source_bits: int
    """Bits per channel as scanned: 1 (bitonal), 8 or 16. QA rejects bitonal scans."""
    dpi_x: float | None
    dpi_y: float | None
    png: bytes


def decode(data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
    if len(data) > limits.max_file_bytes:
        raise DecodeRejected("file_too_large")
    if kind is FileKind.PDF:
        yield from _decode_pdf(data, limits)
    else:
        yield from _decode_image(data, kind, limits)


# ---------------------------------------------------------------- images (Pillow)


def _sane_dpi(value: object) -> float | None:
    if isinstance(value, int | float) and 10 <= float(value) <= 10_000:
        return round(float(value), 2)
    return None


def _normalize(im: Image.Image) -> tuple[Image.Image, int]:
    """8-bit L or RGB, transparency flattened onto white. Returns the image and source bits."""
    mode = im.mode
    if mode.startswith("I;16") or mode == "I":
        array = np.asarray(im, dtype=np.uint32)
        peak = 65535 if mode.startswith("I;16") else max(int(array.max()), 1)
        return Image.fromarray((array * 255 // peak).astype(np.uint8), "L"), 16
    bits = _BITS.get(mode)
    if bits is None:
        raise DecodeRejected("image_mode_unsupported")
    if mode in {"1", "L"}:
        return im.convert("L"), bits
    if mode in {"LA", "RGBA", "P"}:
        rgba = im.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        flat = Image.alpha_composite(background, rgba).convert("RGB")
        return (_maybe_gray(flat), bits)
    return _maybe_gray(im.convert("RGB")), bits


def _maybe_gray(rgb: Image.Image) -> Image.Image:
    """Store a colour page whose pixels are all grey as grayscale (a third of the size)."""
    array = np.asarray(rgb)
    if np.array_equal(array[..., 0], array[..., 1]) and np.array_equal(
        array[..., 1], array[..., 2]
    ):
        return Image.fromarray(array[..., 0], "L")
    return rgb


def _encode(im: Image.Image) -> bytes:
    out = io.BytesIO()
    im.save(out, format="PNG", compress_level=3)
    return out.getvalue()


def _decode_image(data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
    # Our own check below rejects pages over the tenant's limit; Pillow's bomb check is only a
    # backstop at the hard cap, so it never pre-empts the more specific page-count check.
    Image.MAX_IMAGE_PIXELS = HARD_CAPS.max_pixels_per_page
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with warnings.catch_warnings():
            # Library warnings quote file content and vary per file; Python's warning registry
            # would keep each one forever. Ignore them, except the bomb warning, which rejects.
            warnings.simplefilter("ignore")
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            im = Image.open(io.BytesIO(data), formats=[_PILLOW_FORMATS[kind]])
            with im:
                frames = int(getattr(im, "n_frames", 1))
                if frames > limits.max_pages:
                    raise DecodeRejected("too_many_pages")
                for index in range(frames):
                    im.seek(index)
                    width, height = im.size
                    if width <= 0 or height <= 0:
                        raise DecodeRejected("decode_failed")
                    if width * height > limits.max_pixels_per_page:
                        raise DecodeRejected("image_too_large")
                    dpi = im.info.get("dpi", (None, None))
                    im.load()
                    page, bits = _normalize(im)
                    yield DecodedPage(
                        index,
                        width,
                        height,
                        page.mode,
                        bits,
                        _sane_dpi(dpi[0]),
                        _sane_dpi(dpi[1] if len(dpi) > 1 else dpi[0]),
                        _encode(page),
                    )
    except DecodeRejected:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise DecodeRejected("image_too_large") from None
    except MemoryError:
        raise DecodeRejected("decoder_memory_exceeded") from None
    except Exception:  # noqa: BLE001 - any parser failure is a rejected file, never a crash
        raise DecodeRejected("decode_failed") from None


# ---------------------------------------------------------------- PDF (PDFium)


def _scan_quality(page: object) -> tuple[float, int]:
    """(dpi, bits per pixel) of the page's scan: its largest image, so scans render at their own
    resolution and bitonal scans are recognized.

    A page made on a computer is not a scan, whatever small pictures (a logo, a pasted signature)
    it carries: it has text or drawings, and images on less than ``SCAN_COVERAGE`` of it. Such a
    page, or one without images, renders at 300 DPI and counts as 8 bits."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    width_pt, height_pt = page.get_size()  # type: ignore[attr-defined]
    best_area, best_dpi, best_bits = 0, PDF_DEFAULT_DPI, 8
    covered, drawn = 0.0, False
    placed = [pdfium.PdfMatrix()]  # by nesting level: from a form XObject's space to the page
    for obj in page.get_objects(max_depth=3):  # type: ignore[attr-defined]
        if obj.type == pdfium_c.FPDF_PAGEOBJ_FORM:
            placed[obj.level + 1 :] = [obj.get_matrix().multiply(placed[obj.level])]
            continue
        if obj.type != pdfium_c.FPDF_PAGEOBJ_IMAGE:
            drawn = True
            continue
        left, bottom, right, top = placed[obj.level].on_rect(*obj.get_bounds())
        covered += abs(right - left) * abs(top - bottom)
        meta = obj.get_metadata()
        area = int(meta.width) * int(meta.height)
        dpi = max(float(meta.horizontal_dpi), float(meta.vertical_dpi))
        if area > best_area and dpi > 0:
            best_area, best_dpi = area, dpi
            best_bits = 1 if int(meta.bits_per_pixel) == 1 else 8
    if drawn and covered < SCAN_COVERAGE * width_pt * height_pt:
        return PDF_DEFAULT_DPI, 8
    low, high = PDF_DPI_RANGE
    return min(max(best_dpi, low), high), best_bits


def _annotation_text(annotation: Any, key: bytes) -> str:
    """A text or name entry of an annotation, empty if there is none."""
    import ctypes

    import pypdfium2.raw as pdfium_c

    size = pdfium_c.FPDFAnnot_GetStringValue(annotation, key, None, 0)
    buffer = ctypes.create_string_buffer(size)
    pdfium_c.FPDFAnnot_GetStringValue(
        annotation, key, ctypes.cast(buffer, ctypes.POINTER(pdfium_c.FPDF_WCHAR)), size
    )
    return buffer.raw[:size].decode("utf-16-le", "replace").rstrip("\0")


def _draws_text(annotation: Any) -> bool:
    import ctypes

    import pypdfium2.raw as pdfium_c

    normal = pdfium_c.FPDF_ANNOT_APPEARANCEMODE_NORMAL
    size = pdfium_c.FPDFAnnot_GetAP(annotation, normal, None, 0)
    buffer = ctypes.create_string_buffer(size)
    pdfium_c.FPDFAnnot_GetAP(
        annotation, normal, ctypes.cast(buffer, ctypes.POINTER(pdfium_c.FPDF_WCHAR)), size
    )
    drawn = buffer.raw[:size].decode("utf-16-le", "replace")
    return "Tj" in drawn or "TJ" in drawn


def _has_form_answers(page: Any) -> bool:
    """Whether a fillable PDF field on the page holds an answer. Fields are never drawn (ADR 0023),
    so the answer would be missing from the page image and nobody would know. Only read as data:
    PDFium's form engine stays off."""
    import pypdfium2.raw as pdfium_c

    for index in range(pdfium_c.FPDFPage_GetAnnotCount(page.raw)):
        annotation = pdfium_c.FPDFPage_GetAnnot(page.raw, index)
        if not annotation:
            continue
        try:
            if pdfium_c.FPDFAnnot_GetSubtype(annotation) != pdfium_c.FPDF_ANNOT_WIDGET:
                continue
            if _annotation_text(annotation, b"AS") not in ("", "Off"):
                return True  # a ticked box
            kind = _annotation_text(annotation, b"FT")
            if kind in ("Tx", "Ch") and _annotation_text(annotation, b"V").strip():
                return True
            # A field shown in several places keeps its type and value elsewhere: look at what
            # it draws. Buttons and signatures name their type and hold no answer.
            if kind in ("", "Tx", "Ch") and _draws_text(annotation):
                return True
        finally:
            pdfium_c.FPDFPage_CloseAnnot(annotation)
    return False


def _decode_pdf(data: bytes, limits: IntakeLimits) -> Iterator[DecodedPage]:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # see _decode_image
        yield from _render_pdf(data, limits)


def _render_pdf(data: bytes, limits: IntakeLimits) -> Iterator[DecodedPage]:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as exc:  # noqa: BLE001 - PdfiumError for passwords and broken files
        if getattr(exc, "err_code", None) == pdfium_c.FPDF_ERR_PASSWORD:
            raise DecodeRejected("pdf_encrypted") from None
        raise DecodeRejected("decode_failed") from None
    try:
        if pdfium_c.FPDF_GetSecurityHandlerRevision(pdf.raw) != -1:
            raise DecodeRejected("pdf_encrypted")
        count = len(pdf)
        if count == 0:
            raise DecodeRejected("pdf_empty")
        if count > limits.max_pages:
            raise DecodeRejected("too_many_pages")
        for index in range(count):
            page = pdf[index]
            try:
                if _has_form_answers(page):
                    raise DecodeRejected("pdf_form_answers")
                width_pt, height_pt = page.get_size()
                dpi, bits = _scan_quality(page)
                scale = dpi / 72.0
                width, height = round(width_pt * scale), round(height_pt * scale)
                if width <= 0 or height <= 0:
                    raise DecodeRejected("decode_failed")
                if width * height > limits.max_pixels_per_page:
                    raise DecodeRejected("image_too_large")
                bitmap = page.render(scale=scale, may_draw_forms=False, draw_annots=True)
                rendered = bitmap.to_pil()
                if abs(rendered.width - width) <= 1 and abs(rendered.height - height) <= 1:
                    # PDFium rounds the bitmap size up; drop the rounding pixel, not content.
                    rendered = rendered.crop((0, 0, width, height))
                image = _maybe_gray(rendered.convert("RGB"))
                yield DecodedPage(
                    index, image.width, image.height, image.mode, bits, dpi, dpi, _encode(image)
                )
            finally:
                page.close()
    except DecodeRejected:
        raise
    except MemoryError:
        raise DecodeRejected("decoder_memory_exceeded") from None
    except Exception:  # noqa: BLE001 - any parser failure is a rejected file, never a crash
        raise DecodeRejected("decode_failed") from None
    finally:
        pdf.close()
