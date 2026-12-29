"""The product's recognizers through the harness, with a stand-in for the text model."""

from __future__ import annotations

from pathlib import Path

import pytest

from evalharness import cli
from evalharness.data import load_evaluation, load_forms
from evalharness.metrics import build_report
from evalharness.systems import product
from ocricr.core.schemas.formdef import FieldType
from ocricr.recognition.api import Recognizers, default_recognizers
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.scan import PROFILES
from synthgen.template import load_bundle

DEMO = REPO_ROOT / "forms" / "demo-aof"


def test_marks_are_read_and_nothing_is_auto_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rates = EdgeCaseRates.none().model_copy(update={"blank_back": 1.0})
    config = load_config(DEMO / "synth.yaml").model_copy(update={"edge_cases": rates})
    generate_dataset(
        load_bundle(DEMO),
        config,
        count=1,
        seed=8,
        writer_count=4,
        out=tmp_path / "data",
        command="t",
        profile=PROFILES["clean"],
    )

    def without_text(*_args: object) -> Recognizers:
        return default_recognizers()

    monkeypatch.setattr(product, "load", without_text)
    manifest, out = tmp_path / "data" / "manifest.json", tmp_path / "preds"
    args = ["system", "--name", "product", "--dataset", str(manifest)]
    args += ["--forms", str(REPO_ROOT / "forms"), "--out", str(out)]
    assert cli.main(args) == 2  # a model must be named
    args += ["--models", "m", "--text-model", "m@1.0.0", "--trusted", "k.pub"]
    assert cli.main(args) == 0
    report = build_report(load_evaluation(manifest, out, load_forms(REPO_ROOT / "forms")), "p")
    for kind in (FieldType.CHECKBOX, FieldType.RADIO_GROUP, FieldType.SIGNATURE, FieldType.PHOTO):
        assert report.by_field_type[kind].accuracy.value == 1.0, kind
    assert report.summary.automation.k == 0
    assert report.timings is not None
    assert set(report.timings.stages) == {"register_and_crop", "recognize"}


def test_a_value_the_product_would_refuse_stays_as_read() -> None:
    form = next(iter(load_forms(REPO_ROOT / "forms").values()))
    assert product._normalized(form, "date_of_birth", "15031990") == "1990-03-15"
    assert product._normalized(form, "date_of_birth", "99999999") == "99999999"
    assert product._normalized(form, "nid_number", None) is None
