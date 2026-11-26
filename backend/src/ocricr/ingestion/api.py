"""Public interface of ocricr.ingestion.

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.ingestion.decoder_service import SocketDecoder
from ocricr.ingestion.decoding import DecodedPage, DecodeRejected
from ocricr.ingestion.limits import DEFAULT_LIMITS, HARD_CAPS, IntakeLimits
from ocricr.ingestion.sandbox import Decoder, SandboxDecoder
from ocricr.ingestion.sniff import MEDIA_TYPES, SNIFF_BYTES, FileKind, detect_kind

__all__ = [
    "DEFAULT_LIMITS",
    "HARD_CAPS",
    "MEDIA_TYPES",
    "SNIFF_BYTES",
    "DecodeRejected",
    "DecodedPage",
    "Decoder",
    "FileKind",
    "IntakeLimits",
    "SandboxDecoder",
    "SocketDecoder",
    "detect_kind",
]
