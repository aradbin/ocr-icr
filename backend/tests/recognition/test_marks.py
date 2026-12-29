"""Checkboxes and radio groups from ink (ADR 0044)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

from ocricr.core.schemas.formdef import RadioGroupSpec, load_form_definition
from ocricr.core.schemas.result import FieldValue
from ocricr.recognition.api import FieldImage, MarkRecognizer, Recognition

FORM = load_form_definition(
    Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "form.yaml"
)


def read(name: str, ticks_mm: Sequence[tuple[float, float]] = ()) -> Recognition:
    """The field with a 2 mm tick at each page position."""
    region = FORM.field(name).region
    size = round((region.height + 4) * 10), round((region.width + 4) * 10)
    template = np.full(size, 255, dtype=np.uint8)
    image = template.copy()
    for x, y in ticks_mm:
        top, left = round((y - region.y + 2) * 10), round((x - region.x + 2) * 10)
        image[top : top + 20, left : left + 20] = 20
    return MarkRecognizer().recognize(FieldImage(FORM.field(name), image, template, 254.0, 2.0))


def values(result: Recognition) -> list[FieldValue]:
    return [c.value for c in result.candidates]


def test_a_checkbox_is_ticked_or_not() -> None:
    region = FORM.field("service_debit_card").region
    assert values(read("service_debit_card")) == [False, True]
    assert values(read("service_debit_card", [(region.x + 1.5, region.y + 1.5)])) == [True, False]
    assert values(read("service_debit_card", [(region.x + 5.2, region.y)])) == [False, True]


def test_a_radio_group_names_the_ticked_option() -> None:
    spec = FORM.field("account_type").spec
    assert isinstance(spec, RadioGroupSpec)
    ticks = [(o.region.x + 1.5, o.region.y + 1.5) for o in spec.options]
    for option, tick in zip(spec.options, ticks, strict=True):
        assert values(read("account_type", [tick])) == [option.value]
    assert values(read("account_type")) == [None]


def test_two_ticks_are_both_offered_with_little_confidence() -> None:
    spec = FORM.field("account_type").spec
    assert isinstance(spec, RadioGroupSpec)
    first, second = (o.region for o in spec.options[:2])
    result = read(
        "account_type", [(first.x + 1.5, first.y + 1.5), (second.x + 1.5, second.y + 1.5)]
    )
    assert set(values(result)) == {"savings", "current"}
    assert result.best.confidence <= 0.5
