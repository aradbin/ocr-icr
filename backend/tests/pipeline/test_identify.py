"""Form identification against synthetic scans of the demo form (ADR 0025)."""

from __future__ import annotations

import shutil
from dataclasses import replace
from functools import cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from ocricr.core.ids import TenantId
from ocricr.pipeline.catalog import (
    CatalogError,
    CatalogForm,
    DirectoryFormCatalog,
    TemplatePage,
    thumbnail,
)
from ocricr.pipeline.identify import (
    MATCH_MARGIN,
    MATCH_MIN,
    IdentifyOutcome,
    Method,
    _scores,
    identify,
    read_qr_codes,
)
from ocricr.pipeline.quality import assess, normalize
from synthgen.pages import attachment, blank_back
from synthgen.scan import PROFILES, scan

FORMS = Path(__file__).resolve().parents[3] / "forms"
FORM = ("demo_bank.aof_individual", "1.0.0")


@cache
def forms() -> tuple[CatalogForm, ...]:
    return tuple(DirectoryFormCatalog(FORMS).forms(TenantId.new()))


@cache
def template(page: int) -> Image.Image:
    return Image.open(FORMS / "demo-aof" / "template" / f"page-{page}.png").convert("L")


def scanned(image: Image.Image, profile: str, dpi: int, seed: int) -> tuple[np.ndarray, float]:
    damage = replace(PROFILES[profile], rotation_sd_deg=2.0)
    result = scan(image, 300, damage, np.random.default_rng(seed), dpi=dpi)
    gray = np.asarray(result.image.convert("L"))
    return normalize(gray, dpi), assess(gray, dpi, 8).skew_degrees


CASES = [(p, d, s) for p in ("typical", "harsh") for d in (200, 300) for s in range(3)]


@pytest.mark.parametrize(("profile", "dpi", "seed"), CASES)
def test_page_one_is_identified_by_its_qr_code(profile: str, dpi: int, seed: int) -> None:
    gray, skew = scanned(template(1), profile, dpi, seed)
    result = identify(gray, dpi, skew, forms())
    assert (result.outcome, (result.form_id, result.form_version)) == (
        IdentifyOutcome.IDENTIFIED,
        FORM,
    )
    assert (result.form_page, result.method) == (1, Method.QR_CODE)


@pytest.mark.parametrize(("profile", "dpi", "seed"), CASES)
def test_page_two_is_identified_by_template_matching(profile: str, dpi: int, seed: int) -> None:
    gray, skew = scanned(template(2), profile, dpi, seed)
    result = identify(gray, dpi, skew, forms())
    assert (result.outcome, result.form_page, result.method) == (
        IdentifyOutcome.IDENTIFIED,
        2,
        Method.TEMPLATE,
    )


def test_page_one_with_an_unreadable_qr_is_still_identified() -> None:
    page = np.asarray(template(1)).copy()

    def px(mm: float) -> int:
        return round(mm * 300 / 25.4)

    region = page[px(11) : px(33), px(170) : px(192)]  # the QR anchor
    noise = np.random.default_rng(1).random(region.shape) < 0.5
    page[px(11) : px(33), px(170) : px(192)] = np.where(noise, 0, 255)  # scrambled modules
    gray, skew = scanned(Image.fromarray(page), "typical", 300, 1)
    assert read_qr_codes(gray) == []
    result = identify(gray, 300, skew, forms())
    assert (result.outcome, result.form_page, result.method) == (
        IdentifyOutcome.IDENTIFIED,
        1,
        Method.TEMPLATE,
    )


@pytest.mark.parametrize("seed", range(4))
def test_attachments_are_not_mistaken_for_form_pages(seed: int) -> None:
    card = attachment(template(1).size, 300, np.random.default_rng(seed))
    gray, skew = scanned(card, "typical", 300, seed)
    assert identify(gray, 300, skew, forms()).outcome is IdentifyOutcome.UNIDENTIFIED


def test_a_qr_code_of_an_unknown_form_falls_back_to_templates() -> None:
    renamed = [
        replace(
            f,
            definition=f.definition.model_copy(
                update={
                    "identification": f.definition.identification.model_copy(
                        update={"qr_payload": "SOME-OTHER-FORM"}
                    )
                }
            ),
        )
        for f in forms()
    ]
    gray, skew = scanned(template(1), "clean", 300, 0)
    result = identify(gray, 300, skew, renamed)
    assert (result.form_page, result.method) == (1, Method.TEMPLATE)


