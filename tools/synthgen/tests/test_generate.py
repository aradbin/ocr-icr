import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from ocricr.core.schemas.dataset import DatasetManifest, Split
from ocricr.core.schemas.formdef import PresenceSpec
from ocricr.core.schemas.lifecycle import DocumentState, FieldState
from ocricr.core.schemas.result import DocumentResult
from synthgen.cli import main
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.template import load_bundle, render_page

DEMO = REPO_ROOT / "forms" / "demo-aof"
BUNDLE = load_bundle(DEMO)
CONFIG = load_config(DEMO / "synth.yaml").model_copy(update={"edge_cases": EdgeCaseRates.none()})


@pytest.fixture(scope="module")
def dataset(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, DatasetManifest]:
    out = tmp_path_factory.mktemp("synth")
    manifest = generate_dataset(
        BUNDLE, CONFIG, count=6, seed=7, writer_count=4, out=out, command="test"
    )
    return out, manifest


def truths(out: Path, manifest: DatasetManifest) -> list[DocumentResult]:
    return [
        DocumentResult.model_validate_json((out / i.ground_truth.path).read_text("utf-8"))
        for i in manifest.items
    ]


def test_manifest_is_valid_and_split_by_writer(dataset: tuple[Path, DatasetManifest]) -> None:
    out, manifest = dataset
    reloaded = DatasetManifest.model_validate_json((out / "manifest.json").read_text("utf-8"))
    assert reloaded == manifest
    assert len(manifest.items) == 6
    assert {i.split for i in manifest.items} == set(Split)
    for item in manifest.items:
        for ref in (*item.pages, item.ground_truth):
            assert hashlib.sha256((out / ref.path).read_bytes()).hexdigest() == ref.sha256


def test_truth_is_complete_and_final(dataset: tuple[Path, DatasetManifest]) -> None:
    out, manifest = dataset
    for truth in truths(out, manifest):
        assert truth.state is DocumentState.VERIFIED
        assert [f.name for f in truth.fields] == [f.name for f in BUNDLE.form.fields]
        assert all(f.state is FieldState.FINAL and f.final is not None for f in truth.fields)
        for f in BUNDLE.form.fields:
            result = next(r for r in truth.fields if r.name == f.name)
            assert result.final is not None
            if f.required and not isinstance(f.spec, PresenceSpec):
                assert result.final.value not in (None, ""), f.name


def test_normalized_values(dataset: tuple[Path, DatasetManifest]) -> None:
    out, manifest = dataset
    for truth in truths(out, manifest):
        final = {f.name: f.final for f in truth.fields}
        dob = final["date_of_birth"]
        assert dob is not None
        assert isinstance(dob.normalized, str)
        day, month, year = dob.normalized[8:10], dob.normalized[5:7], dob.normalized[:4]
        assert dob.value == day + month + year
        name = final["applicant_name"]
        assert name is not None
        assert name.value == name.normalized  # capital letters in boxes


def _ink(image: Image.Image, template: Image.Image, quad: list[tuple[float, float]]) -> int:
    xs, ys = [p[0] for p in quad], [p[1] for p in quad]
    box = (int(min(xs)) + 4, int(min(ys)) + 4, int(max(xs)) - 4, int(max(ys)) - 4)
    a = np.asarray(image.crop(box), dtype=np.int16)
    b = np.asarray(template.crop(box), dtype=np.int16)
    return int(((b - a) > 60).sum())


def test_ink_appears_exactly_where_truth_says(dataset: tuple[Path, DatasetManifest]) -> None:
    """Ground-truth locations and values agree with the rendered pixels for every field."""
    out, manifest = dataset
    templates = {p.number: render_page(BUNDLE, p.number) for p in BUNDLE.form.pages}
    checked = 0
    for item, truth in zip(manifest.items, truths(out, manifest), strict=True):
        images = {
            p.form_page: Image.open(out / ref.path)
            for p, ref in zip(truth.pages, item.pages, strict=True)
        }
        pages = {p.page_id: p.form_page for p in truth.pages}
        for result in truth.fields:
            assert result.location is not None
            assert result.final is not None
            form_page = pages[result.location.page_id]
            assert form_page is not None
            quad = [(p.x, p.y) for p in result.location.quad.points]
            ink = _ink(images[form_page], templates[form_page], quad)
            filled = result.final.value not in (None, "", False)
            assert (ink > 20) == filled, (item.item_id, result.name, ink)
            checked += 1
    assert checked == 6 * len(BUNDLE.form.fields)


def test_generation_is_deterministic(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    for out in (a, b):
        generate_dataset(BUNDLE, CONFIG, count=2, seed=3, writer_count=4, out=out, command="t")
    files = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
    assert files
    for rel in files:
        assert (a / rel).read_bytes() == (b / rel).read_bytes(), rel


def test_different_seeds_differ(tmp_path: Path) -> None:
    for seed in (1, 2):
        out = tmp_path / str(seed)
        generate_dataset(BUNDLE, CONFIG, count=1, seed=seed, writer_count=4, out=out, command="t")
    one = (tmp_path / "1" / "items/s000000/truth.json").read_text("utf-8")
    two = (tmp_path / "2" / "items/s000000/truth.json").read_text("utf-8")
    assert one != two


def test_cli_generate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "cli"
    args = ["generate", "--form", str(DEMO), "--count", "1", "--seed", "5", "--writers", "4",
            "--out", str(out), "--profile", "clean", "--no-edge-cases"]  # fmt: skip
    assert main(args) == 0
    assert "wrote 1 items" in capsys.readouterr().out
    manifest = json.loads((out / "manifest.json").read_text("utf-8"))
    assert manifest["generator"].startswith("synthgen generate --form")
    assert manifest["generator"].endswith("--profile clean --no-edge-cases")
