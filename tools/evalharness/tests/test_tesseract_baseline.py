"""The Tesseract baseline on clean synthetic scans. Skipped where Tesseract is not installed."""

import shutil
from pathlib import Path

import pytest

from evalharness.data import load_evaluation, load_form_dirs
from evalharness.metrics import build_report
from evalharness.systems import tesseract
from ocricr.core.schemas.formdef import Charset, FieldType
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.scan import PROFILES
from synthgen.template import load_bundle

pytestmark = pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract not installed")
DEMO = REPO_ROOT / "forms" / "demo-aof"


def test_baseline_end_to_end(tmp_path: Path) -> None:
    rates = EdgeCaseRates.none().model_copy(update={"blank_back": 1.0, "page_order_swapped": 1.0})
    config = load_config(DEMO / "synth.yaml").model_copy(update={"edge_cases": rates})
    generate_dataset(
        load_bundle(DEMO),
        config,
        count=2,
        seed=8,
        writer_count=4,
        out=tmp_path / "data",
        command="t",
        profile=PROFILES["clean"],
    )
    found = load_form_dirs(REPO_ROOT / "forms")
    forms = {k: f for k, (f, _) in found.items()}
    dirs = {k: d for k, (_, d) in found.items()}
    manifest = tmp_path / "data" / "manifest.json"
    assert tesseract.write_predictions(manifest, dirs, forms, tmp_path / "preds") == 2
    report = build_report(load_evaluation(manifest, tmp_path / "preds", forms), "tesseract")
    # Pages were swapped and interleaved with blank backs: every field must still be found.
    assert report.summary.fields == 68
    for kind in ("checkbox", "radio_group", "signature", "photo"):
        assert report.by_field_type[kind].accuracy.value == 1.0, kind
    assert report.timings is not None
    assert set(report.timings.stages) == {"page_match", "recognize"}


def test_normalizers() -> None:
    form = next(iter(load_form_dirs(REPO_ROOT / "forms").values()))[0]
    assert tesseract.normalize(form.field("father_name"), "  Abdul   Karim ") == "ABDUL KARIM"
    assert tesseract.normalize(form.field("nid_number"), "12 34x5") == "12345"
    assert tesseract.normalize(form.field("date_of_birth"), "15031990") == "1990-03-15"
    assert tesseract.normalize(form.field("date_of_birth"), "1503") == "1503"
    assert tesseract.normalize(form.field("email"), "A.B @Example.COM") == "a.b@example.com"
    assert form.field("applicant_name").charset is Charset.LATIN_UPPER
    assert form.field("kyc_verified").type is FieldType.CHECKBOX
