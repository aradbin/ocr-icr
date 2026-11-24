"""Scanner simulation and injected edge cases keep the ground truth exact."""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.formdef import CheckboxSpec, RadioGroupSpec, TextLineSpec
from ocricr.core.schemas.result import DocumentResult
from synthgen.config import EdgeCaseRates, SynthConfig, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.geometry import apply, scale_matrix
from synthgen.scan import PROFILES, scan
from synthgen.template import load_bundle, render_page

DEMO = REPO_ROOT / "forms" / "demo-aof"
BUNDLE = load_bundle(DEMO)
BASE = load_config(DEMO / "synth.yaml")


def config(**rates: float) -> SynthConfig:
    edge = EdgeCaseRates.none().model_copy(update=rates)
    return BASE.model_copy(update={"edge_cases": edge})


type Run = tuple[DatasetManifest, list[DocumentResult], list[dict[str, Any]]]


def run(
    out: Path, cfg: SynthConfig, profile: str = "none", count: int = 1, seed: int = 11
) -> Run:  # fmt: skip
    manifest = generate_dataset(
        BUNDLE, cfg, count=count, seed=seed, writer_count=4, out=out, command="t",
        profile=PROFILES[profile],
    )  # fmt: skip
    truths = [
        DocumentResult.model_validate_json((out / i.ground_truth.path).read_text("utf-8"))
        for i in manifest.items
    ]
    metas = [
        json.loads((out / "items" / i.item_id / "meta.json").read_text("utf-8"))
        for i in manifest.items
    ]
    return manifest, truths, metas


def finals(truth: DocumentResult) -> dict[str, object]:
    return {f.name: f.final.value if f.final else None for f in truth.fields}


def test_profile_none_is_identity() -> None:
    image = render_page(BUNDLE, 1)
    result = scan(image, 300, PROFILES["none"], np.random.default_rng(0))
    np.testing.assert_allclose(result.matrix, np.eye(3))
    assert result.image.tobytes() == image.tobytes()
    assert result.suffix == ".png"


@pytest.mark.parametrize("profile", ["clean", "typical", "harsh"])
def test_homography_tracks_registration_marks(tmp_path: Path, profile: str) -> None:
    """Truth homographies put every corner mark where it really is in the damaged scan."""
    manifest, truths, _ = run(tmp_path, config(), profile, count=3, seed=21)
    checked = 0
    for item, truth in zip(manifest.items, truths, strict=True):
        for page, ref in zip(truth.pages, item.pages, strict=True):
            if page.alignment is None or page.form_page is None:
                continue
            h = np.asarray(page.alignment.homography).reshape(3, 3)
            pixels = np.asarray(Image.open(tmp_path / ref.path).convert("L"))
            for anchor in BUNDLE.form.page(page.form_page).anchors:
                if anchor.kind != "corner_mark":
                    continue
                r = anchor.region
                (cx, cy), = apply(h, [(r.x + r.width / 2, r.y + r.height / 2)])  # fmt: skip
                half = int(r.width * page.quality.dpi_x / 25.4) if page.quality else 40
                y0, x0 = int(cy) - half, int(cx) - half
                if y0 < 0 or x0 < 0 or cy + half > pixels.shape[0] or cx + half > pixels.shape[1]:
                    continue  # skew or shift moved the mark off the scan, as real feeders do
                window = pixels[y0 : int(cy) + half, x0 : int(cx) + half]
                ys, xs = np.nonzero(window < 90)
                assert len(xs) > 0.5 * (half**2) / 4, (item.item_id, anchor.id)
                error = np.hypot(xs.mean() + x0 - cx, ys.mean() + y0 - cy)
                assert error < 3.0, (profile, item.item_id, anchor.id, error)
                checked += 1
    assert checked >= 12


def test_one_dpi_per_document(tmp_path: Path) -> None:
    _, truths, _ = run(tmp_path, config(blank_back=1.0), "harsh", count=4, seed=3)
    for truth in truths:
        dpis = {p.quality.dpi_x for p in truth.pages if p.quality}
        assert len(dpis) == 1
        (dpi,) = dpis
        assert truth.pages[0].width_px == round(2480 * dpi / 300)


def test_scanner_files_carry_dpi_and_format(tmp_path: Path) -> None:
    manifest, truths, _ = run(tmp_path, config(), "typical", count=2)
    for item, truth in zip(manifest.items, truths, strict=True):
        for page, ref in zip(truth.pages, item.pages, strict=True):
            assert ref.path.endswith(".jpg")  # the typical profile compresses like a scanner
            with Image.open(tmp_path / ref.path) as image:
                assert page.quality is not None
                assert round(image.info["dpi"][0]) == page.quality.dpi_x
                assert image.size == (page.width_px, page.height_px)


