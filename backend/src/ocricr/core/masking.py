"""Masking of sensitive field values for display (Phase 1 plan §5.11, §2 item 4; ADR 0027).

Values of ``government_id``, ``financial`` and ``contact`` fields are masked in lists, search
results and document views for every role, keeping the last 3 characters. Showing the full value
is an explicit, audited "reveal". Values of 3 characters or fewer are masked entirely.

Characters are counted as grapheme clusters (approximately: a base character with its combining
marks and joiners), so a Bangla letter is never split from its vowel sign.
"""

from __future__ import annotations

import unicodedata
from typing import Final

from ocricr.core.schemas.formdef import PiiClass

MASKED_CLASSES: Final = frozenset({PiiClass.GOVERNMENT_ID, PiiClass.FINANCIAL, PiiClass.CONTACT})
VISIBLE: Final = 3
MASK_CHAR: Final = "•"


def is_masked(pii: PiiClass) -> bool:
    return pii in MASKED_CLASSES


_JOINERS: Final = frozenset({"\u200c", "\u200d"})


def clusters(value: str) -> list[str]:
    """Split into user-perceived characters: combining marks, joiners and the character after a
    joiner or virama stay with the one before."""
    out: list[str] = []
    for char in value:
        attach = unicodedata.category(char) in ("Mn", "Mc", "Me") or char in _JOINERS
        follows_joiner = bool(out) and (out[-1][-1] in _JOINERS or out[-1][-1] == "\u09cd")
        if out and (attach or follows_joiner):
            out[-1] += char
        else:
            out.append(char)
    return out


def mask(value: str, pii: PiiClass) -> str:
    """``value`` as shown without a reveal: unchanged for other classes."""
    if not is_masked(pii):
        return value
    parts = clusters(value)
    if len(parts) <= VISIBLE:
        return MASK_CHAR * len(parts)
    return MASK_CHAR * (len(parts) - VISIBLE) + "".join(parts[-VISIBLE:])
