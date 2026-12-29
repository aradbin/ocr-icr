"""Contract tests every ``Recognizer`` must pass (Phase 1 plan §8; ADR 0036).

Each shipped recognizer is listed in ``RECOGNIZERS``; a test fails if ``default_recognizers()``
gains one that is not.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import numpy as np
import pytest

from ocricr.core.schemas.formdef import FieldDef, FormDefinition, load_form_definition
from ocricr.recognition.api import (
    MAX_CANDIDATES,
    FieldImage,
    MarkRecognizer,
    PresenceRecognizer,
    Recognition,
    Recognizer,
    TextRecognizer,
    UnsupportedFieldError,
    default_recognizers,
)

from .fakes import fake_reader

FORM = Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "form.yaml"
RECOGNIZERS: dict[str, Recognizer] = {
    "presence": PresenceRecognizer(),
    "marks": MarkRecognizer(),
    "text": TextRecognizer(fake_reader()),
}
DPI = 300.0
MARGIN_MM = 2.0


@cache
def form() -> FormDefinition:
    return load_form_definition(FORM)


def fields(recognizer: Recognizer, supported: bool) -> list[FieldDef]:
    return [f for f in form().fields if recognizer.supports(f) is supported]


def crops(field: FieldDef) -> dict[str, FieldImage]:
    """A blank field, one written in, one fully dark and one of noise; all with a printed box."""
    px = DPI / 25.4
    height = round((field.region.height + 2 * MARGIN_MM) * px)
    width = round((field.region.width + 2 * MARGIN_MM) * px)
    template = np.full((height, width), 255, dtype=np.uint8)
    m = round(MARGIN_MM * px)
    template[m : m + 3, m:-m] = template[-m - 3 : -m, m:-m] = 0
    template[m:-m, m : m + 3] = template[m:-m, -m - 3 : -m] = 0
    written = template.copy()
    rows, cols = np.mgrid[0:height, 0:width]
    written[(np.abs(rows - height / 2 - 20 * np.sin(cols / 25)) < 3) & (cols > 2 * m)] = 30
    rng = np.random.default_rng(1)
    noise = rng.integers(0, 256, size=(height, width), dtype=np.uint8)
    dark = np.zeros_like(template)
    return {
        name: FieldImage(field, image, template.copy(), DPI, MARGIN_MM)
        for name, image in (
            ("blank", template.copy()),
            ("written", written),
            ("dark", dark),
            ("noise", noise),
        )
    }


@pytest.fixture(params=sorted(RECOGNIZERS))
def recognizer(request: pytest.FixtureRequest) -> Recognizer:
    return RECOGNIZERS[request.param]


def test_every_shipped_recognizer_is_under_contract() -> None:
    shipped = {r.component.name for r in default_recognizers(fake_reader())}
    assert shipped <= {r.component.name for r in RECOGNIZERS.values()}


def test_it_supports_some_field_of_the_demo_form(recognizer: Recognizer) -> None:
    assert isinstance(recognizer, Recognizer)
    assert fields(recognizer, supported=True)


def test_results_are_well_formed_deterministic_and_leave_the_crop_alone(
    recognizer: Recognizer,
) -> None:
    for field in fields(recognizer, supported=True):
        for crop in crops(field).values():
            image, template = crop.image.copy(), crop.template.copy()
            first = recognizer.recognize(crop)
            assert isinstance(first, Recognition)
            assert 1 <= len(first.candidates) <= MAX_CANDIDATES
            assert first.component == recognizer.component
            assert all(isinstance(v, float) for v in first.signals.values())
            assert recognizer.recognize(crop) == first
            assert np.array_equal(crop.image, image)
            assert np.array_equal(crop.template, template)


def test_unsupported_fields_are_refused(recognizer: Recognizer) -> None:
    for field in fields(recognizer, supported=False):
        with pytest.raises(UnsupportedFieldError):
            recognizer.recognize(crops(field)["written"])


def test_a_blank_field_and_a_written_one_get_different_answers(recognizer: Recognizer) -> None:
    for field in fields(recognizer, supported=True):
        sample = crops(field)
        blank, written = (
            recognizer.recognize(sample["blank"]),
            recognizer.recognize(sample["written"]),
        )
        assert blank.best.value != written.best.value
