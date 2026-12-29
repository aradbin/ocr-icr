"""Text lines, character boxes, dates and the line reader (ADR 0045)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from ocricr.core.schemas.formdef import FieldDef, Script, load_form_definition
from ocricr.core.schemas.result import ComponentRef, FieldValue
from ocricr.ml.api import FloatArray, ModelError
from ocricr.recognition.api import FieldImage, PpOcrReader, Reading, TextRecognizer
from ocricr.recognition.interface import Gray

from .fakes import CHARACTERS, COMPONENT, FakeNetwork, fake_reader

FORM = load_form_definition(
    Path(__file__).resolve().parents[3] / "forms" / "demo-aof" / "form.yaml"
)
DPI, MARGIN = 254.0, 2.0  # 10 pixels per millimetre
CHARS = ("", "1", "2", "3", "A")


class ScriptedReader:
    """Returns prepared rows of (character index, probability) and records what it was given."""

    component: ComponentRef = COMPONENT

    def __init__(self, rows: Sequence[tuple[int, float]]) -> None:
        self.rows = rows
        self.calls: list[tuple[Gray, str, bool]] = []

    def read(self, image: Gray, allowed: str, *, uppercase: bool) -> Reading:
        self.calls.append((image, allowed, uppercase))
        return reading(self.rows)


def reading(rows: Sequence[tuple[int, float]]) -> Reading:
    probabilities = np.zeros((len(rows), len(CHARS)), dtype=np.float32)
    for i, (index, p) in enumerate(rows):
        probabilities[i, index] = p
        probabilities[i, 0] = max(probabilities[i, 0], 1 - p if index else p)
    positions: FloatArray = ((np.arange(len(rows)) + 0.5) / max(1, len(rows))).astype(np.float32)
    return Reading(CHARS, probabilities, positions)


def crop(name: str, marks_mm: Sequence[tuple[float, float]] = ()) -> FieldImage:
    """The field with a 2 mm dark blot at each (x, y) of its region."""
    field = FORM.field(name)
    size = (
        round((field.region.height + 2 * MARGIN) * 10),
        round((field.region.width + 2 * MARGIN) * 10),
    )
    template = np.full(size, 255, dtype=np.uint8)
    image = template.copy()
    for x, y in marks_mm:
        top, left = round((y + MARGIN) * 10), round((x + MARGIN) * 10)
        image[top : top + 20, left : left + 20] = 0
    return FieldImage(field, image, template, DPI, MARGIN)


def boxes(name: str, *written: int) -> FieldImage:
    field = FORM.field(name)
    count = {"nid_number": 17, "date_of_birth": 8, "applicant_name": 30}[name]
    width = field.region.width / count
    return crop(name, [((i + 0.5) * width - 1, 2.5) for i in written])


def value(rows: Sequence[tuple[int, float]], image: FieldImage) -> tuple[FieldValue, float]:
    best = TextRecognizer(ScriptedReader(rows)).recognize(image).best
    return best.value, best.confidence


def test_an_empty_field_is_left_blank_without_running_the_model() -> None:
    reader = ScriptedReader([])
    for name in ("branch_name", "nid_number", "date_of_birth"):
        assert TextRecognizer(reader).recognize(crop(name)).best.value is None
    assert reader.calls == []


def test_a_line_is_cut_to_its_ink_and_read_with_the_fields_characters() -> None:
    reader = ScriptedReader([(4, 0.9), (4, 0.95), (0, 0.9), (4, 0.7), (1, 0.8)])
    result = TextRecognizer(reader).recognize(crop("branch_name", [(10, 2.5), (20, 2.5)]))
    assert (result.best.value, result.best.confidence) == ("AA1", 0.7)
    image, allowed, uppercase = reader.calls[0]
    assert image.shape == (20 + 12, 120 + 12)
    assert {"a", "Z", "9", " ", "&"} <= set(allowed)
    assert "%" not in allowed
    assert not uppercase


def test_boxes_take_one_character_each_and_keep_gaps() -> None:
    assert value([(4, 0.9), (0, 1), (4, 0.8)], boxes("applicant_name", 0, 3)) == ("A  A", 0.8)
    reader = ScriptedReader([(1, 0.9)])
    TextRecognizer(reader).recognize(boxes("applicant_name", 0))
    assert " " not in reader.calls[0][1]
    assert reader.calls[0][2]


def test_boxes_fall_back_to_what_is_at_each_box() -> None:
    """Two boxes written in, one character decoded: a doubled digit seen as one."""
    rows: list[tuple[int, float]] = [(0, 1.0)] * 17
    rows[1] = rows[2] = (2, 0.6)
    assert value(rows, boxes("nid_number", 1, 2)) == ("22", 0.6)
    assert value([], boxes("nid_number", 1, 2)) == (None, 0.0)


def test_dates_are_digits_as_written() -> None:
    rows = [(1, 0.9), (0, 1.0), (2, 0.9), (0, 1.0)] * 4
    reader = ScriptedReader(rows)
    result = TextRecognizer(reader).recognize(boxes("date_of_birth", *range(8)))
    assert result.best.value == "12121212"
    assert reader.calls[0][1] == "0123456789"


def test_fields_that_may_hold_bangla_are_left_to_people() -> None:
    recognizer = TextRecognizer(fake_reader())
    field = FORM.field("father_name")
    assert recognizer.supports(field)
    for script in (Script.BENGALI, Script.MIXED):
        other = FieldDef.model_validate(field.model_dump() | {"script": script})
        assert not recognizer.supports(other)


def test_the_result_names_the_model_and_its_hash() -> None:
    component = TextRecognizer(fake_reader()).component
    assert (component.name, component.version) == ("fake_rec", "1.0.0+reader.1")
    assert component.artifact_sha256 == "0" * 64


def test_the_reader_offers_only_allowed_characters_and_folds_case() -> None:
    class OneRow(FakeNetwork):
        def run(self, batch: FloatArray) -> FloatArray:
            out = np.zeros((1, 1, len(CHARACTERS)), dtype=np.float32)
            for c, p in {"8": 0.4, "B": 0.25, "b": 0.3, "": 0.05}.items():
                out[0, 0, CHARACTERS.index(c)] = p
            return out

    reader = PpOcrReader(COMPONENT, CHARACTERS, OneRow())
    image = np.full((48, 60), 255, dtype=np.uint8)
    assert reader.read(image, "ABC8", uppercase=False).text()[0] == "8"
    text, confidence = reader.read(image, "ABC8é", uppercase=True).text()
    assert text == "B"
    assert confidence == pytest.approx(0.55)


def test_lines_are_scaled_to_the_models_height_and_padded_with_white() -> None:
    network = FakeNetwork()
    narrow = np.zeros((96, 32), dtype=np.uint8)
    result = PpOcrReader(COMPONENT, CHARACTERS, network).read(narrow, "123", uppercase=False)
    batch = network.batches[0]
    assert batch.shape == (1, 3, 48, 48)
    assert (batch[..., :16] == -1).all()
    assert (batch[..., 16:] == 1).all()
    assert result.positions[0] == pytest.approx(4 / 16)


def test_a_charset_that_does_not_fit_the_model_is_refused() -> None:
    with pytest.raises(ModelError, match="model_charset_mismatch"):
        PpOcrReader(COMPONENT, CHARACTERS[:-1], FakeNetwork())
