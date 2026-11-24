from datetime import UTC, datetime, timedelta
from enum import Enum

import pytest

from ocricr.core.ids import DocumentId
from ocricr.core.safe import (
    MAX_SAFE_INT,
    SafeStr,
    UnsafeValueError,
    check_safe_mapping,
    value_problem,
)


class Stage(Enum):
    PREPROCESS = "preprocess"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        0,
        MAX_SAFE_INT - 1,
        -(MAX_SAFE_INT - 1),
        3.5,
        Stage.PREPROCESS,
        DocumentId.new(),
        SafeStr("recognition.charbox:v1.2.0"),
        datetime(2026, 1, 1, tzinfo=UTC),
        timedelta(seconds=3),
        (1, 2, SafeStr("a")),
        [None, False],
        frozenset({1, 2}),
    ],
)
def test_safe_values(value: object) -> None:
    assert value_problem(value) is None


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("Md. Rahim", "plain str"),
        ("1234567890", "plain str"),
        (12345678901, "too large"),  # an 11-digit mobile number passed as int
        (-MAX_SAFE_INT, "too large"),
        (datetime(2026, 1, 1), "naive"),  # noqa: DTZ001
        (b"bytes", "bytes"),
        ({"a": 1}, "dict"),
        (["ok", 1], "sequence item"),
        (tuple(range(33)), "longer"),
        (object(), "object"),
    ],
)
def test_unsafe_values(value: object, reason: str) -> None:
    problem = value_problem(value)
    assert problem is not None
    assert reason in problem


@pytest.mark.parametrize(
    "text",
    ["", "has space", "name@example", "x" * 129, "nid_1990123456789", "01712345678", "দ্বিতীয়"],
)
def test_safestr_rejects_free_text_and_long_digit_runs(text: str) -> None:
    with pytest.raises(UnsafeValueError) as info:
        SafeStr(text)
    if text:
        assert text not in str(info.value)


def test_safestr_rejects_non_strings() -> None:
    with pytest.raises(UnsafeValueError):
        SafeStr(12)


@pytest.mark.parametrize("text", ["ok", "model:v2026.4.1", "a/b-c_d.e", "page_12345"])
def test_safestr_accepts_identifiers(text: str) -> None:
    assert SafeStr(text) == text


def test_check_safe_mapping_names_key_not_value() -> None:
    with pytest.raises(UnsafeValueError) as info:
        check_safe_mapping({"pages": 3, "customer_name": "Md. Rahim"})
    assert "customer_name" in str(info.value)
    assert "Rahim" not in str(info.value)


@pytest.mark.parametrize("key", ["", "Upper", "with space", "1st", "x" * 65, 7])
def test_check_safe_mapping_rejects_bad_keys(key: object) -> None:
    with pytest.raises(UnsafeValueError, match="snake_case"):
        check_safe_mapping({key: 1})  # type: ignore[dict-item]
