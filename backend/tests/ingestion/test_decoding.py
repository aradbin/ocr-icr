"""Intake decoding: formats, normalization, limits, hostile files, isolation (ADRs 0022, 0023)."""

from __future__ import annotations

import http.server
import io
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from ocricr.ingestion.api import (
    DEFAULT_LIMITS,
    DecodedPage,
    DecodeRejected,
    FileKind,
    IntakeLimits,
    SandboxDecoder,
    SocketDecoder,
    detect_kind,
)
from ocricr.ingestion.decoder_service import DecoderServer
from ocricr.ingestion.decoding import decode
from ocricr.ingestion.limits import HARD_CAPS

from . import samples

SANDBOX = SandboxDecoder()


def run(data: bytes, limits: IntakeLimits = DEFAULT_LIMITS) -> list[DecodedPage]:
    kind = detect_kind(data[:16])
    assert kind is not None
    return list(SANDBOX.decode(data, kind, limits))


def outcome(data: bytes, limits: IntakeLimits = DEFAULT_LIMITS) -> str:
    try:
        pages = run(data, limits)
    except DecodeRejected as rejected:
        return rejected.reason
    for page in pages:
        assert Image.open(io.BytesIO(page.png)).size == (page.width, page.height)
    return "pages"


def pixels(page: DecodedPage) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(page.png)))


# ---------------------------------------------------------------- sniffing


@pytest.mark.parametrize(
    ("head", "kind"),
    [
        (b"\x89PNG\r\n\x1a\n...", FileKind.PNG),
        (b"\xff\xd8\xff\xe0...", FileKind.JPEG),
        (b"II*\x00...", FileKind.TIFF),
        (b"MM\x00*...", FileKind.TIFF),
        (b"%PDF-1.7\n", FileKind.PDF),
        (b"%PDF-2.0\n", FileKind.PDF),
        (b"GIF89a", None),
        (b"PK\x03\x04", None),
        (b"<html>", None),
        (b"  %PDF-1.7", None),
        (b"", None),
    ],
)
def test_type_is_decided_by_content(head: bytes, kind: FileKind | None) -> None:
    assert detect_kind(head) is kind


# ---------------------------------------------------------------- valid scans


@pytest.mark.parametrize(
    ("data", "mode", "bits"),
    [
        (samples.png("L"), "L", 8),
        (samples.png("RGB"), "RGB", 8),
        (samples.png("RGBA"), "RGB", 8),
        (samples.png("P"), "RGB", 8),
        (samples.png("1"), "L", 1),
        (samples.png16(), "L", 16),
        (samples.jpeg("RGB"), "RGB", 8),
        (samples.jpeg("CMYK"), "RGB", 8),
        (samples.jpeg("L"), "L", 8),
    ],
    ids=[
        "png-gray",
        "png-rgb",
        "png-rgba",
        "png-palette",
        "png-bitonal",
        "png-16bit",
        "jpeg-rgb",
        "jpeg-cmyk",
        "jpeg-gray",
    ],
)
def test_images_become_8bit_l_or_rgb(data: bytes, mode: str, bits: int) -> None:
    (page,) = run(data)
    assert (page.width, page.height) == (850, 1100)
    assert (page.mode, page.source_bits) == (mode, bits)
    assert page.dpi_x == pytest.approx(300, abs=1)
    assert Image.open(io.BytesIO(page.png)).mode == mode


def test_lossless_sources_keep_their_pixels() -> None:
    (page,) = run(samples.png("L"))
    assert np.array_equal(pixels(page), np.asarray(samples.form_image("L")))


def test_multipage_tiff_in_order() -> None:
    pages = run(samples.tiff(pages=3))
    assert [p.source_index for p in pages] == [0, 1, 2]
    assert all(np.array_equal(pixels(p), np.asarray(samples.form_image("L"))) for p in pages)


@pytest.mark.parametrize("mode", ["L", "RGB"])
def test_scanner_pdfs_render_at_their_own_resolution(mode: str) -> None:
    pages = run(samples.pdf(pages=2, mode=mode, dpi=300))
    assert len(pages) == 2
    for page in pages:
        assert (page.width, page.height) == (850, 1100)
        assert page.dpi_x == pytest.approx(300)
        assert page.mode == mode  # grey stays grey; real colour stays colour


