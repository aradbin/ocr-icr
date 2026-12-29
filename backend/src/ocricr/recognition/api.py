"""Public interface of ocricr.recognition (ADR 0036).

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.recognition.ctc import LineReader, PpOcrReader, Reading
from ocricr.recognition.interface import (
    MAX_CANDIDATES,
    Candidate,
    FieldImage,
    Recognition,
    Recognizer,
    Recognizers,
    UnsupportedFieldError,
)
from ocricr.recognition.marks import MarkRecognizer
from ocricr.recognition.presence import PresenceRecognizer
from ocricr.recognition.text import TextRecognizer


def default_recognizers(reader: LineReader | None = None) -> Recognizers:
    """The recognizers shipped with this release, in order of preference. Without a ``reader``
    (no text model installed) text, character boxes and dates are left to people."""
    fixed: list[Recognizer] = [PresenceRecognizer(), MarkRecognizer()]
    return Recognizers(fixed if reader is None else [*fixed, TextRecognizer(reader)])


__all__ = [
    "MAX_CANDIDATES",
    "Candidate",
    "FieldImage",
    "LineReader",
    "MarkRecognizer",
    "PpOcrReader",
    "PresenceRecognizer",
    "Reading",
    "Recognition",
    "Recognizer",
    "Recognizers",
    "TextRecognizer",
    "UnsupportedFieldError",
    "default_recognizers",
]