def test_edge_cases_never_change_unaffected_truth(tmp_path: Path) -> None:
    """Strike-throughs, overwrites and writing outside boxes change pixels, not the truth."""
    _, plain, _ = run(tmp_path / "a", config())
    _, messy, metas = run(
        tmp_path / "b", config(strike_through=0.5, overwrite=0.5, outside_box=1.0)
    )
    assert finals(plain[0]) == finals(messy[0])
    tags = {t for ts in metas[0]["field_edge_cases"].values() for t in ts}
    assert {"outside_box", "strike_through", "overwrite"} <= tags


def test_bangla_written_in_english_fields(tmp_path: Path) -> None:
    _, truths, metas = run(tmp_path, config(bangla_text=1.0))
    values = finals(truths[0])
    tagged = {n for n, t in metas[0]["field_edge_cases"].items() if "bangla_text" in t}
    assert tagged
    for name in tagged:
        assert isinstance(spec := BUNDLE.form.field(name).spec, TextLineSpec), spec
        text = values[name]
        assert isinstance(text, str)
        assert any("ঀ" <= c <= "৿" for c in text)


def test_scribbled_ticks_count_as_not_ticked(tmp_path: Path) -> None:
    _, plain, _ = run(tmp_path / "a", config())
    _, scribbled, metas = run(tmp_path / "b", config(scribbled_checkbox=1.0))
    before, after = finals(plain[0]), finals(scribbled[0])
    for f in BUNDLE.form.fields:
        if isinstance(f.spec, CheckboxSpec):
            assert after[f.name] is False
            assert "scribbled_checkbox" in metas[0]["field_edge_cases"][f.name]
        elif isinstance(f.spec, RadioGroupSpec):
            assert after[f.name] == before[f.name]  # the real choice is still ticked


def test_missing_required_fields(tmp_path: Path) -> None:
    _, truths, metas = run(tmp_path, config(missing_required=1.0))
    values = finals(truths[0])
    missing = {n for n, t in metas[0]["field_edge_cases"].items() if "missing_required" in t}
    assert missing
    assert all(values[n] is None for n in missing)
    assert all(BUNDLE.form.field(n).required for n in missing)


def test_document_level_cases(tmp_path: Path) -> None:
    _, truths, metas = run(tmp_path, config(blank_back=1.0, attachment=1.0, page_order_swapped=1.0))
    roles = [(p.role, p.form_page) for p in truths[0].pages]
    assert roles == [("form_page", 2), ("blank", None), ("form_page", 1), ("blank", None),
                     ("attachment", None)]  # fmt: skip
    assert truths[0].pages[1].quality is not None
    assert truths[0].pages[1].quality.is_blank
    assert set(metas[0]["document_edge_cases"]) == {
        "blank_back",
        "attachment",
        "page_order_swapped",
    }


def test_missing_page(tmp_path: Path) -> None:
    _, truths, metas = run(tmp_path, config(missing_page=1.0))
    truth = truths[0]
    assert [p.form_page for p in truth.pages] == [1]
    for result in truth.fields:
        if BUNDLE.form.field(result.name).page == 2:
            assert result.location is None
            assert result.final is not None
            assert result.final.value is None
    assert metas[0]["document_edge_cases"] == ["missing_page"]


def test_stamps_record_overlapped_fields(tmp_path: Path) -> None:
    _, _, metas = run(tmp_path, config(stamp=1.0), count=2)
    for meta in metas:
        assert [s["page"] for s in meta["stamps"]] == [1, 2]
        assert all(s["over_fields"] for s in meta["stamps"])


def test_damaged_generation_is_deterministic(tmp_path: Path) -> None:
    cfg = load_config(DEMO / "synth.yaml")
    for name in ("a", "b"):
        run(tmp_path / name, cfg, "harsh", count=2, seed=9)
    files = sorted(
        p.relative_to(tmp_path / "a") for p in (tmp_path / "a").rglob("*") if p.is_file()
    )
    for rel in files:
        assert (tmp_path / "a" / rel).read_bytes() == (tmp_path / "b" / rel).read_bytes(), rel


def test_registration_marks_project_inside_page() -> None:
    corners = apply(scale_matrix(300), [(0, 0), (210, 297)])
    assert np.allclose(corners, np.array([[0.0, 0.0], [2480.3, 3507.9]]), atol=0.5)
