"""Read the barcode on the back of a card (docs/plans/nid-cards.md, step 4; threat T19).

The barcode repeats the English name, the birth date and the number, which makes it a second source
beside the print. It is untrusted input and can hold fingerprint data. So:

- only the values the Form Definition names leave this module, each in a strict pattern;
- the rest of the content is never returned, stored or logged;
- a barcode that lacks one of the named values, or fits two definitions, counts as unread.

A readable barcode does not prove that the card is genuine.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final

import numpy as np
import zxingcpp

from ocricr.core.schemas.formdef import BarcodeDef, BarcodeValue, FormDefinition
from ocricr.pipeline.card_text import straighten
from ocricr.pipeline.cards import FoundCard
from ocricr.pipeline.quality import Gray
from ocricr.validation.api import Context, KeyingError, normalize, prepare, warnings

READ_DPIS: Final = (300, 450, 600)
"""Resolutions the straightened card is tried at: dense symbols need more pixels per module."""
MAX_BYTES: Final = 4000
"""More than a PDF417 symbol can hold (about 1,100 bytes, 1,850 characters)."""
_PATTERNS: Final = {
    "text": r"[A-Za-z][A-Za-z .,'()\-/]{0,79}",
    "digits": r"[0-9]{1,20}",
    "date": r"[0-9]{8}|[0-9]{1,2} [A-Za-z]{3} [0-9]{4}",
}


@dataclass(frozen=True, slots=True)
class CardBarcode:
    definition: FormDefinition
    values: dict[str, str] = field(repr=False)
    """By the names in the definition, written as a person would key them (dates ``ddmmyyyy``)."""


def _date(text: str) -> str | None:
    for form in ("%Y%m%d", "%d %b %Y"):
        try:
            return datetime.strptime(text, form).replace(tzinfo=UTC).strftime("%d%m%Y")
        except ValueError:
            continue
    return None


def _find(content: str, barcode: BarcodeDef, value: BarcodeValue) -> str | None:
    key, pattern = re.escape(value.key), _PATTERNS[value.kind]
    if barcode.layout == "tags":
        found = re.search(rf"<{key}>\s*({pattern})\s*</{key}>", content)
    else:
        # A name may hold words that look like a key: it ends where a key and a digit follow.
        end = r"(?=\s+[A-Z]{2}[0-9]|\s*$)" if value.kind == "text" else r"(?=\s|$)"
        lazy = r"[A-Za-z][A-Za-z .,'()\-/]{0,79}?" if value.kind == "text" else pattern
        found = re.search(rf"(?:^|\s){key}({lazy}){end}", content)
    if found is None:
        return None
    text = " ".join(found[1].split())
    return _date(text) if value.kind == "date" else text


def _follows_the_card(definition: FormDefinition, values: dict[str, str], today: Context) -> bool:
    """The values pass the rules of the fields they belong to, e.g. the number's length."""
    for f in definition.fields:
        if f.name not in values:
            continue
        try:
            normalized = normalize(f, prepare(f, values[f.name]).base)
        except KeyingError:
            return False
        if warnings(f, normalized, today):
            return False
    return True


def parse(
    content: bytes, definitions: Sequence[FormDefinition], today: Context
) -> CardBarcode | None:
    """The named values of the one definition the content fits."""
    if len(content) > MAX_BYTES:
        return None
    # Bytes outside ASCII are binary data between the values: made unmatchable.
    text = content.decode("ascii", errors="replace")
    fits = []
    for definition in definitions:
        for barcode in definition.barcodes:
            values = {v.name: _find(text, barcode, v) for v in barcode.values}
            complete = {name: value for name, value in values.items() if value is not None}
            if len(complete) == len(values) and _follows_the_card(definition, complete, today):
                fits.append(CardBarcode(definition, complete))
    return fits[0] if len(fits) == 1 else None


def read_barcode(
    page: Gray, card: FoundCard, definitions: Sequence[FormDefinition], today: Context
) -> CardBarcode | None:
    """The card's barcode, whichever way up it lies. None: none there, unreadable or unknown."""
    formats = zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.PDF417)
    page_def = definitions[0].page(1)
    for dpi in READ_DPIS:
        image = np.ascontiguousarray(straighten(page, card.homography, page_def, dpi))
        symbols = zxingcpp.read_barcodes(image, formats=formats)
        if symbols:
            return parse(symbols[0].bytes, definitions, today) if len(symbols) == 1 else None
    return None
