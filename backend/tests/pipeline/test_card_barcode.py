"""Card barcodes: what is kept, what is dropped, what is refused (threat T19)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest
import zxingcpp

from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.pipeline.card_barcode import MAX_BYTES, parse, read_barcode
from ocricr.pipeline.cards import find_cards
from ocricr.pipeline.quality import normalize
from ocricr.validation.api import Context
from synthgen.cards import generate_card, load_card
from synthgen.fonts import REPO_ROOT
from synthgen.scan import PROFILES

SMART, LAMINATED = (
    load_form_definition(REPO_ROOT / "cards" / name / "form.yaml")
    for name in ("nid-smart", "nid-laminated")
)
BOTH = [SMART, LAMINATED]
TODAY = Context(date(2026, 1, 15))
OLD = b"<pin>1970123456789</pin><name>RINA DAS</name><DOB>01 Jan 1970</DOB><FP>%s</FP><rnd>1</rnd>"
NEW = b"NMRINA DAS NW1234567890 OL19701234567890123 BR19700101 PE3111 PR2000 DT20180101 PK%s"
BINARY = bytes(range(256)) + b"SECRETPRINT"


def values(content: bytes, definitions: list[FormDefinition] = BOTH) -> dict[str, str] | None:
    result = parse(content, definitions, TODAY)
    return None if result is None else result.values


def test_only_the_named_values_leave_the_parser() -> None:
    old = parse(OLD % BINARY, BOTH, TODAY)
    assert old is not None
    assert old.definition is LAMINATED
    assert old.values == {
        "name_en": "RINA DAS",
        "nid_number": "1970123456789",
        "date_of_birth": "01011970",
    }
    new = parse(NEW % BINARY, BOTH, TODAY)
    assert new is not None
    assert new.definition is SMART
    assert new.values == {
        "name_en": "RINA DAS",
        "nid_number": "1234567890",
        "old_nid_number": "19701234567890123",
        "date_of_birth": "01011970",
    }
    for result in (old, new):
        assert "RINA" not in repr(result)
        assert "1970" not in repr(result)


def test_line_breaks_may_separate_the_values() -> None:
    assert values((NEW % b"").replace(b" NW", b"\nNW").replace(b" BR", b"\r\nBR")) is not None


def test_a_name_may_hold_words_that_look_like_keys() -> None:
    read = values((NEW % b"").replace(b"RINA DAS", b"MD PRODIP NWOL BRISTI"))
    assert read is not None
    assert read["name_en"] == "MD PRODIP NWOL BRISTI"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"https://example.com/",
        BINARY,
        (OLD % b"").replace(b"<DOB>01 Jan 1970</DOB>", b""),
        (OLD % b"").replace(b"01 Jan 1970", b"31 Feb 1970"),
        (OLD % b"").replace(b"01 Jan 1970", b"01 Jan 2070"),
        (OLD % b"").replace(b"1970123456789", b"197012345678"),
        (OLD % b"").replace(b"RINA DAS", b"<script>x</script>"),
        (OLD % b"").replace(b"RINA DAS", b"RINA\x00DAS"),
        (OLD % b"").replace(b"RINA DAS", "RINA\u202eDAS".encode()),
        (OLD % b"").replace(b"RINA DAS", b"R" * 81),
        (OLD % b"") + b"x" * MAX_BYTES,
        (OLD % b"") + b" " + NEW % b"",
    ],
    ids=[
        "empty",
        "something else",
        "binary",
        "value missing",
        "impossible date",
        "future date",
        "number of 12 digits",
        "markup in the name",
        "control character",
        "text direction override",
        "name too long",
        "too much content",
        "two cards in one",
    ],
)
def test_anything_else_is_refused(content: bytes) -> None:
    assert values(content) is None


@pytest.mark.parametrize("name", ["nid-smart", "nid-laminated"])
def test_read_from_a_turned_photocopy(name: str) -> None:
    setup = load_card(REPO_ROOT / "cards" / name)
    item = generate_card(setup, 1, 5, PROFILES["typical"], "photocopy")
    dpi = item.pages[0].dpi
    page = normalize(np.asarray(item.pages[0].image), dpi)
    read = [read_barcode(page, card, BOTH, TODAY) for card in find_cards(page, dpi)]
    assert read[0] is None  # the front has none
    back = read[1]
    assert back is not None
    assert back.definition.form_id == setup.form.form_id
    assert back.values["name_en"] == item.values["name_en"].normalized
    assert back.values["nid_number"] == item.values["nid_number"].normalized


def test_two_barcodes_on_one_card_are_not_read() -> None:
    barcode = zxingcpp.create_barcode((OLD % b"").decode(), zxingcpp.BarcodeFormat.PDF417)
    symbol = np.array(barcode.to_image(scale=2))
    page = np.full((3508, 2480), 255, dtype=np.uint8)
    height, width = symbol.shape
    card = next(c for c in find_cards(_outlined(page.copy()), 300) if c.accepted)
    one = _outlined(page.copy())
    one[150 : 150 + height, 200 : 200 + width] = symbol
    assert read_barcode(one, card, BOTH, TODAY) is not None
    one[450 : 450 + height, 200 : 200 + width] = symbol
    assert read_barcode(one, card, BOTH, TODAY) is None


def _outlined(page: np.ndarray) -> np.ndarray:
    """A card's outline, 85.6 x 54 mm at 300 DPI."""
    right, bottom = 100 + round(85.6 / 25.4 * 300), 100 + round(54 / 25.4 * 300)
    page[100:104, 100:right] = page[bottom - 4 : bottom, 100:right] = 0
    page[100:bottom, 100:104] = page[100:bottom, right - 4 : right] = 0
    return page