def alike(*prints: Image.Image) -> CatalogForm:
    """A form whose pages share a wide grey binding strip, like many bank forms, and no marks."""
    pages = []
    for number, printed in enumerate(prints, start=1):
        page = np.asarray(printed).copy()
        page[:, :190] = 60
        gray = normalize(page, 300)
        pages.append(TemplatePage("strip.form", "1.0.0", number, gray, 300, False, thumbnail(gray)))
    original = forms()[0].definition
    defs = tuple(
        original.pages[0].model_copy(update={"number": n, "anchors": ()})
        for n in range(1, len(pages) + 1)
    )
    changes = {"form_id": "strip.form", "version": "1.0.0", "pages": defs}
    return CatalogForm(original.model_copy(update=changes), pages)


@pytest.mark.parametrize("number", [1, 2])
def test_pages_with_the_same_strip_are_told_apart_by_their_lines(number: int) -> None:
    form = alike(template(2), template(2).transpose(Image.Transpose.ROTATE_180))
    gray, skew = scanned(Image.fromarray(form.pages[number - 1].image), "typical", 200, number)
    scores = [s for s, _ in _scores(thumbnail(gray, skew), form.pages)]
    assert scores[0] - scores[1] < MATCH_MARGIN  # the thumbnail alone cannot decide
    result = identify(gray, 200, skew, [form])
    assert (result.outcome, result.form_page) == (IdentifyOutcome.IDENTIFIED, number)


def test_two_versions_of_the_same_page_still_go_to_a_person() -> None:
    form = alike(template(2), template(2))
    gray, skew = scanned(Image.fromarray(form.pages[0].image), "typical", 200, 1)
    result = identify(gray, 200, skew, [form])
    assert (result.outcome, result.form_page) == (IdentifyOutcome.NEEDS_CLASSIFICATION, None)


def test_a_page_that_fits_no_similar_template_goes_to_a_person() -> None:
    form = alike(template(2), template(2).transpose(Image.Transpose.ROTATE_180))
    other = alike(template(1)).pages[0].image
    gray, skew = scanned(Image.fromarray(other), "typical", 200, 1)
    assert identify(gray, 200, skew, [form]).outcome is not IdentifyOutcome.IDENTIFIED


def test_blank_back_with_show_through_is_blank_before_identification() -> None:
    back = blank_back(template(1), np.random.default_rng(3))
    result = scan(back, 300, PROFILES["typical"], np.random.default_rng(3), dpi=300)
    assert assess(np.asarray(result.image.convert("L")), 300, 8).outcome.value == "blank"


def test_catalog_refuses_a_template_that_does_not_match_its_hash(tmp_path: Path) -> None:
    copy = tmp_path / "demo-aof"
    shutil.copytree(FORMS / "demo-aof", copy)
    (copy / "template" / "page-2.png").write_bytes(b"\x89PNG tampered")
    with pytest.raises(CatalogError, match="SHA-256"):
        DirectoryFormCatalog(tmp_path)


def test_catalog_refuses_two_definitions_of_the_same_version(tmp_path: Path) -> None:
    shutil.copytree(FORMS / "demo-aof", tmp_path / "a")
    shutil.copytree(FORMS / "demo-aof", tmp_path / "b")
    with pytest.raises(CatalogError, match="same form ID and version"):
        DirectoryFormCatalog(tmp_path)


def black_and_white(image: Image.Image) -> tuple[np.ndarray, float]:
    """A dark, small, handwritten page in 1 bit: hardly like its template's thumbnail."""
    page = Image.new("L", image.size, 255)
    small = image.resize((round(image.width * 0.945), round(image.height * 0.945)))
    page.paste(small, (68, 96))
    ink = np.asarray(page).copy()
    ink[2700:3300, 200:2300:9] = 0  # heavy writing below the form
    gray = np.where(ink > 128, 255, 0).astype(np.uint8)
    return normalize(gray, 300), assess(gray, 300, 8).skew_degrees


def test_a_black_and_white_page_unlike_every_thumbnail_is_recognized_by_its_lines() -> None:
    gray, skew = black_and_white(template(2))
    best = _scores(thumbnail(gray, skew), forms()[0].pages)[0][0]
    assert best < MATCH_MIN
    assert identify(gray, 300, skew, forms()).outcome is IdentifyOutcome.UNIDENTIFIED
    result = identify(gray, 300, skew, forms(), black_and_white=True)
    assert (result.outcome, result.form_page) == (IdentifyOutcome.IDENTIFIED, 2)


@pytest.mark.parametrize("kind", ["attachment", "blank"])
def test_a_black_and_white_page_of_something_else_stays_unidentified(kind: str) -> None:
    rng = np.random.default_rng(1)
    image = (
        attachment(template(1).size, 300, rng)
        if kind == "attachment"
        else blank_back(template(1), rng)
    )
    gray, skew = black_and_white(image.convert("L"))
    result = identify(gray, 300, skew, forms(), black_and_white=True)
    assert result.outcome is not IdentifyOutcome.IDENTIFIED
