"""Public interface of ocricr.ingestion.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.ingestion.decoder_service import SocketDecoder
from ocricr.ingestion.decoding import DecodedPage, DecodeRejected
from ocricr.ingestion.intake import (
    BatchClosedError,
    BatchNotFoundError,
    BatchStatus,
    BatchView,
    Channel,
    DecodeHandler,
    Intake,
    SafetyCheckHandler,
    UploadNotFoundError,
    UploadStatus,
    UploadView,
)
from ocricr.ingestion.limits import DEFAULT_LIMITS, HARD_CAPS, IntakeLimits
from ocricr.ingestion.sandbox import Decoder, SandboxDecoder
from ocricr.ingestion.sniff import MEDIA_TYPES, SNIFF_BYTES, FileKind, detect_kind

__all__ = [
    "DEFAULT_LIMITS",
    "HARD_CAPS",
    "MEDIA_TYPES",
    "SNIFF_BYTES",
    "BatchClosedError",
    "BatchNotFoundError",
    "BatchStatus",
    "BatchView",
    "Channel",
    "DecodeHandler",
    "DecodeRejected",
    "DecodedPage",
    "Decoder",
    "FileKind",
    "Intake",
    "IntakeLimits",
    "SafetyCheckHandler",
    "SandboxDecoder",
    "SocketDecoder",
    "UploadNotFoundError",
    "UploadStatus",
    "UploadView",
    "detect_kind",
]
