import io
import json
import logging
import warnings
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import pytest

from ocricr.core import log as log_module
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.log import configure_logging, get_logger, is_strict
from ocricr.core.safe import SafeStr, UnsafeValueError
from ocricr.core.tenancy import tenant_scope

PII = "Md. Rahim Uddin 1990123456789"


class Stage(Enum):
    OCR = "ocr"


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    root = logging.getLogger()
    saved_handlers, saved_level, saved_strict = list(root.handlers), root.level, is_strict()
    buffer = io.StringIO()
    yield buffer
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in saved_handlers:
        root.addHandler(handler)
    root.setLevel(saved_level)
    log_module.set_strict(saved_strict)
    logging.captureWarnings(False)


def records(buffer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines()]


def test_structured_record(stream: io.StringIO) -> None:
    configure_logging(level="DEBUG", strict=True, stream=stream)
    doc = DocumentId.new()
    get_logger("ocricr.test").info(
        "document.received",
        document_id=doc,
        pages=3,
        stage=Stage.OCR,
        source=SafeStr("watched_folder"),
        took=timedelta(milliseconds=1500),
        at=datetime(2026, 1, 1, tzinfo=UTC),
        flags=frozenset({2, 1}),
    )
    (record,) = records(stream)
    assert record["event"] == "document.received"
    assert record["level"] == "info"
    assert record["logger"] == "ocricr.test"
    assert record["fields"] == {
        "document_id": str(doc),
        "pages": 3,
        "stage": "ocr",
        "source": "watched_folder",
        "took": 1.5,
        "at": "2026-01-01T00:00:00+00:00",
        "flags": [1, 2],
    }
    assert "tenant_id" not in record


def test_tenant_added_from_scope(stream: io.StringIO) -> None:
    configure_logging(strict=True, stream=stream)
    tenant = TenantId.new()
    with tenant_scope(tenant):
        get_logger("t").warning("x.y")
    assert records(stream)[0]["tenant_id"] == str(tenant)


def test_strict_mode_raises_without_leaking(stream: io.StringIO) -> None:
    configure_logging(strict=True, stream=stream)
    with pytest.raises(UnsafeValueError) as info:
        get_logger("t").info("field.extracted", value=PII)
    assert "Rahim" not in str(info.value)
    assert stream.getvalue() == ""


def test_production_mode_redacts(stream: io.StringIO) -> None:
    configure_logging(strict=False, stream=stream)
    get_logger("t").info("field.extracted", value=PII, nid=1990123456789, pages=2)
    output = stream.getvalue()
    assert "Rahim" not in output
    assert "1990123456789" not in output
    (record,) = records(stream)
    assert record["fields"] == {
        "value": "[redacted]",
        "nid": "[redacted]",
        "pages": 2,
        "redacted_fields": ["value", "nid"],
    }


@pytest.mark.parametrize("event", ["Document received", "doc {id}", "", "a..b", "x" * 129])
def test_event_names_must_be_constants(stream: io.StringIO, event: str) -> None:
    configure_logging(strict=False, stream=stream)
    with pytest.raises(UnsafeValueError):
        get_logger("t").info(event)


def test_bad_keys_raise_in_every_mode(stream: io.StringIO) -> None:
    configure_logging(strict=False, stream=stream)
    with pytest.raises(UnsafeValueError):
        get_logger("t").info("x", **{"Bad Key": 1})


def test_exception_logs_type_and_frames_but_never_message(stream: io.StringIO) -> None:
    configure_logging(strict=True, stream=stream)

    def parse_nid() -> None:
        try:
            int(PII)
        except ValueError as exc:
            raise RuntimeError(f"could not parse {PII}") from exc

    try:
        parse_nid()
    except RuntimeError as exc:
        get_logger("t").error("stage.failed", exc=exc, attempt=1)
    output = stream.getvalue()
    assert "Rahim" not in output
    assert "1990123456789" not in output
    (record,) = records(stream)
    assert record["exception"]["type"] == "builtins.RuntimeError"
    assert record["exception"]["caused_by"] == ["builtins.ValueError"]
    assert any(f["function"] == "parse_nid" for f in record["exception"]["frames"])


def test_external_records_drop_arguments(stream: io.StringIO) -> None:
    configure_logging(strict=True, stream=stream)
    logging.getLogger("some.library").warning("could not open %s", PII)
    (record,) = records(stream)
    assert record["event"] == "external"
    assert record["template"] == "could not open %s"
    assert "Rahim" not in stream.getvalue()


def test_external_templates_dropped_in_production(stream: io.StringIO) -> None:
    configure_logging(strict=False, stream=stream)
    logging.getLogger("some.library").warning(f"could not open {PII}")
    logging.getLogger("some.library").warning(ValueError(PII))
    assert "Rahim" not in stream.getvalue()
    assert all("template" not in r for r in records(stream))


def test_external_exception_message_dropped(stream: io.StringIO) -> None:
    configure_logging(strict=True, stream=stream)
    try:
        raise KeyError(PII)
    except KeyError:
        logging.getLogger("lib").exception("lookup failed")
    assert "Rahim" not in stream.getvalue()
    assert records(stream)[0]["exception"]["type"] == "builtins.KeyError"


def test_warnings_are_captured_without_text(stream: io.StringIO) -> None:
    configure_logging(strict=False, stream=stream)
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn(PII, UserWarning, stacklevel=1)
    assert "Rahim" not in stream.getvalue()


def test_level_filtering_skips_work(stream: io.StringIO) -> None:
    configure_logging(level="WARNING", strict=True, stream=stream)
    get_logger("t").info("ignored", value=PII)  # filtered before validation
    assert stream.getvalue() == ""


def test_unexpected_objects_serialize_as_type_names() -> None:
    assert log_module.type_name(object()) == "<object>"


def test_debug_level(stream: io.StringIO) -> None:
    configure_logging(level="DEBUG", strict=True, stream=stream)
    get_logger("t").debug("cache.miss", hits=0)
    assert records(stream)[0]["level"] == "debug"
