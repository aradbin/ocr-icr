import hashlib
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import zxingcpp
from PIL import Image
from pydantic import ValidationError

from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import Script, VerificationMode
from ocricr.core.schemas.result import DocumentResult
from synthgen.cards import (
    CardBundle,
    Label,
    barcode_text,
    card_values,
    generate_card,
    generate_cards,
    load_card,
    render_side,
    shifted,
)
from synthgen.cli import main
from synthgen.fonts import REPO_ROOT
from synthgen.scan import PROFILES
from synthgen.values import Value

CARDS = {name: load_card(REPO_ROOT / "cards" / name) for name in ("nid-smart", "nid-laminated")}
LENGTHS = {"nid-smart": {10}, "nid-laminated": {13, 17}}


@pytest.fixture(params=sorted(CARDS))
def name(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def test_critical_fields_are_keyed_twice_and_bangla_is_never_read(name: str) -> None:
    fields = {f.name: f for f in CARDS[name].form.fields}
    for critical in ("date_of_birth", "nid_number"):
        assert fields[critical].verification is VerificationMode.DOUBLE_REVIEW
    assert fields["name_en"].verification is VerificationMode.ALWAYS_REVIEW
    for f in fields.values():
        if f.name.endswith("_bn"):
            assert f.script is Script.BENGALI
            assert f.verification is VerificationMode.ALWAYS_REVIEW


def test_values_agree_with_each_other(name: str) -> None:
    seen = set()
    for index in range(12):
        _, values = card_values(CARDS[name], np.random.default_rng(index))
        number, birth = values["nid_number"], values["date_of_birth"]
        assert isinstance(number.normalized, str)
        assert isinstance(number.written, str)
        assert number.written.replace(" ", "") == number.normalized
        seen.add(len(number.normalized))
        day = date.fromisoformat(str(birth.normalized))
        assert birth.written == day.strftime("%d %b %Y")
        if len(number.normalized) == 17:
            assert number.normalized.startswith(str(day.year))
    assert seen == LENGTHS[name]


@pytest.mark.parametrize("copy", ["scan", "photocopy"])
def test_truth_points_at_the_print(name: str, copy: str, tmp_path: Path) -> None:
    out = tmp_path / "cards"
    args = ["cards", "--card", str(REPO_ROOT / "cards" / name), "--count", "4", "--seed", "2"]
    assert main([*args, "--profile", "clean", "--copy", copy, "--out", str(out)]) == 0
    manifest = DatasetManifest.model_validate_json((out / "manifest.json").read_text("utf-8"))
    for item in manifest.items:
        (page,) = item.pages
        assert hashlib.sha256((out / page.path).read_bytes()).hexdigest() == page.sha256
        truth = DocumentResult.model_validate_json(
            (out / item.ground_truth.path).read_text("utf-8")
        )
        assert [(p.source_index, p.form_page) for p in truth.pages] == [(0, 1), (0, 2)]
        image = np.asarray(Image.open(out / page.path).convert("L"))
        for f in truth.fields:
            assert f.location is not None
            xs = [p.x for p in f.location.quad.points]
            ys = [p.y for p in f.location.quad.points]
            assert max(xs) < image.shape[1]
            assert max(ys) < image.shape[0]
            assert image[int(min(ys)) : int(max(ys)), int(min(xs)) : int(max(xs))].min() < 110


def test_same_seed_same_bytes(name: str) -> None:
    first, second = (
        generate_card(CARDS[name], 3, 9, PROFILES["typical"], "photocopy") for _ in range(2)
    )
    assert first.pages[0].encoded == second.pages[0].encoded
    assert first.values == second.values


def test_barcode_holds_the_same_person(name: str) -> None:
    bundle = CARDS[name]
    rng = np.random.default_rng(1)
    raw, values = card_values(bundle, rng)
    side = render_side(bundle, 2, values, barcode_text(bundle.look.barcode, raw, rng))
    formats = zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.PDF417)
    (found,) = zxingcpp.read_barcodes(np.asarray(side), formats=formats)
    assert str(raw["name_en"].normalized) in found.text
    assert str(raw["nid_number"].normalized) in found.text


def test_every_side_says_specimen(name: str) -> None:
    """The heading and the marks are there even with no values or labels to print."""
    bundle = CARDS[name]
    bare = CardBundle(bundle.form, bundle.config, bundle.look.model_copy(update={"labels": ()}))
    empty = {f.name: Value(None, None) for f in bundle.form.fields}
    for side in (1, 2):
        image = np.asarray(render_side(bare, side, empty, "x"))
        heading = image[20:140, 40:-40]
        assert (heading > 200).mean() > 0.03
        assert (heading < 90).mean() > 0.5
        body = image[170:, 20:-20]
        assert (body == bundle.look.paper - 40).mean() > 0.02


@pytest.mark.parametrize("text", ["Government of X", "NATIONAL ID CARD", "বাংলাদেশ", "সরকার"])
def test_labels_that_name_the_state_are_refused(text: str) -> None:
    with pytest.raises(ValidationError, match="may not name the state"):
        Label(side=1, x=1, y=1, text=text, size_pt=6)


def test_too_few_cards_for_the_splits(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least 4"):
        generate_cards(CARDS["nid-smart"], count=3, seed=1, out=tmp_path, command="t")


def test_shifted_print_takes_the_truth_along() -> None:
    bundle = CARDS["nid-smart"]
    moved = shifted(bundle, np.random.default_rng(3), 2.0)
    before, after = bundle.form.field("nid_number").region, moved.form.field("nid_number").region
    assert before != after
    assert abs(after.x - before.x) <= 2
    label, was = moved.look.labels[1], bundle.look.labels[1]
    assert label.x - was.x == pytest.approx(after.x - before.x)
    assert shifted(bundle, np.random.default_rng(3), 0.0) is bundle
