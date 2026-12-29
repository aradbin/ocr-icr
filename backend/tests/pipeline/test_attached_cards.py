"""Whose card is it, and what does it say? (docs/plans/nid-cards.md, step 5)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.core.schemas.result import ComponentRef
from ocricr.pipeline import attached_cards
from ocricr.pipeline.attached_cards import (
    CardPage,
    CardReading,
    CardSource,
    CardState,
    likeness,
    read_attached_cards,
    same_value,
)
from ocricr.pipeline.card_barcode import CardBarcode
from ocricr.pipeline.card_text import CARD_DPI, CardFront, CardValue
from ocricr.pipeline.cards import FoundCard
from ocricr.pipeline.quality import Gray, normalize
from ocricr.recognition.api import Reading
from synthgen.cards import generate_card, load_card
from synthgen.fonts import REPO_ROOT
from synthgen.scan import PROFILES

SMART, LAMINATED = (
    load_form_definition(REPO_ROOT / "cards" / name / "form.yaml")
    for name in ("nid-smart", "nid-laminated")
)
FORM = load_form_definition(REPO_ROOT / "forms" / "demo-aof" / "form.yaml")
ONE_PERSON = FORM.model_copy(
    update={"fields": tuple(f for f in FORM.fields if f.group != "nominee")}
)
TODAY = date(2026, 1, 15)
SCALE = CARD_DPI / 25.4
STRAIGHT = np.diag([SCALE, SCALE, 1.0])
RINA = {"name_en": "RINA DAS", "date_of_birth": "01011970", "nid_number": "1970123456789"}
KARIM = {"name_en": "MD. KARIM", "date_of_birth": "01011970", "nid_number": "5550001112223"}
WRITTEN = {
    "applicant_name": "RINA DA5",
    "nid_number": "1970123456789",
    "nominee_name": "MD KARM",
    "nominee_nid_number": "5550001112228",
}


class NeverReads:
    component = ComponentRef(name="none", version="1")

    def read(self, image: Gray, allowed: str, *, uppercase: bool) -> Reading:
        raise AssertionError


type Side = CardFront | CardBarcode


def front(values: dict[str, str], definition: FormDefinition = LAMINATED) -> CardFront:
    read = {name: CardValue(value, 0.9) for name, value in values.items()}
    return CardFront(definition, STRAIGHT, 3, read)


def back(values: dict[str, str], definition: FormDefinition = LAMINATED) -> CardBarcode:
    return CardBarcode(definition, values)


def results(
    monkeypatch: pytest.MonkeyPatch,
    *sides: Side,
    form: FormDefinition = FORM,
    written: dict[str, str] | None = None,
) -> dict[str, CardReading]:
    """One attachment page per side."""
    pages = [CardPage(np.full((700, 1100), i, np.uint8), CARD_DPI) for i in range(len(sides) or 1)]

    def side(page: Gray, kind: type) -> object:
        found = sides[page[0, 0]]
        return found if isinstance(found, kind) else None

    card = FoundCard(STRAIGHT, 1.0, 1.0, bool(sides))
    monkeypatch.setattr(attached_cards, "find_cards", lambda page, dpi: [card])
    monkeypatch.setattr(attached_cards, "read_barcode", lambda page, *_: side(page, CardBarcode))
    monkeypatch.setattr(attached_cards, "read_front", lambda page, *_: side(page, CardFront))
    readings = read_attached_cards(
        pages, form, [SMART, LAMINATED], NeverReads(), written or {}, TODAY
    )
    return {r.field_name: r for r in readings}


def test_two_cards_go_to_the_two_people(monkeypatch: pytest.MonkeyPatch) -> None:
    for sides in (
        (front(RINA), back(RINA), front(KARIM)),
        (back(KARIM), front(KARIM), front(RINA)),
    ):
        read = results(monkeypatch, *sides, written=WRITTEN)
        assert {r.state for r in read.values()} == {CardState.READ}
        assert read["applicant_name"].values == ("RINA DAS",)
        assert read["nominee_name"].values == ("MD. KARIM",)
        # The old number is written with or without the year of birth in front.
        assert read["nominee_nid_number"].values == ("5550001112223", "19705550001112223")
    assert read["nominee_name"].source is CardSource.BOTH
    assert read["applicant_name"].source is CardSource.PRINT


def test_one_card_is_not_given_to_the_wrong_person(monkeypatch: pytest.MonkeyPatch) -> None:
    read = results(monkeypatch, front(KARIM), written=WRITTEN)
    assert read["nominee_name"].state is CardState.READ
    assert read["applicant_name"].state is CardState.NOT_FOUND


@pytest.mark.parametrize(
    "written", [{}, {"date_of_birth": "01011970"}, {"applicant_name": "ABDUL"}]
)
def test_unclear_handwriting_leaves_the_cards_unmatched(
    monkeypatch: pytest.MonkeyPatch, written: dict[str, str]
) -> None:
    read = results(monkeypatch, front(RINA), front(KARIM), written=written)
    assert {r.state for r in read.values()} == {CardState.UNMATCHED}
    assert all(not r.values and r.strip is None for r in read.values())


def test_one_person_and_one_card_need_no_handwriting(monkeypatch: pytest.MonkeyPatch) -> None:
    read = results(monkeypatch, back(RINA), form=ONE_PERSON)
    assert {r.state for r in read.values()} == {CardState.READ}
    assert {r.source for r in read.values()} == {CardSource.BARCODE}
    assert all(r.strip is None for r in read.values())  # nothing printed to show


def test_print_against_barcode(monkeypatch: pytest.MonkeyPatch) -> None:
    misread = {**RINA, "nid_number": "1970123456780"}
    read = results(monkeypatch, front(misread), back(RINA), form=ONE_PERSON)
    assert read["nid_number"].state is CardState.CONFLICT
    assert read["nid_number"].values == ()
    assert read["nid_number"].strip is not None
    assert read["applicant_name"].state is CardState.READ


def test_birth_year_in_a_long_number(monkeypatch: pytest.MonkeyPatch) -> None:
    good = {**RINA, "nid_number": "19701234567890123"}
    read = results(monkeypatch, front(good), form=ONE_PERSON)
    assert read["nid_number"].values == ("19701234567890123", "1234567890123")
    bad = {**RINA, "nid_number": "19711234567890123"}
    read = results(monkeypatch, front(bad), form=ONE_PERSON)
    assert read["nid_number"].state is CardState.CONFLICT
    assert read["date_of_birth"].state is CardState.CONFLICT


def test_a_value_that_breaks_the_cards_rules_is_not_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    values = {**RINA, "nid_number": "123456", "date_of_birth": "01012030"}
    read = results(monkeypatch, front(values), form=ONE_PERSON)
    assert read["nid_number"].state is CardState.UNREADABLE
    assert read["date_of_birth"].state is CardState.UNREADABLE
    assert read["nid_number"].strip is not None  # a person can still look


def test_a_smart_card_also_states_the_old_number(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {**RINA, "nid_number": "1234567890", "old_nid_number": "19701234567890123"}
    read = results(monkeypatch, back(values, SMART), form=ONE_PERSON)
    assert read["nid_number"].values == ("1234567890", "19701234567890123", "1234567890123")


def test_nothing_attached_or_nothing_found(monkeypatch: pytest.MonkeyPatch) -> None:
    assert {r.state for r in results(monkeypatch).values()} == {CardState.NOT_FOUND}
    assert read_attached_cards([], FORM, [SMART], None, {}, TODAY) == []


def test_values_do_not_show_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    read = results(monkeypatch, front(RINA), form=ONE_PERSON)
    assert "RINA" not in repr(read)
    assert "1970" not in repr(read)


@pytest.mark.parametrize("definition", [SMART, LAMINATED], ids=["smart", "laminated"])
def test_a_strip_never_shows_the_photo(definition: FormDefinition) -> None:
    photo = definition.field("photo").region
    for name in ("name_en", "date_of_birth", "nid_number"):
        field = definition.field(name)
        shown = attached_cards._around(field.region, definition.page(1).size_mm)
        apart = shown.x >= photo.x + photo.width or shown.y >= photo.y + photo.height
        assert apart, name


def test_likeness() -> None:
    assert likeness("RINA DAS", "rina das") == 1
    assert likeness("12345", "12395") == pytest.approx(0.8)
    assert likeness("", "x") == 0
    assert same_value("MD. RAHIM", "Md Rahim")
    assert not same_value("RAHIM", "RAHIMA")


def test_a_real_barcode_reaches_the_form() -> None:
    item = generate_card(
        load_card(REPO_ROOT / "cards" / "nid-smart"), 1, 5, PROFILES["typical"], "scan"
    )
    scan = item.pages[0]
    page = CardPage(normalize(np.asarray(scan.image), scan.dpi), scan.dpi)
    readings = read_attached_cards([page], ONE_PERSON, [SMART, LAMINATED], None, {}, TODAY)
    read = {r.field_name: r for r in readings}
    assert read["nid_number"].values[0] == item.values["nid_number"].normalized
    assert read["applicant_name"].values[0].upper() == item.values["name_en"].normalized
