"""Public interface of ocricr.recognition (ADR 0036).

Other feature modules may import from this file only (ADR 0002).
"""

from ocricr.recognition.interface import (
    MAX_CANDIDATES,
    Candidate,
    FieldImage,
    Recognition,
    Recognizer,
    Recognizers,
    UnsupportedFieldError,
)
from ocricr.recognition.presence import PresenceRecognizer


def default_recognizers() -> Recognizers:
    """The recognizers shipped with this release, in order of preference."""
    return Recognizers([PresenceRecognizer()])


__all__ = [
    "MAX_CANDIDATES",
    "Candidate",
    "FieldImage",
    "PresenceRecognizer",
    "Recognition",
    "Recognizer",
    "Recognizers",
    "UnsupportedFieldError",
    "default_recognizers",
]
