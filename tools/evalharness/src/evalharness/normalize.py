"""Provisional normalizers named in Form Definitions (collapse_whitespace, uppercase, lowercase,
digits_only, strip_spaces) and date normalization to ISO.

Used by the baselines and by label import until Phase 2 implements real normalizer plugins in
``ocricr.validation``. Ground truth always keeps the raw value, so normalized values can be
recomputed when the real plugins arrive.
"""

from __future__ import annotations

from ocricr.core.schemas.formdef import CharBoxesSpec, Charset, DateSpec, FieldDef


def normalize(field: FieldDef, raw: str) -> str | None:
    """Baseline-only versions of the normalizers named in the Form Definition."""
    text = raw
    for plugin in field.normalizers:
        if plugin.name == "collapse_whitespace":
            text = " ".join(text.split())
        elif plugin.name == "uppercase":
            text = text.upper()
        elif plugin.name == "lowercase":
            text = text.lower()
        elif plugin.name in {"digits_only", "strip_spaces"}:
            text = (
                "".join(text.split())
                if plugin.name == "strip_spaces"
                else "".join(c for c in text if c.isdigit())
            )
    if isinstance(field.spec, DateSpec):
        digits = "".join(c for c in text if c.isdigit())
        if len(digits) != 8:
            return digits or None
        return f"{digits[4:]}-{digits[2:4]}-{digits[:2]}"
    if isinstance(field.spec, CharBoxesSpec) and field.charset is Charset.LATIN_UPPER:
        text = " ".join(text.split())
    return text or None
