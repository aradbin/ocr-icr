"""Export formats (Phase 1 plan §5.15; ADR 0032).

- **JSON:** the canonical ``DocumentResult``, UTF-8, keys sorted, no insignificant whitespace, so
  the same document always gives the same bytes (and the same SHA-256 in its receipts).
- **CSV:** RFC 4180 (UTF-8, CRLF, quotes doubled), a header and one row per document. The first
  columns are ``document_id``, ``form_id``, ``form_version`` and ``verified_at``; then the
  destination's field columns (every field in Form Definition order if none are configured),
  each the field's final normalized value. A marked field is empty; checkboxes are ``true`` or
  ``false``.
- **CSV ``excel`` dialect:** for files people open in a spreadsheet: a UTF-8 byte-order mark
  (Bangla text reads correctly) and cells that start like a formula (``=``, ``+``, ``-``, ``@``,
  tab, carriage return) get a leading apostrophe, unless they are plain numbers (CSV injection).
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Sequence
from datetime import datetime
from typing import Final, Literal

from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.schemas.result import DocumentResult
from ocricr.export.interface import Payload

FIXED_COLUMNS: Final = ("document_id", "form_id", "form_version", "verified_at")
_FORMULA: Final = ("=", "+", "-", "@", "\t", "\r")
_NUMBER: Final = re.compile(r"^[+-]?\d+(?:[.,]\d+)*$")


class FormatError(ValueError):
    """The destination's settings don't fit the document (a constant ``code``)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def to_json(result: DocumentResult) -> Payload:
    data = result.model_dump(mode="json")
    body = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return Payload.of(body.encode("utf-8"), "application/json", "json")


def verified_at(result: DocumentResult) -> datetime | None:
    """When the document was (last) verified."""
    times = [c.at for c in result.history if c.to_state is DocumentState.VERIFIED]
    return times[-1] if times else None


def _cell(value: str | bool | None, excel: bool) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if excel and value.startswith(_FORMULA) and not _NUMBER.fullmatch(value):
        return "'" + value
    return value


def to_csv(
    result: DocumentResult,
    columns: Sequence[str],
    field_order: Sequence[str],
    dialect: Literal["plain", "excel"] = "plain",
) -> Payload:
    """``columns`` as configured (empty: ``field_order``, the Form Definition's fields)."""
    names = list(columns) or list(field_order)
    finals = {f.name: f.final for f in result.fields}
    unknown = [n for n in names if n not in finals]
    if unknown:
        raise FormatError("csv_column_unknown")
    classification = result.classification
    at = verified_at(result)
    excel = dialect == "excel"
    row = [
        str(result.document_id),
        "" if classification is None else classification.form_id,
        "" if classification is None else classification.form_version,
        "" if at is None else at.isoformat(),
    ]
    for name in names:
        final = finals[name]
        row.append(_cell(None if final is None else final.normalized, excel))
    out = io.StringIO(newline="")
    writer = csv.writer(out, dialect="excel", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([*FIXED_COLUMNS, *names])
    writer.writerow(row)
    body = out.getvalue().encode("utf-8")
    if excel:
        body = b"\xef\xbb\xbf" + body
    return Payload.of(body, "text/csv; charset=utf-8", "csv")
