"""Export formats: canonical JSON and CSV (ADR 0032). Synthetic values only."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta

import pytest

from ocricr.core.ids import DocumentId, TenantId, UserId
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import (
    Classification,
    DocumentResult,
    FieldResult,
    FinalValue,
    HumanActor,
    RuleActor,
    StateChange,
)
from ocricr.export.api import FIXED_COLUMNS, FormatError, to_csv, to_json
from ocricr.export.results import slug

T0 = datetime(2026, 11, 29, 9, 0, tzinfo=UTC)
USER = UserId.new()
CHAIN = [
    DocumentState.RECEIVED,
    DocumentState.PREPROCESSED,
    DocumentState.CLASSIFIED,
    DocumentState.EXTRACTED,
    DocumentState.IN_REVIEW,
    DocumentState.VERIFIED,
]


def final(name: str, value: str | bool | None, mark: str | None = None) -> FieldResult:
    return FieldResult(
        name=name,
        state=FieldState.FINAL,
        final=FinalValue(
            value=value,
            normalized=value,
            produced_by=HumanActor(user_id=USER) if mark is None else RuleActor(rule="agreement"),
            at=T0,
            mark=mark,  # type: ignore[arg-type]
        ),
    )


def result(*fields: FieldResult) -> DocumentResult:
    history = tuple(
        StateChange(from_state=a, to_state=b, at=T0 + timedelta(seconds=i))
        for i, (a, b) in enumerate(zip([None, *CHAIN[:-1]], CHAIN, strict=True))
    )
    return DocumentResult(
        schema_version="0.1.0",
        document_id=DocumentId.new(),
        tenant_id=TenantId.new(),
        state=DocumentState.VERIFIED,
        history=history,
        classification=Classification(
            form_id="demo_bank.aof", form_version="1.0.0", confidence=1.0, method="template"
        ),
        fields=fields,
    )


DOC = result(
    final("applicant_name", "রহিম উদ্দিন"),
    final("nid_number", "1990123456789"),
    final("service_sms_alerts", True),
    final("email", None, "empty"),
    final("remarks", '=HYPERLINK("x")'),
    final("balance", "-500"),
)


def rows(body: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(body.decode("utf-8-sig"), newline="")))


def test_json_is_the_canonical_result_and_deterministic() -> None:
    first, again = to_json(DOC), to_json(DOC)
    assert first.body == again.body
    assert first.sha256 == again.sha256
    assert first.content_type == "application/json"
    assert first.extension == "json"
    parsed = DocumentResult.model_validate(json.loads(first.body))
    assert parsed == DOC
    assert "রহিম".encode() in first.body  # UTF-8, not \u escapes
    assert b"\n" not in first.body
    assert b": " not in first.body


def test_csv_has_fixed_columns_then_fields_in_form_order() -> None:
    order = [f.name for f in DOC.fields]
    payload = to_csv(DOC, (), order)
    header, row = rows(payload.body)
    assert header == [*FIXED_COLUMNS, *order]
    assert row[:3] == [str(DOC.document_id), "demo_bank.aof", "1.0.0"]
    assert row[3] == (T0 + timedelta(seconds=5)).isoformat()
    assert row[4:] == ["রহিম উদ্দিন", "1990123456789", "true", "", '=HYPERLINK("x")', "-500"]
    assert payload.body.endswith(b"\r\n")
    assert not payload.body.startswith(b"\xef\xbb\xbf")
    assert payload.content_type == "text/csv; charset=utf-8"


def test_csv_columns_choose_and_order_fields() -> None:
    header, row = rows(to_csv(DOC, ("nid_number", "applicant_name"), []).body)
    assert header[4:] == ["nid_number", "applicant_name"]
    assert row[4:] == ["1990123456789", "রহিম উদ্দিন"]


def test_csv_refuses_unknown_columns() -> None:
    with pytest.raises(FormatError) as refused:
        to_csv(DOC, ("no_such_field",), [])
    assert refused.value.code == "csv_column_unknown"


def test_excel_dialect_has_a_bom_and_neutralizes_formulas_but_not_numbers() -> None:
    body = to_csv(DOC, ("remarks", "balance", "applicant_name"), [], "excel").body
    assert body.startswith(b"\xef\xbb\xbf")
    _, row = rows(body)
    assert row[4:] == ['\'=HYPERLINK("x")', "-500", "রহিম উদ্দিন"]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("export_failed", "export_failed"),
        ("unexpected:TypeError", "unexpected.typeerror"),
        ("stage:review.route", "stage.review.route"),
        ("9lives", "x9lives"),
        ("::", "other"),
        ("a" * 80, "a" * 64),
    ],
)
def test_stored_codes_become_schema_slugs(code: str, expected: str) -> None:
    assert slug(code) == expected