def test_bitonal_pdf_scan_is_recognized() -> None:
    (page,) = run(samples.pdf(pages=1, mode="1"))
    assert page.source_bits == 1  # QA rejects bitonal scans (BUILD_PLAN 2.4)


@pytest.mark.parametrize("nested", [False, True])
def test_a_small_bitonal_image_does_not_make_a_drawn_page_a_scan(nested: bool) -> None:
    """A form filled in on a computer, with a pasted signature: nothing on it was scanned."""
    (page,) = run(samples.pdf_drawn_with_bitonal_image(120, 35, nested=nested))
    assert (page.source_bits, page.dpi_x) == (8, 300)
    assert page.width == pytest.approx(595 / 72 * 300, abs=1)


@pytest.mark.parametrize("nested", [False, True])
def test_a_page_sized_bitonal_image_is_a_scan_even_with_drawings(nested: bool) -> None:
    (page,) = run(samples.pdf_drawn_with_bitonal_image(595, 842, nested=nested))
    assert page.source_bits == 1


@pytest.mark.parametrize(
    ("widget", "appearance", "refused"),
    [
        (b"/FT /Tx /V (Synthetic Name)", b"", True),
        (b"/FT /Ch /V (Savings)", b"", True),
        (b"/FT /Btn /AS /Yes", b"", True),
        (b"", b"BT (Synthetic Name) Tj ET", True),  # type and value kept by a parent field
        (b"/FT /Tx", b"", False),
        (b"/FT /Tx /V ()", b"/Tx BMC EMC", False),
        (b"/FT /Btn /AS /Off", b"", False),
        (b"/FT /Btn", b"BT (Print) Tj ET", False),
        (b"/FT /Sig", b"", False),
    ],
)
def test_answers_in_fillable_fields_are_never_dropped_silently(
    widget: bytes, appearance: bytes, refused: bool
) -> None:
    data = samples.pdf_fillable(widget, appearance)
    if refused:
        with pytest.raises(DecodeRejected, match="pdf_form_answers"):
            run(data)
    else:
        assert len(run(data)) == 1


def test_pdf_built_from_strips_renders_both() -> None:
    (page,) = run(samples.pdf_strips())
    array = pixels(page)
    height = array.shape[0]
    assert array[: height // 2].min() < 100
    assert array[height // 2 :].min() < 100


def test_pdf_without_images_renders_at_300_dpi() -> None:
    data = samples.raw_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>",
        ]
    )
    (page,) = run(data)
    assert (page.width, page.height) == (2550, 3300)


# ---------------------------------------------------------------- limits


def test_limits_checked_before_decoding() -> None:
    small = IntakeLimits(max_pixels_per_page=500_000, max_pages=1, max_file_bytes=10_000_000)
    assert outcome(samples.png(), small) == "image_too_large"
    assert outcome(samples.tiff(pages=2), small) == "too_many_pages"
    assert outcome(samples.pdf(pages=2), small) == "too_many_pages"
    tiny_file = IntakeLimits(max_file_bytes=1000)
    with pytest.raises(DecodeRejected, match="file_too_large"):
        list(SANDBOX.decode(samples.png(), FileKind.PNG, tiny_file))


def test_hard_caps() -> None:
    with pytest.raises(ValueError, match="hard cap"):
        IntakeLimits(max_pages=5000).within(HARD_CAPS)
    with pytest.raises(ValueError, match="positive"):
        IntakeLimits(page_seconds=0)
    assert IntakeLimits.from_dict(DEFAULT_LIMITS.as_dict()) == DEFAULT_LIMITS


def test_memory_limit_rejects_instead_of_crashing() -> None:
    big = samples.encode(Image.new("RGB", (8000, 8000), (250, 250, 250)), "PNG")
    limits = IntakeLimits(memory_bytes=200 * 1024 * 1024)
    assert outcome(big, limits) in {"decoder_memory_exceeded", "decode_failed"}


