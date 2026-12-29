"""Counting how well cards are read. A scripted reader stands in for the model."""

from __future__ import annotations

from collections import Counter
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from evalharness import cards
from evalharness.cards import Row, as_form, from_lines, measure, outcome, render_cards, to_lines
from evalharness.cli import main
from evalharness.data import load_forms
from ocricr.core.schemas.result import ComponentRef
from ocricr.pipeline.attached_cards import CardReading, CardState
from ocricr.pipeline.quality import Gray
from ocricr.recognition.api import Reading
from synthgen.cards import generate_cards, load_card
from synthgen.fonts import REPO_ROOT

CARDS = load_forms(REPO_ROOT / "cards")
SMART = next(c for c in CARDS.values() if c.form_id == "bd.nid_smart")


class Blind:
    """A model that reads nothing: only barcodes are left."""

    component = ComponentRef(name="blind", version="1")

    def read(self, image: Gray, allowed: str, *, uppercase: bool) -> Reading:
        return Reading(("",), np.ones((1, 1), np.float32), np.zeros(1, np.float32))


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("cards") / "smart-scan"
    bundle = load_card(REPO_ROOT / "cards" / "nid-smart")
    generate_cards(bundle, count=4, seed=3, out=out, command="test")
    return out / "manifest.json"


def test_barcodes_are_counted_and_print_alone_reads_nothing(dataset: Path) -> None:
    counts = measure([dataset], list(CARDS.values()), Blind(), date(2026, 1, 15))
    by_way: Counter[tuple[str, str]] = Counter()
    for (row, result), n in counts.items():
        by_way[row.way, result] += n
    assert by_way == {(cards.WAYS[0], "right"): 12, (cards.WAYS[1], "not read"): 12}
    parts = Counter[tuple[Row, str]]()
    for k in (1, 2, 3):
        parts += measure([dataset], list(CARDS.values()), Blind(), date(2026, 1, 15), (k, 3))
    assert parts == counts


def test_outcomes() -> None:
    form = as_form(SMART)

    def result(state: CardState, *values: str) -> str:
        return outcome(form, CardReading("name_en", state, values=values), "RINA DAS")

    assert result(CardState.READ, "Rina Das") == "right"
    assert result(CardState.READ, "RINA DA5") == "wrong"
    assert result(CardState.CONFLICT) == "withheld"
    assert result(CardState.NOT_FOUND) == "not read"


def test_parts_add_up_to_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    row = Row("lab", cards.WAYS[1], "bd.nid_smart", "nid_number", 300)
    part = Counter({(row, "right"): 9, (row, "wrong"): 1})
    assert from_lines(to_lines(part)) == part
    for name in ("a", "b"):
        (tmp_path / f"{name}.csv").write_text(to_lines(part), encoding="utf-8")
    files = [str(tmp_path / f"{n}.csv") for n in ("a", "b")]
    assert main(["cards", "--add", *files, "--out", str(tmp_path / "out")]) == 0
    assert "| nid_number | 20 | 18 | 2 | 0 | 0 | 90.0%" in capsys.readouterr().out
    assert (tmp_path / "out" / "summary.md").read_text(encoding="utf-8") == render_cards(
        part + part
    )


def test_a_model_is_needed(tmp_path: Path, dataset: Path) -> None:
    assert main(["cards", "--dataset", str(dataset), "--out", str(tmp_path)]) == 2
