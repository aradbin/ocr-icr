import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel, ValidationError

from ocricr.core.clock import FakeClock
from ocricr.core.ids import DocumentId, EntityId, PageId, TenantId, uuid7


def test_uuid7_layout() -> None:
    value = uuid7(0x0123456789AB, bytes(range(10)))
    assert value.version == 7
    assert value.variant == uuid.RFC_4122
    assert value.int >> 80 == 0x0123456789AB


@pytest.mark.parametrize(("ms", "rand"), [(-1, bytes(10)), (1 << 48, bytes(10)), (0, bytes(9))])
def test_uuid7_rejects_bad_input(ms: int, rand: bytes) -> None:
    with pytest.raises(ValueError, match="UUIDv7"):
        uuid7(ms, rand)


def test_ids_are_time_ordered_across_milliseconds() -> None:
    clock = FakeClock()
    first = DocumentId.new(clock)
    clock.advance(timedelta(milliseconds=2))
    second = DocumentId.new(clock)
    assert first < second
    assert first.uuid.int >> 80 == int(clock.now().timestamp() * 1000) - 2


def test_text_round_trip_and_prefix() -> None:
    doc = DocumentId.new()
    text = str(doc)
    assert text.startswith("doc_")
    assert len(text) == 36
    assert DocumentId.parse(text) == doc
    assert repr(doc) == f"DocumentId('{text}')"


@pytest.mark.parametrize(
    "text",
    ["", "doc", "doc_", "pag_" + "0" * 32, "doc_" + "0" * 31, "doc_" + "G" * 32, "doc-" + "0" * 32],
)
def test_parse_rejects_malformed_or_wrong_type(text: str) -> None:
    with pytest.raises(ValueError, match="not a valid DocumentId") as info:
        DocumentId.parse(text)
    # The message is fixed text: user input is never echoed back.
    assert str(info.value) == "not a valid DocumentId (expected 'doc_<32 hex>')"


def test_types_do_not_compare_equal_across_entities() -> None:
    raw = uuid.uuid4()
    assert DocumentId(raw) != PageId(raw)
    assert DocumentId(raw) != raw
    assert len({DocumentId(raw), DocumentId(raw)}) == 1
    with pytest.raises(TypeError):
        _ = DocumentId(raw) < PageId(raw)  # type: ignore[operator]


def test_constructor_requires_uuid() -> None:
    with pytest.raises(TypeError, match=r"use \.parse"):
        DocumentId("doc_" + "0" * 32)  # type: ignore[arg-type]


def test_prefixes_must_be_unique_and_well_formed() -> None:
    with pytest.raises(TypeError, match="already used"):

        class Duplicate(EntityId):
            prefix = "doc"

    with pytest.raises(TypeError, match="three lowercase"):

        class BadPrefix(EntityId):
            prefix = "DOCS"


class _Model(BaseModel):
    tenant: TenantId
    document: DocumentId


def test_pydantic_round_trip() -> None:
    tenant, doc = TenantId.new(), DocumentId.new()
    model = _Model(tenant=tenant, document=doc)
    dumped = model.model_dump_json()
    assert str(doc) in dumped
    assert _Model.model_validate_json(dumped) == model
    assert _Model.model_validate({"tenant": str(tenant), "document": doc}).document == doc


def test_pydantic_rejects_wrong_entity_type() -> None:
    with pytest.raises(ValidationError):
        _Model.model_validate({"tenant": str(TenantId.new()), "document": str(PageId.new())})


def test_fake_clock_rules() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FakeClock(datetime(2026, 1, 1))  # noqa: DTZ001
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(ValueError, match="forward"):
        clock.advance(timedelta(seconds=-1))
