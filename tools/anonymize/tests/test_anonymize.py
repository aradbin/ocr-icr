"""Privacy tools, tested on synthetic forms standing in for real scans."""

import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from PIL.PngImagePlugin import PngInfo

from anonymize.cli import main
from anonymize.pseudonymize import MASK_GREY, UnsupportedFileError, load_pages
from anonymize.replace import RESIDUAL_LIMIT, _grow, replace_document
from evalharness.baselines import write_predictions
from evalharness.data import load_evaluation, load_form_dirs, load_forms
from evalharness.imaging import INK_DELTA, field_crop, ink_ratio, match_pages, page_view
from labeling.export import export_bundle
from labeling.labels import build_dataset
from labeling.models import Bundle, LabelEvent
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import FieldType
from ocricr.core.schemas.result import DocumentResult
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.scan import PROFILES
from synthgen.template import load_bundle
from synthgen.writers import make_writer

DEMO = REPO_ROOT / "forms" / "demo-aof"
FORMS = load_form_dirs(REPO_ROOT / "forms")
FORM, FORM_DIR = FORMS["demo_bank.aof_individual@1.0.0"]
TEMPLATES = {p.number: Image.open(FORM_DIR / p.template.path) for p in FORM.pages if p.template}
BANK_REF = "ACC-2026-BANK_REF-REF"


def synthetic(out: Path, count: int, **rates: float) -> Path:
    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none().model_copy(update=rates)}
    )
    generate_dataset(
        load_bundle(DEMO),
        config,
        count=count,
        seed=21,
        writer_count=4,
        out=out,
        command="t",
        profile=PROFILES["clean"],
    )
    return out / "manifest.json"