def test_slow_decoding_times_out_and_the_child_is_killed() -> None:
    decoder = SandboxDecoder(startup_seconds=0)
    limits = IntakeLimits(page_seconds=0.05)
    before = _children()
    with pytest.raises(DecodeRejected, match="decode_timeout"):
        list(decoder.decode(samples.pdf(pages=3), FileKind.PDF, limits))
    assert _children() == before


def _children() -> set[int]:
    me = str(os.getpid())
    found = set()
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text().split()
            except OSError:
                continue
            if stat[3] == me and stat[2] != "Z":
                found.add(int(entry.name))
    return found


# ---------------------------------------------------------------- hostile files


@pytest.mark.parametrize("name", sorted(samples.HOSTILE))
def test_hostile_files_end_as_pages_or_a_reason(name: str) -> None:
    builder, allowed = samples.HOSTILE[name]
    assert outcome(builder()) in allowed


def test_reencoding_drops_trailing_payloads() -> None:
    for data, marker in [
        (samples.png_with_trailing_html(), b"MARKER-HTML-PAYLOAD"),
        (samples.polyglot_pdf_zip(), b"echo owned"),
        (samples.pdf_javascript(), b"MARKER-JS"),
    ]:
        try:
            pages = run(data)
        except DecodeRejected:
            continue
        assert all(marker not in p.png for p in pages)


def test_pdf_actions_and_links_are_never_followed(tmp_path: Path) -> None:
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/beacon"
    marker = tmp_path / "launched"
    try:
        run(samples.pdf_uri_and_external(url))
        run(samples.pdf_launch(f"/bin/sh -c 'touch {marker}'"))
        run(samples.pdf_javascript())
        time.sleep(0.2)
    finally:
        server.shutdown()
        server.server_close()
    assert hits == []
    assert not marker.exists()


# ---------------------------------------------------------------- decoder service


@pytest.fixture
def service(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "decoder.sock"
    server = DecoderServer(path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield path
    server.shutdown()
    server.server_close()


def test_socket_decoder_round_trip(service: Path) -> None:
    client = SocketDecoder(service)
    pages = list(client.decode(samples.tiff(pages=2), FileKind.TIFF, DEFAULT_LIMITS))
    assert [p.source_index for p in pages] == [0, 1]
    with pytest.raises(DecodeRejected, match="image_too_large"):
        list(client.decode(samples.png_zlib_bomb(), FileKind.PNG, DEFAULT_LIMITS))


def test_service_refuses_limits_above_the_hard_caps(service: Path) -> None:
    too_generous = IntakeLimits(max_pages=5000)  # a compromised worker asking for more
    with pytest.raises(DecodeRejected, match="decoder_protocol_error"):
        list(SocketDecoder(service).decode(samples.png(), FileKind.PNG, too_generous))


def test_service_answers_garbage_with_a_reason(service: Path) -> None:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.connect(str(service))
        sock.sendall(b"not a frame at all")
        sock.shutdown(socket.SHUT_WR)
        reply = b""
        while chunk := sock.recv(1000):  # the reply may arrive in several pieces
            reply += chunk
    assert b"decoder_protocol_error" in reply


def test_unavailable_service_is_a_retryable_reason(tmp_path: Path) -> None:
    with pytest.raises(DecodeRejected, match="decoder_unavailable"):
        list(
            SocketDecoder(tmp_path / "absent.sock").decode(
                samples.png(), FileKind.PNG, DEFAULT_LIMITS
            )
        )


def test_service_socket_is_group_only(service: Path) -> None:
    assert service.stat().st_mode & 0o007 == 0


# ---------------------------------------------------------------- in-process (fuzz target)


def test_in_process_decode_raises_only_decode_rejected() -> None:
    """The fuzz harness relies on this: any library error becomes DecodeRejected."""
    for name, (builder, _) in samples.HOSTILE.items():
        data = builder()
        kind = detect_kind(data[:16])
        assert kind is not None, name
        try:
            for _page in decode(data, kind, DEFAULT_LIMITS):
                pass
        except DecodeRejected:
            pass
