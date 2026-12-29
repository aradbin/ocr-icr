"""Reading card fronts with a scripted reader: no model is needed (docs/plans/nid-cards.md, step 3).

Each text is drawn as a bar whose width stands for it, so the reader below "reads" by measuring.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

import numpy as np
import pytest

from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.core.schemas.result import ComponentRef
from ocricr.pipeline.card_text import CardFront, _printed_date, print_lines, read_front
from ocricr.pipeline.cards import FoundCard
from ocricr.pipeline.quality import Gray
from ocricr.pipeline.registration import apply
from ocricr.recognition.api import Reading
from synthgen.fonts import REPO_ROOT

SMART, LAMINATED = (
    load_form_definition(REPO_ROOT / "cards" / name / "form.yaml")
    for name in ("nid-smart", "nid-laminated")
)
TODAY = date(2026, 1, 15)
PX = 300 / 25.4
OFFSET = (20.0, 30.0)
"""Where the card's top-left corner is on the page (mm)."""
CARD = FoundCard(
    np.array([[PX, 0, OFFSET[0] * PX], [0, PX, OFFSET[1] * PX], [0, 0, 1.0]]), 1.0, 1.0, True
)


class BarReader:
    """Reads a bar as the text whose number of millimetres it is wide."""

    component = ComponentRef(name="bars", version="1")

    def __init__(self, texts: Mapping[float, str]) -> None:
        self.texts = texts

    def read(self, image: Gray, allowed: str, *, uppercase: bool) -> Reading:
        columns = np.flatnonzero((image < 170).any(axis=0))
        width = 0.0 if not columns.size else (columns[-1] - columns[0] + 1) / PX
        near = min(self.texts, key=lambda w: abs(w - width))
        text = self.texts[near] if abs(near - width) < 0.4 else ""
        letters = [c for c in text if c in allowed]
        characters = ("", *dict.fromkeys(letters))
        rows = np.zeros((2 * len(letters) + 1, len(characters)), dtype=np.float32)
        rows[:, 0] = 1
        for i, c in enumerate(letters):
            rows[2 * i + 1, 0], rows[2 * i + 1, characters.index(c)] = 0.1, 0.9
        return Reading(characters, rows, np.linspace(0, 1, len(rows), dtype=np.float32))


def draw(
    form: FormDefinition,
    values: Mapping[str, str],
    *,
    move: tuple[float, float] = (0.0, 0.0),
    grey: int = 40,
    skip: tuple[str, ...] = (),
    upside_down: bool = False,
) -> tuple[Gray, BarReader]:
    """A page holding the card with its labels and ``values``, and a reader that knows the bars."""
    card = np.full((round(54 * PX), round(85.6 * PX)), 255, dtype=np.uint8)
    texts: dict[float, str] = {}
    places = [(a.region, a.text) for a in form.page(1).anchors if a.text and a.text not in skip]
    places += [(form.field(name).region, text) for name, text in values.items()]
    for number, (region, text) in enumerate(places):
        width = 5.0 + number
        texts[width] = text
        x, y = (region.x + move[0]) * PX, (region.y + region.height / 2 + move[1]) * PX
        card[round(y - PX) : round(y + PX), round(x) : round(x + width * PX)] = grey
    if upside_down:
        card = card[::-1, ::-1]
    page = np.full((round(120 * PX), round(130 * PX)), 255, dtype=np.uint8)
    top, left = round(OFFSET[1] * PX), round(OFFSET[0] * PX)
    page[top : top + card.shape[0], left : left + card.shape[1]] = card
    return page, BarReader(texts)


SMART_VALUES = {
    "name_en": "Rina Das",
    "date_of_birth": "07 Mar 1985",
    "nid_number": "123 456 7890",
}
LAMINATED_VALUES = {
    "name_en": "MD. KARIM MIA",
    "date_of_birth": "31 Dec 1970",
    "nid_number": "1970123456789",
}


def read(page: Gray, reader: BarReader) -> CardFront | None:
    return read_front(page, CARD, [SMART, LAMINATED], reader, TODAY)