@pytest.fixture(scope="module")
def intake(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two 'bank' documents with identifying file names and metadata."""
    root = tmp_path_factory.mktemp("intake")
    manifest = DatasetManifest.model_validate_json(synthetic(root / "src", 2).read_text("utf-8"))
    docs = []
    for i, item in enumerate(manifest.items):
        files = []
        for n, ref in enumerate(item.pages, start=1):
            info = PngInfo()
            info.add_text("Author", "Md Rahim Uddin")
            info.add_text("Comment", BANK_REF)
            name = f"{BANK_REF}-{i}-page{n}.png"
            Image.open(root / "src" / ref.path).save(root / name, pnginfo=info)
            files.append(name)
        docs.append(
            {
                "bank_ref": f"{BANK_REF}-{i}",
                "branch": "Mirpur Branch",
                "form_id": item.form_id,
                "form_version": item.form_version,
                "files": files,
            }
        )
    (root / "intake.json").write_text(json.dumps(docs), "utf-8")
    return root / "intake.json"


@pytest.fixture(scope="module")
def pseudo(intake: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("pseudo")
    mapping = tmp_path_factory.mktemp("secure") / "mapping.json"
    assert (
        main(
            [
                "pseudonymize",
                "--intake",
                str(intake),
                "--forms",
                str(REPO_ROOT / "forms"),
                "--out",
                str(out),
                "--mapping-out",
                str(mapping),
            ]
        )
        == 0
    )
    return out


def test_identifiers_and_metadata_are_gone(pseudo: Path) -> None:
    for path in pseudo.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for needle in (BANK_REF.encode(), b"Rahim", b"Mirpur"):
                assert needle not in data, (path.name, needle)
    scans = json.loads((pseudo / "scans.json").read_text("utf-8"))
    assert [s["item_id"] for s in scans] == ["r000000", "r000001"]
    assert scans[0]["group_key"] == scans[1]["group_key"]  # same branch, same opaque group
    assert scans[0]["group_key"].startswith("g")
    with Image.open(pseudo / scans[0]["pages"][0]["path"]) as image:
        assert set(image.info) <= {"dpi"}


def test_mapping_is_kept_apart(intake: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert (
        main(
            [
                "pseudonymize",
                "--intake",
                str(intake),
                "--forms",
                str(REPO_ROOT / "forms"),
                "--out",
                str(out),
                "--mapping-out",
                str(out / "mapping.json"),
            ]
        )
        == 2
    )


def test_photos_and_signatures_are_masked(pseudo: Path) -> None:
    masked = json.loads((pseudo / "masked.json").read_text("utf-8"))
    presence = {f.name for f in FORM.fields if f.type in {FieldType.PHOTO, FieldType.SIGNATURE}}
    assert set(masked["r000000"]) == presence
    scans = json.loads((pseudo / "scans.json").read_text("utf-8"))
    pages = [Image.open(pseudo / p["path"]) for p in scans[0]["pages"]]
    numbers = match_pages(pages, TEMPLATES)
    for page, number in zip(pages, numbers, strict=True):
        assert number is not None
        view = page_view(page, TEMPLATES[number], FORM.page(number))
        for f in FORM.fields:
            if f.page == number and f.name in presence:
                crop = field_crop(view, f.region, margin_mm=-2.0)
                values = np.asarray(Image.open(pseudo / scans[0]["pages"][number - 1]["path"]))
                x, y = crop.origin
                h, w = crop.ink.shape
                assert np.all(values[y : y + h, x : x + w] == MASK_GREY), f.name


def test_masked_fields_are_not_labeled_and_not_scored(pseudo: Path, tmp_path: Path) -> None:
    bundle = export_bundle(
        pseudo / "scans.json", FORMS, ["a01", "a02"], tmp_path / "b", provenance="real-controlled"
    )
    masked = json.loads((pseudo / "masked.json").read_text("utf-8"))
    assert len(bundle.tasks) == 2 * 34 - sum(len(v) for v in masked.values())
    assert not {t.field for t in bundle.tasks} & set(masked["r000000"])
    events = [
        LabelEvent(
            task_id=t.task_id,
            annotator=a,
            value=None,
            at=datetime(2026, 1, 1, tzinfo=UTC),
            duration_ms=1,
            guide_version="1.0.0",
        )
        for t in bundle.tasks
        for a in t.assigned_to
    ]
    reloaded = Bundle.model_validate_json((tmp_path / "b" / "bundle.json").read_text("utf-8"))
    manifest = build_dataset(reloaded, events, tmp_path / "b", tmp_path / "g", "g", "1.0.0")
    assert manifest.provenance.value == "real-controlled"
    meta = json.loads((tmp_path / "g" / "items" / "r000000" / "meta.json").read_text("utf-8"))
    assert {n for n, tags in meta["field_edge_cases"].items() if tags == ["masked"]} == set(
        masked["r000000"]
    )


def test_erasing_removes_all_handwriting(tmp_path: Path) -> None:
    manifest = DatasetManifest.model_validate_json(synthetic(tmp_path, 1).read_text("utf-8"))
    pages = [Image.open(tmp_path / p.path).convert("L") for p in manifest.items[0].pages]
    result = replace_document(
        pages,
        FORM,
        TEMPLATES,
        load_config(DEMO / "synth.yaml"),
        make_writer(0, 0),
        np.random.default_rng(0),
        write=False,
    )
    # Synthetic signatures may run past their box: those are the only flags expected here.
    signatures = {f.name for f in FORM.fields if f.type is FieldType.SIGNATURE}
    assert {n for r in result.reports for n in r.flagged} <= signatures
    before = after = 0
    for original, erased, number in zip(
        pages, result.pages, match_pages(pages, TEMPLATES), strict=True
    ):
        assert number is not None
        old, new = (
            page_view(original, TEMPLATES[number], FORM.page(number)),
            page_view(erased, TEMPLATES[number], FORM.page(number)),
        )
        for f in FORM.fields:
            if f.page == number:
                before += ink_ratio(old, f.region) > 0.005
                after += ink_ratio(new, f.region) > 0.005
                # No ghosts: where the strokes used to be, the erased image must be no darker than
                # the paper around them (a contrast stretch would reveal any difference).
                before_crop = field_crop(old, f.region, margin_mm=-0.5)
                strokes = before_crop.ink > INK_DELTA
                if strokes.sum() < 50:
                    continue
                x, y = before_crop.origin
                h, w = strokes.shape
                darkness = 255 - new.scan[y : y + h, x : x + w]
                tx, ty = x - before_crop.shift[0], y - before_crop.shift[1]
                near_print = _grow(new.template[ty : ty + h, tx : tx + w] < 250, 3)
                paper = ~_grow(strokes, 4) & ~_grow(before_crop.ink > 5, 1) & ~near_print
                away = strokes & ~near_print
                if away.sum() < 50:
                    continue
                gap = float(darkness[away].mean() - darkness[paper].mean())
                assert gap < 3.0, (f.name, gap)
    assert before > 20  # the form was filled in
    assert after == 0  # and nothing of it remains


def test_replacement_writes_new_values(tmp_path: Path) -> None:
    manifest = DatasetManifest.model_validate_json(synthetic(tmp_path, 1).read_text("utf-8"))
    item = manifest.items[0]
    truth = DocumentResult.model_validate_json(
        (tmp_path / item.ground_truth.path).read_text("utf-8")
    )
    original = {f.name: f.final.value for f in truth.fields if f.final}
    pages = [Image.open(tmp_path / p.path).convert("L") for p in item.pages]
    result = replace_document(
        pages,
        FORM,
        TEMPLATES,
        load_config(DEMO / "synth.yaml"),
        make_writer(3, 9),
        np.random.default_rng(9),
    )
    texts = [n for n, v in original.items() if isinstance(v, str) and len(v) > 3]
    changed = sum(result.values[n].written != original[n] for n in texts)
    assert changed >= 0.8 * len(texts)
    for page, number in zip(result.pages, match_pages(result.pages, TEMPLATES), strict=True):
        assert number is not None
        view = page_view(page, TEMPLATES[number], FORM.page(number))
        for f in FORM.fields:
            written = result.values[f.name].written
            if (
                f.page == number
                and written not in (None, "", False)
                and f.type.value != "radio_group"
            ):
                assert ink_ratio(view, f.region) > 0.003, f.name


def test_writing_outside_boxes_is_flagged_for_review(tmp_path: Path) -> None:
    manifest = DatasetManifest.model_validate_json(
        synthetic(tmp_path, 1, outside_box=1.0).read_text("utf-8")
    )
    pages = [Image.open(tmp_path / p.path).convert("L") for p in manifest.items[0].pages]
    result = replace_document(
        pages,
        FORM,
        TEMPLATES,
        load_config(DEMO / "synth.yaml"),
        make_writer(0, 0),
        np.random.default_rng(0),
        write=False,
    )
    assert result.needs_review
    assert any(r.flagged for r in result.reports)
    assert all(
        v > RESIDUAL_LIMIT for r in result.reports for n, v in r.residual.items() if n in r.flagged
    )


def test_cli_replace_end_to_end(pseudo: Path, tmp_path: Path) -> None:
    out = tmp_path / "derived"
    assert (
        main(
            [
                "replace",
                "--scans",
                str(pseudo / "scans.json"),
                "--forms",
                str(REPO_ROOT / "forms"),
                "--out",
                str(out),
            ]
        )
        == 0
    )
    review = json.loads((out / "review.json").read_text("utf-8"))
    assert set(review) == {"r000000", "r000001"}
    write_predictions(out / "manifest.json", "oracle", tmp_path / "p")
    evaluation = load_evaluation(
        out / "manifest.json", tmp_path / "p", load_forms(REPO_ROOT / "forms")
    )
    assert len(evaluation.records) == 2 * 34


def test_file_decoding_rules(tmp_path: Path) -> None:
    (tmp_path / "x.pdf").write_bytes(b"%PDF-1.7")
    with pytest.raises(UnsupportedFileError, match="PDF"):
        load_pages(tmp_path / "x.pdf")
    frames = [Image.new("L", (40, 30), v) for v in (10, 200)]
    frames[0].save(tmp_path / "two.tif", save_all=True, append_images=frames[1:])
    pages = load_pages(tmp_path / "two.tif")
    assert [p.getpixel((0, 0)) for p in pages] == [10, 200]
