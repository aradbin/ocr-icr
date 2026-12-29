"""Normalizer, validator and cross-field plugins (ADR 0030)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.validation.api import (
    Context,
    check_plugins,
    cross_field_warnings,
    nid_forms,
    normalize,
    prepare,
    warnings,
)

FORM: FormDefinition = load_form_definition(
    Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "form.yaml"
)
TODAY = Context(today=date(2026, 11, 28))


def normalized(name: str, keyed: object) -> object:
    field = FORM.field(name)
    return normalize(field, prepare(field, keyed).base)


@pytest.mark.parametrize(
    ("name", "keyed", "expected"),
    [
        ("father_name", "  Abdul   karim ", "ABDUL KARIM"),
        ("nid_number", "1990123456789", "1990123456789"),
        ("email", "Rahim@Example.COM", "rahim@example.com"),
        ("date_of_birth", "05/03/1990", "1990-03-05"),
        ("service_sms_alerts", True, True),
    ],
)
def test_normalizers(name: str, keyed: object, expected: object) -> None:
    assert normalized(name, keyed) == expected


def test_digits_only_maps_bengali_digits_to_ascii() -> None:
    from ocricr.validation.plugins import NORMALIZERS

    assert NORMALIZERS["digits_only"]("০১৭-১২ 34") == "01712" + "34"


@pytest.mark.parametrize(
    ("name", "keyed", "failed"),
    [
        ("nid_number", "1990123456789", ()),
        ("nid_number", "12345", ("nid_format",)),
        ("mobile_number", "01712345678", ()),
        ("mobile_number", "01212345678", ("bd_mobile_format",)),
        ("email", "rahim@example.com", ()),
        ("email", "rahim at example", ("email_format",)),
        ("date_of_birth", "05/03/1990", ()),
        ("date_of_birth", "05/03/2030", ("not_in_future",)),
        ("nominee_share_percent", "100", ()),
        ("nominee_share_percent", "101", ("integer_range",)),
        ("initial_deposit", "0", ("positive_amount",)),
    ],
)
def test_validators_warn(name: str, keyed: object, failed: tuple[str, ...]) -> None:
    field = FORM.field(name)
    assert warnings(field, normalized(name, keyed), TODAY) == failed  # type: ignore[arg-type]


def test_absent_values_are_not_validated() -> None:
    assert warnings(FORM.field("nid_number"), None, TODAY) == ()


@pytest.mark.parametrize(
    ("values", "failed"),
    [
        ({"date_of_birth": "2000-11-28", "application_date": "2018-11-28"}, ()),
        (
            {"date_of_birth": "2000-11-29", "application_date": "2018-11-28"},
            ("applicant_is_adult",),
        ),
        ({"date_of_birth": None, "application_date": "2018-11-28"}, ()),
        (
            {"nid_number": "1990123456789", "nominee_nid_number": "1990123456789"},
            ("nominee_is_not_applicant",),
        ),
        ({"nid_number": "1990123456789", "nominee_nid_number": None}, ()),
        ({"nid_number": "19901234567890123", "date_of_birth": "1990-03-05"}, ()),
        (
            {"nid_number": "19911234567890123", "date_of_birth": "1990-03-05"},
            ("applicant_nid_has_birth_year",),
        ),
    ],
)
def test_cross_field_rules(values: dict[str, str | None], failed: tuple[str, ...]) -> None:
    assert cross_field_warnings(FORM, values, TODAY) == failed


def test_ways_to_write_an_old_nid_number() -> None:
    assert nid_forms("1234567890123", "1990-03-05") == ("1234567890123", "19901234567890123")
    assert nid_forms("19901234567890123", None) == ("19901234567890123", "1234567890123")
    assert nid_forms("1234567890123", None) == ("1234567890123",)
    assert nid_forms("1234567890", "1990-03-05") == ("1234567890",)


@pytest.mark.parametrize("card", ["nid-smart", "nid-laminated"])
def test_the_card_definitions_name_only_known_plugins(card: str) -> None:
    folder = Path(__file__).resolve().parents[3] / "cards" / card
    assert check_plugins(load_form_definition(folder / "form.yaml")) == []


def test_the_demo_form_names_only_known_plugins() -> None:
    assert check_plugins(FORM) == []


def test_unknown_plugins_and_bad_parameters_are_reported() -> None:
    data = FORM.model_dump(mode="json")
    fields = {f["name"]: f for f in data["fields"]}
    fields["nid_number"]["validators"] = [{"name": "nid_format", "params": {"lengths": []}}]
    fields["email"]["normalizers"] = [{"name": "titlecase"}]
    fields["mobile_number"]["validators"] = [{"name": "luhn"}]
    data["cross_field_rules"] = [
        {
            "id": "r1",
            "validator": {"name": "min_age", "params": {"years": 18}},
            "fields": ["nid_number", "email", "mobile_number"],
        },
        {"id": "r2", "validator": {"name": "older_than"}, "fields": ["nid_number", "email"]},
    ]
    problems = check_plugins(FormDefinition.model_validate(data))
    assert problems == [
        "nid_number.validators: invalid parameters for 'nid_format'",
        "mobile_number.validators: unknown plugin 'luhn'",
        "email.normalizers: unknown plugin 'titlecase'",
        "cross_field_rules.r1: needs 2 fields",
        "cross_field_rules.r2: unknown plugin 'older_than'",
    ]


@given(st.text(max_size=60))
def test_normalizing_twice_changes_nothing(text: str) -> None:
    for name in ("father_name", "nid_number", "email"):
        field = FORM.field(name)
        once = normalize(field, text)
        assert normalize(field, once) == once
