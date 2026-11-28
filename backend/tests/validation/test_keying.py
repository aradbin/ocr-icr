"""Keying constraints derived from the Form Definition (ADR 0030)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ocricr.core.schemas.formdef import FieldDef, FormDefinition, load_form_definition
from ocricr.validation.api import InputKind, KeyingError, keying_rules, prepare

FORM: FormDefinition = load_form_definition(
    Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "form.yaml"
)


def field(name: str) -> FieldDef:
    return FORM.field(name)


def bengali(spec: dict[str, Any], charset: str = "digits") -> FieldDef:
    return FieldDef.model_validate(
        {
            "name": "x",
            "label": {"en": "X"},
            "page": 1,
            "region": {"x": 1, "y": 1, "width": 50, "height": 5},
            "spec": spec,
            "script": "bengali",
            "charset": charset,
            "pii": "none",
        }
    )


@pytest.mark.parametrize(
    ("name", "keyed", "written", "base"),
    [
        ("applicant_name", "  md. rahim uddin ", "MD. RAHIM UDDIN", "MD. RAHIM UDDIN"),
        ("nid_number", "1990123456789", "1990123456789", "1990123456789"),
        ("date_of_birth", "05/03/1990", "05031990", "1990-03-05"),
        ("date_of_birth", "05031990", "05031990", "1990-03-05"),
        ("date_of_birth", "5-3-1990".replace("5-3", "05-03"), "05031990", "1990-03-05"),
        ("gender", "female", "female", "female"),
        ("service_sms_alerts", True, True, True),
        ("applicant_signature", False, False, False),
        ("email", "Rahim@Example.COM", "Rahim@Example.COM", "Rahim@Example.COM"),
    ],
)
def test_values_are_prepared(name: str, keyed: object, written: object, base: object) -> None:
    prepared = prepare(field(name), keyed)
    assert (prepared.written, prepared.base) == (written, base)


@pytest.mark.parametrize(
    ("name", "keyed", "code"),
    [
        ("nid_number", "19901234567890123456", "too_long"),
        ("nid_number", "1990 1234", "charset"),
        ("nid_number", "199O123456789", "charset"),
        ("applicant_name", "RAHIM 2", "charset"),
        ("applicant_name", "   ", "value_missing"),
        ("applicant_name", "RAHIM‮UDDIN", "invalid_character"),
        ("applicant_name", "RAHIM\x00", "invalid_character"),
        ("applicant_name", 5, "value_type"),
        ("date_of_birth", "31/02/1990", "date_invalid"),
        ("date_of_birth", "01/01/1850", "date_invalid"),
        ("date_of_birth", "1/3/90", "date_format"),
        ("date_of_birth", "1990-03-05", "date_invalid"),
        ("gender", "other", "option_unknown"),
        ("gender", True, "value_type"),
        ("service_sms_alerts", "yes", "value_type"),
    ],
)
def test_constraint_violations_are_refused(name: str, keyed: object, code: str) -> None:
    with pytest.raises(KeyingError) as caught:
        prepare(field(name), keyed)
    assert caught.value.code == code


def test_rules_for_the_ui() -> None:
    nid = keying_rules(field("nid_number"))
    assert (nid.kind, nid.pattern, nid.max_length) == (InputKind.TEXT, "^[0-9]*$", 17)
    name = keying_rules(field("applicant_name"))
    assert name.uppercase
    assert name.max_length == 30
    assert keying_rules(field("gender")).options == ("male", "female", "third_gender")
    assert keying_rules(field("date_of_birth")).kind is InputKind.DATE
    assert keying_rules(field("kyc_verified")).kind is InputKind.FLAG


def test_text_is_nfc_composed() -> None:
    line = bengali({"type": "text_line", "max_length": 20}, charset="any")
    assert prepare(line, "\u0995\u09c7\u09be").written == "\u0995\u09cb"  # ক + ে + া = কো


def test_bengali_script_fields_accept_bengali_digits() -> None:
    boxes = bengali({"type": "char_boxes", "count": 5})
    assert prepare(boxes, "১২৩45").written == "১২৩45"
    latin = field("nid_number")
    with pytest.raises(KeyingError, match="charset"):
        prepare(latin, "১২৩")


@given(st.text(max_size=40))
def test_accepted_text_never_holds_control_or_bidi_characters(text: str) -> None:
    for name in ("branch_name", "applicant_name", "nid_number"):
        try:
            prepared = prepare(field(name), text)
        except KeyingError:
            continue
        assert isinstance(prepared.written, str)
        assert not any(ord(c) < 32 or 0x202A <= ord(c) <= 0x202E for c in prepared.written)
        assert len(prepared.written) <= (keying_rules(field(name)).max_length or 0)


@given(st.dates(), st.sampled_from(["/", "-", ".", " ", ""]))
def test_every_real_date_round_trips(day: object, sep: str) -> None:
    from datetime import date

    assert isinstance(day, date)
    if day.year < 1900:
        return
    keyed = sep.join([f"{day.day:02d}", f"{day.month:02d}", f"{day.year:04d}"])
    prepared = prepare(field("date_of_birth"), keyed)
    assert prepared.base == day.isoformat()
