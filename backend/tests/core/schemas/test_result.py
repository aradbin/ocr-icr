import json
import unicodedata
from typing import Any

import pytest
from pydantic import ValidationError

from ocricr.core.schemas.lifecycle import DocumentState, FieldState, InvalidTransitionError
from ocricr.core.schemas.result import DocumentResult, FieldResult

from .conftest import FIXTURES


@pytest.fixture
def data() -> dict[str, Any]:
    loaded = json.loads((FIXTURES / "document-result.json").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def build(data: dict[str, Any]) -> DocumentResult:
    return DocumentResult.model_validate(data)


def test_fixture_round_trips(data: dict[str, Any]) -> None:
    result = build(data)
    assert result.state is DocumentState.IN_REVIEW
    nid = next(f for f in result.fields if f.name == "nid_number")
    assert nid.state is FieldState.FINAL
    assert nid.final is not None
    assert nid.final.produced_by.kind == "human"
    again = DocumentResult.model_validate_json(result.model_dump_json())
    assert again == result


def _field(data: dict[str, Any], name: str) -> dict[str, Any]:
    return next(f for f in data["fields"] if f["name"] == name)


def test_values_are_nfc_normalized(data: dict[str, Any]) -> None:
    decomposed = unicodedata.normalize("NFD", "রহিম")
    _field(data, "nid_number")["candidates"][0]["value"] = decomposed
    _field(data, "nid_number")["candidates"][0]["confidence"] = 0.95
    value = build(data).fields[0].candidates[0].value
    assert value == unicodedata.normalize("NFC", decomposed)


def test_verified_document_needs_final_fields(data: dict[str, Any]) -> None:
    data["state"] = "verified"
    data["history"].append(
        {"from_state": "in_review", "to_state": "verified", "at": "2026-01-05T09:04:00Z"}
    )
    with pytest.raises(ValidationError, match="every field"):
        build(data)
    data["fields"] = [_field(data, "nid_number")]
    assert build(data).state is DocumentState.VERIFIED


def test_history_transitions_are_checked(data: dict[str, Any]) -> None:
    data["history"].append(
        {"from_state": "in_review", "to_state": "exported", "at": "2026-01-05T09:05:00Z"}
    )
    data["state"] = "exported"
    with pytest.raises((ValidationError, InvalidTransitionError)):
        build(data)


def _mutations() -> list[tuple[str, Any]]:
    def rejected_without_reason(d: dict[str, Any]) -> None:
        d["history"].append(
            {"from_state": "in_review", "to_state": "rejected", "at": "2026-01-05T09:05:00Z"}
        )
        d["state"] = "rejected"

    def broken_chain(d: dict[str, Any]) -> None:
        d["history"][2]["from_state"] = "received"

    def state_not_last(d: dict[str, Any]) -> None:
        d["state"] = "extracted"

    def history_out_of_order(d: dict[str, Any]) -> None:
        d["history"][1]["at"] = "2025-12-31T00:00:00Z"

    def naive_timestamp(d: dict[str, Any]) -> None:
        d["history"][0]["at"] = "2026-01-05T09:00:00"

    def candidates_unsorted(d: dict[str, Any]) -> None:
        _field(d, "nid_number")["candidates"].reverse()

    def final_without_value(d: dict[str, Any]) -> None:
        del _field(d, "nid_number")["final"]

    def value_outside_final(d: dict[str, Any]) -> None:
        _field(d, "applicant_name")["final"] = _field(d, "nid_number")["final"]

    def auto_accept_without_candidate(d: dict[str, Any]) -> None:
        _field(d, "sms_banking")["candidates"] = []

    def unknown_page(d: dict[str, Any]) -> None:
        _field(d, "nid_number")["location"]["page_id"] = "pag_" + "f" * 32

    def duplicate_page(d: dict[str, Any]) -> None:
        d["pages"][1]["page_id"] = d["pages"][0]["page_id"]

    def duplicate_field(d: dict[str, Any]) -> None:
        d["fields"].append(d["fields"][2])

    def form_page_on_blank(d: dict[str, Any]) -> None:
        d["pages"][1]["form_page"] = 2

    def wrong_id_type(d: dict[str, Any]) -> None:
        d["document_id"] = "pag_" + "0" * 32

    def confidence_above_one(d: dict[str, Any]) -> None:
        _field(d, "sms_banking")["confidence"] = 1.5

    def stage_ends_before_start(d: dict[str, Any]) -> None:
        d["stages"][0]["finished_at"] = "2026-01-05T08:00:00Z"

    def homography_wrong_size(d: dict[str, Any]) -> None:
        d["pages"][0]["alignment"]["homography"] = [1.0, 0.0, 0.0, 1.0]

    def unknown_actor(d: dict[str, Any]) -> None:
        d["history"][-1]["actor"] = {"kind": "vendor", "id": "x"}

    def bad_schema_version(d: dict[str, Any]) -> None:
        d["schema_version"] = "0.2.0"

    return [
        (f.__name__, f)
        for f in [
            rejected_without_reason, broken_chain, state_not_last, history_out_of_order,
            naive_timestamp, candidates_unsorted, final_without_value, value_outside_final,
            auto_accept_without_candidate, unknown_page, duplicate_page, duplicate_field,
            form_page_on_blank, wrong_id_type, confidence_above_one, stage_ends_before_start,
            homography_wrong_size, unknown_actor, bad_schema_version,
        ]
    ]  # fmt: skip


@pytest.mark.parametrize(("name", "mutate"), _mutations())
def test_invalid_results_rejected(data: dict[str, Any], name: str, mutate: Any) -> None:
    mutate(data)
    with pytest.raises((ValidationError, InvalidTransitionError)):
        build(data)


def test_field_result_minimal() -> None:
    field = FieldResult(name="x", state=FieldState.NEEDS_REVIEW)
    assert field.candidates == ()
