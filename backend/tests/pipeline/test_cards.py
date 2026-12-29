"""Finding cards against synthgen's ground truth (docs/plans/nid-cards.md, step 2)."""

from __future__ import annotations

from typing import Literal

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ocricr.pipeline.cards import ID1_CARD, FoundCard, find_cards
from ocricr.pipeline.quality import Gray, normalize
from ocricr.pipeline.registration import apply
from synthgen.cards import generate_card, load_card
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_item
from synthgen.pages import attachment
from synthgen.scan import PROFILES
from synthgen.template import load_bundle
from synthgen.writers import make_writer

CORNERS = np.array([[0, 0], [85.6, 0], [85.6, 54], [0, 54]], dtype=np.float64)
MM = 300 / 25.4


def error_mm(card: FoundCard, truth: np.ndarray, dpi: float) -> float:
    """Largest corner error; a half turn is the same card here."""
    found, right = apply(card.homography, CORNERS), apply(truth, CORNERS)
    turns = (found, np.roll(found, 2, axis=0))
    return float(min(np.hypot(*(t - right).T).max() for t in turns)) * 25.4 / dpi


def page_with(*boxes: tuple[float, float, float, float], width: int = 4) -> Gray:
    """An A4 page at 300 DPI with outlined boxes (mm: x, y, width, height)."""
    page = Image.new("L", (2480, 3508), 255)
    draw = ImageDraw.Draw(page)
    for x, y, w, h in boxes:
        draw.rectangle((x * MM, y * MM, (x + w) * MM, (y + h) * MM), outline=60, width=width)
        for row in range(5):
            top = (y + 10 + 8 * row) * MM
            draw.rectangle(((x + 10) * MM, top, (x + w - 10) * MM, top + 20), fill=0)
    return np.asarray(page)


@pytest.mark.parametrize("copy", ["scan", "photocopy"])
@pytest.mark.parametrize("name", ["nid-smart", "nid-laminated"])
@pytest.mark.parametrize("profile", ["typical", "harsh"])
def test_both_sides_are_found_where_they_are(
    name: str, copy: Literal["scan", "photocopy"], profile: str
) -> None:
    bundle = load_card(REPO_ROOT / "cards" / name)
    for index in range(2):
        item = generate_card(bundle, index, 77, PROFILES[profile], copy)
        dpi = item.pages[0].dpi
        found = find_cards(normalize(np.asarray(item.pages[0].image), dpi), dpi)
        assert [c.accepted for c in found] == [True, True]
        for card, page in zip(found, item.pages, strict=True):
            assert page.homography is not None
            assert error_mm(card, page.homography, dpi) < 0.5
            assert card.enlargement == pytest.approx(item.meta["enlargement"], rel=0.05)


def test_form_pages_hold_no_cards() -> None:
    root = REPO_ROOT / "forms" / "demo-aof"
    config = load_config(root / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    item = generate_item(load_bundle(root), config, 0, 3, make_writer(0, 3), PROFILES["typical"])
    for page in item.pages:
        cards = find_cards(normalize(np.asarray(page.image), page.dpi), page.dpi)
        assert not [c for c in cards if c.accepted]


def test_blank_page() -> None:
    assert find_cards(np.full((3508, 2480), 255, dtype=np.uint8), 300) == []


def test_enlarged_attachment_is_a_card() -> None:
    page = attachment((2480, 3508), 300, np.random.default_rng(4))
    (card,) = find_cards(normalize(np.asarray(page), 300), 300)
    assert card.accepted
    assert card.enlargement == pytest.approx(1.5, abs=0.02)


@pytest.mark.parametrize(
    "box",
    [(30, 30, 60, 60), (30, 30, 150, 54), (30, 30, 43, 27), (20, 20, 171, 108)],
    ids=["square", "too long", "too small", "too large"],
)
def test_other_boxes_are_not_cards(box: tuple[float, float, float, float]) -> None:
    assert find_cards(page_with(box), 300) == []


def test_upright_card_starts_at_a_corner_of_its_long_side() -> None:
    (card,) = find_cards(np.rot90(page_with((40, 50, 85.6, 54))).copy(), 300)
    assert card.accepted
    a, b, c, _ = apply(card.homography, CORNERS)
    assert np.hypot(*(b - a)) == pytest.approx(85.6 * MM, rel=0.01)
    assert np.hypot(*(c - b)) == pytest.approx(54 * MM, rel=0.01)


def test_a_streak_down_the_page_does_not_join_cards() -> None:
    page = page_with((40, 30, 85.6, 54), (40, 160, 85.6, 54))
    page = page.copy()
    page[:, 900:903] = 90
    assert [c.accepted for c in find_cards(page, 300)] == [True, True]


def test_a_card_without_its_edge_is_not_accepted() -> None:
    """Only the print is left, in a card's proportions: its position can't be trusted."""
    page = np.full((3508, 2480), 255, dtype=np.uint8)
    rng = np.random.default_rng(1)
    for x, y in rng.uniform((400, 400), (400 + 85.6 * MM, 400 + 54 * MM), size=(700, 2)):
        page[round(y) : round(y) + 9, round(x) : round(x) + 9] = 0
    found = find_cards(page, 300, ID1_CARD)
    assert len(found) == 1
    assert not found[0].accepted
