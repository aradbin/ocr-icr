"""Presence detection for photos and signatures (ADR 0036)."""

from __future__ import annotations

import numpy as np
import pytest

from ocricr.recognition.api import FieldImage, PresenceRecognizer, Recognition
from ocricr.recognition.presence import PRESENCE_RATIO, ink_ratio

from .test_recognizer_contract import crops, form

SIGNATURE = next(f for f in form().fields if f.name == "applicant_signature")


def test_a_blank_box_is_absent_and_writing_is_present() -> None:
    sample = crops(SIGNATURE)
    blank = PresenceRecognizer().recognize(sample["blank"])
    written = PresenceRecognizer().recognize(sample["written"])
    assert blank.best.value is False
    assert written.best.value is True
    assert blank.calibrated is False  # an operator confirms every presence field
    assert written.signals["ink_ratio"] > PRESENCE_RATIO


def test_the_printed_box_and_slight_misalignment_do_not_count_as_ink() -> None:
    blank = crops(SIGNATURE)["blank"]
    shifted = np.roll(np.roll(blank.image, 1, axis=0), 1, axis=1)  # 0.08 mm off
    shifted[:2, :] = shifted[:, :2] = 255
    assert ink_ratio(FieldImage(SIGNATURE, shifted, blank.template, blank.dpi, 2.0)) == 0.0


def test_ink_at_the_border_is_left_out() -> None:
    """Strokes from the next field or a box line drawn over must not make a field present."""
    blank = crops(SIGNATURE)["blank"]
    image = blank.image.copy()
    rows, cols = blank.region(inset_mm=1.0)
    image[rows.start : rows.stop, cols.start : cols.start + 5] = 0
    assert ink_ratio(FieldImage(SIGNATURE, image, blank.template, blank.dpi, 2.0)) == 0.0


@pytest.mark.parametrize("ratio", [0.0, 0.004, 0.0101, 0.03, 0.5])
def test_confidence_rises_away_from_the_threshold(ratio: float) -> None:
    blank = crops(SIGNATURE)["blank"]
    rows, cols = blank.region(inset_mm=1.5)
    image = blank.image.copy()
    region = image[rows, cols]
    flat = region.reshape(-1)
    flat[: round(ratio * flat.size)] = 0
    image[rows, cols] = flat.reshape(region.shape)
    read: Recognition = PresenceRecognizer().recognize(
        FieldImage(SIGNATURE, image, blank.template, blank.dpi, 2.0)
    )
    assert read.best.value is (ratio > PRESENCE_RATIO)
    expected = 0.5 + 0.5 * min(1.0, abs(ratio - PRESENCE_RATIO) / PRESENCE_RATIO)
    assert read.best.confidence == pytest.approx(min(0.99, expected), abs=0.02)
    assert read.candidates[1].value is not read.best.value


def test_field_image_rejects_mismatched_arrays() -> None:
    blank = crops(SIGNATURE)["blank"]
    with pytest.raises(ValueError, match="same shape"):
        FieldImage(SIGNATURE, blank.image[:-1], blank.template, 300.0, 2.0)
