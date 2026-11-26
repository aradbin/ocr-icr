"""File type detection by content, never by name or declared type (threat T04)."""

from __future__ import annotations

from enum import StrEnum
from typing import Final


class FileKind(StrEnum):
    PNG = "png"
    JPEG = "jpeg"
    TIFF = "tiff"
    PDF = "pdf"


SNIFF_BYTES: Final = 1024
_PDF_SEARCH: Final = 1024
"""PDF 1.7 allows the header anywhere in the first 1024 bytes; we only accept it at the start."""


def detect_kind(head: bytes) -> FileKind | None:
    """The allowlisted type that ``head`` (the first bytes of a file) starts with, or None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileKind.PNG
    if head.startswith(b"\xff\xd8\xff"):
        return FileKind.JPEG
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return FileKind.TIFF
    if head.startswith(b"%PDF-1.") or head.startswith(b"%PDF-2."):
        return FileKind.PDF
    return None


MEDIA_TYPES: Final = {
    FileKind.PNG: "image/png",
    FileKind.JPEG: "image/jpeg",
    FileKind.TIFF: "image/tiff",
    FileKind.PDF: "application/pdf",
}
