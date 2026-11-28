"""Keying constraints derived from the Form Definition (Phase 1 plan §5.14; ADR 0030).

What an operator may submit for a field, checked on the server for every review action and offered
to the UI (``keying_rules``) so input is constrained while typing:

- text (char boxes, text lines): NFC, the field's charset, at most the box count or maximum length;
  upper-case charsets are upper-cased;
- dates: ``dd/mm/yyyy`` (separators optional) and a real Gregorian date; written as ``ddmmyyyy``,
  normalized to ISO ``yyyy-mm-dd``;
- radio groups: one of the option values; checkboxes, signatures and photos: true or false
  (ticked; present).

"Illegible" and "empty" are marks, not values; they are handled by the review workflow.
These checks are hard: a value that breaks them can't be submitted. Named validators only warn
(``plugins``).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Final

from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    Charset,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    PresenceSpec,
    RadioGroupSpec,
    Script,
    TextLineSpec,
)

MAX_TEXT: Final = 2000
_BENGALI_DIGITS: Final = "০১২৩৪৫৬৭৮৯"
# Control characters, and bidirectional overrides that can make a value display differently
# from what it contains.
_FORBIDDEN: Final = re.compile(r"[\x00-\x1f\x7f-\x9f‎‏‪-‮⁦-⁩]")
_DATE_SEPARATORS: Final = re.compile(r"[\s/.\-]")


class Mark(StrEnum):
    ILLEGIBLE = "illegible"
    EMPTY = "empty"


class InputKind(StrEnum):
    TEXT = "text"
    DATE = "date"
    CHOICE = "choice"
    FLAG = "flag"
    """Checkbox (ticked) or presence (signature, photo present)."""


class KeyingError(ValueError):
    """The value breaks a keying constraint; ``code`` is a constant for the UI and logs."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _charset_pattern(charset: Charset | None, script: Script) -> str:
    digits = "0-9" + (_BENGALI_DIGITS if script in (Script.BENGALI, Script.MIXED) else "")
    match charset:
        case Charset.DIGITS:
            return f"^[{digits}]*$"
        case Charset.LATIN_UPPER:
            return r"^[A-Z .'\-]*$"
        case Charset.LATIN_UPPER_DIGITS:
            return rf"^[A-Z{digits} .'\-/]*$"
        case Charset.LATIN_TEXT:
            return rf"^[A-Za-z{digits} .,'\-/&()#:;@+]*$"
        case _:
            return r"^[^\x00-\x1f\x7f]*$"


@dataclass(frozen=True, slots=True)
class KeyingRules:
    """What the UI may accept for a field; the server enforces the same rules."""

    kind: InputKind
    pattern: str | None = None
    """JavaScript- and Python-compatible regular expression for text input."""
    max_length: int | None = None
    uppercase: bool = False
    options: tuple[str, ...] = ()


def keying_rules(field: FieldDef) -> KeyingRules:
    spec = field.spec
    if isinstance(spec, DateSpec):
        return KeyingRules(InputKind.DATE, pattern=r"^[0-9/.\- ]*$", max_length=10)
    if isinstance(spec, RadioGroupSpec):
        return KeyingRules(InputKind.CHOICE, options=tuple(o.value for o in spec.options))
    if isinstance(spec, CheckboxSpec | PresenceSpec):
        return KeyingRules(InputKind.FLAG)
    upper = field.charset in (Charset.LATIN_UPPER, Charset.LATIN_UPPER_DIGITS)
    if isinstance(spec, CharBoxesSpec):
        limit = spec.count
    elif isinstance(spec, TextLineSpec):
        limit = spec.max_length or MAX_TEXT
    else:  # pragma: no cover - the schema has no other field types
        raise KeyingError("field_type_unsupported")
    return KeyingRules(
        InputKind.TEXT,
        pattern=_charset_pattern(field.charset, field.script),
        max_length=limit,
        uppercase=upper,
    )


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise KeyingError("value_type")
    text = unicodedata.normalize("NFC", value)
    if _FORBIDDEN.search(text):
        raise KeyingError("invalid_character")
    return text


def _date(text: str) -> tuple[str, str]:
    digits = _DATE_SEPARATORS.sub("", text)
    if not re.fullmatch(r"[0-9]{8}", digits):
        raise KeyingError("date_format")
    day, month, year = int(digits[:2]), int(digits[2:4]), int(digits[4:])
    try:
        parsed = date(year, month, day)
    except ValueError:
        raise KeyingError("date_invalid") from None
    if year < 1900:
        raise KeyingError("date_invalid")
    return digits, parsed.isoformat()


@dataclass(frozen=True, slots=True)
class Prepared:
    written: str | bool
    """As written on the form, in canonical form (NFC; upper case for upper-case charsets)."""
    base: str | bool
    """The starting point for the field's normalizers (dates already ISO)."""


def prepare(field: FieldDef, value: object) -> Prepared:
    """Check a keyed value against the field's constraints; raises ``KeyingError``."""
    rules = keying_rules(field)
    if rules.kind is InputKind.FLAG:
        if not isinstance(value, bool):
            raise KeyingError("value_type")
        return Prepared(value, value)
    text = _text(value)
    if rules.kind is InputKind.CHOICE:
        if text not in rules.options:
            raise KeyingError("option_unknown")
        return Prepared(text, text)
    if rules.kind is InputKind.DATE:
        written, iso = _date(text)
        return Prepared(written, iso)
    text = text.strip()
    if rules.uppercase:
        text = text.upper()
    if not text:
        raise KeyingError("value_missing")  # empty is a mark, not a value
    if rules.max_length is not None and len(text) > rules.max_length:
        raise KeyingError("too_long")
    if rules.pattern is not None and not re.fullmatch(rules.pattern, text):
        raise KeyingError("charset")
    return Prepared(text, text)