@pytest.mark.parametrize("move", [(0, 0), (2, 1.5), (-2, -1.5)])
@pytest.mark.parametrize("grey", [40, 150], ids=["dark", "faint"])
@pytest.mark.parametrize("upside_down", [False, True])
def test_smart_card(move: tuple[float, float], grey: int, upside_down: bool) -> None:
    front = read(*draw(SMART, SMART_VALUES, move=move, grey=grey, upside_down=upside_down))
    assert front is not None
    assert front.definition is SMART
    assert front.labels == 3
    assert {n: v.value for n, v in front.values.items()} == {
        "name_en": "Rina Das",
        "date_of_birth": "07031985",
        "nid_number": "1234567890",
    }
    ((x, _),) = apply(front.homography, np.array([[0.0, 0.0]]))
    assert x == pytest.approx((OFFSET[0] + (85.6 if upside_down else 0)) * PX, abs=1)


def test_laminated_card() -> None:
    front = read(*draw(LAMINATED, LAMINATED_VALUES))
    assert front is not None
    assert front.definition is LAMINATED
    assert front.values["nid_number"].value == "1970123456789"
    assert front.values["date_of_birth"].value == "31121970"


def test_one_missing_label_is_enough_to_read_all_fields() -> None:
    front = read(*draw(SMART, SMART_VALUES, skip=("NID No",)))
    assert front is not None
    assert front.labels == 2
    assert front.values["nid_number"].value == "1234567890"


def test_one_label_alone_is_not_a_card() -> None:
    assert read(*draw(SMART, SMART_VALUES, skip=("NID No", "Name"))) is None


def test_a_side_without_labels_is_not_read() -> None:
    assert read(np.full((1417, 1535), 255, dtype=np.uint8), BarReader({9.0: "x"})) is None


def test_unusable_values_are_left_to_a_person() -> None:
    values = {"name_en": "Rina Das", "date_of_birth": "31 Feb 1985"}
    front = read(*draw(SMART, values))
    assert front is not None
    assert front.values["date_of_birth"].value is None
    assert front.values["nid_number"].value is None
    assert front.values["name_en"].value == "Rina Das"


def test_equal_definitions_are_told_apart_by_their_rules() -> None:
    """Same labels and places, but one card's number has 13 digits: the values decide."""
    longer = SMART.model_copy(
        update={
            "form_id": "other.card",
            "fields": tuple(
                LAMINATED.field("nid_number").model_copy(update={"region": f.region})
                if f.name == "nid_number"
                else f
                for f in SMART.fields
            ),
        }
    )
    page, reader = draw(SMART, SMART_VALUES)
    front = read_front(page, CARD, [longer, SMART], reader, TODAY)
    assert front is not None
    assert front.definition is SMART
    # No rule separates a card from its copy: a person decides.
    twin = SMART.model_copy(update={"form_id": "twin.card"})
    assert read_front(page, CARD, [twin, SMART], reader, TODAY) is None


def test_values_stay_out_of_reprs() -> None:
    front = read(*draw(SMART, SMART_VALUES))
    assert front is not None
    assert "1234567890" not in repr(front.values)


@pytest.mark.parametrize(
    ("text", "keyed"),
    [
        ("07 Mar 1985", "07031985"),
        ("7MAR1985", "07031985"),
        ("07 Mrr 1985", None),
        ("07 03 1985", None),
        ("", None),
    ],
)
def test_printed_dates(text: str, keyed: str | None) -> None:
    assert _printed_date(text) == keyed


def test_print_lines_skips_what_is_no_line() -> None:
    image = np.full((638, 1011), 255, dtype=np.uint8)
    image[100:125, 100:400] = 0  # a line
    image[100:125, 415:500] = 0  # its next word, 1.3 mm on
    image[300:500, 100:400] = 0  # a photo
    image[200:203, 100:103] = 0  # a speck
    assert print_lines(image, 130) == [(100, 100, 500, 125)]
