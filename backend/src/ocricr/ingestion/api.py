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
    RefusedUpload,
    SafetyCheckHandler,
    UploadNotFoundError,
    UploadStatus,
    UploadView,
    batch_provenance,
)
from ocricr.ingestion.limits import DEFAULT_LIMITS, HARD_CAPS, IntakeLimits
from ocricr.ingestion.malware import (
    ClamdScanner,
    MalwareScanner,
    NoScanner,
    ScannerUnavailable,
    ScanOutcome,
    ScanResult,
)
from ocricr.ingestion.sandbox import Decoder, SandboxDecoder
from ocricr.ingestion.sniff import MEDIA_TYPES, SNIFF_BYTES, FileKind, detect_kind
from ocricr.ingestion.watcher import (
    WATCH_SUBFOLDERS,
    FolderWatcher,
    WatchedFolder,
    WatchLeader,
    WatchSources,
    watch_loop,
)

__all__ = [
    "DEFAULT_LIMITS",
    "HARD_CAPS",
    "MEDIA_TYPES",
    "SNIFF_BYTES",
    "WATCH_SUBFOLDERS",
    "BatchClosedError",
    "BatchNotFoundError",
    "BatchStatus",
    "BatchView",
    "Channel",
    "ClamdScanner",
    "DecodeHandler",
    "DecodeRejected",
    "DecodedPage",
    "Decoder",
    "FileKind",
    "FolderWatcher",
    "Intake",
    "IntakeLimits",
    "MalwareScanner",
    "NoScanner",
    "RefusedUpload",
    "SafetyCheckHandler",
    "SandboxDecoder",
    "ScanOutcome",
    "ScanResult",
    "ScannerUnavailable",
    "SocketDecoder",
    "UploadNotFoundError",
    "UploadStatus",
    "UploadView",
    "WatchLeader",
    "WatchSources",
    "WatchedFolder",
    "batch_provenance",
    "detect_kind",
    "watch_loop",
]
