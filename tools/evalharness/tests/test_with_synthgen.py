"""End to end on real generator output: edge-case tags flow into the report."""

from pathlib import Path

from evalharness.baselines import write_predictions
from evalharness.data import load_evaluation, load_forms
from evalharness.metrics import build_report
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.template import load_bundle

DEMO = REPO_ROOT / "forms" / "demo-aof"


def test_edge_cases_are_reported_separately(tmp_path: Path) -> None:
    rates = EdgeCaseRates.none().model_copy(update={"overwrite": 0.5, "blank_back": 1.0})
    config = load_config(DEMO / "synth.yaml").model_copy(update={"edge_cases": rates})
    generate_dataset(
        load_bundle(DEMO),
        config,
        count=2,
        seed=4,
        writer_count=4,
        out=tmp_path / "data",
        command="t",
    )
    manifest = tmp_path / "data" / "manifest.json"
    write_predictions(manifest, "oracle", tmp_path / "preds")
    report = build_report(
        load_evaluation(manifest, tmp_path / "preds", load_forms(REPO_ROOT / "forms")), "oracle"
    )
    assert "overwrite" in report.by_edge_case
    assert "none" in report.by_edge_case
    assert report.by_edge_case["overwrite"].accuracy.value == 1.0
    assert report.stp_by_document_case["blank_back"].n == 2
    assert report.forms == ["demo_bank.aof_individual@1.0.0"]


def test_verify_detects_changed_and_missing_files(tmp_path: Path) -> None:
    from evalharness.cli import main

    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    generate_dataset(
        load_bundle(DEMO), config, count=1, seed=2, writer_count=4, out=tmp_path / "d", command="t"
    )
    manifest = tmp_path / "d" / "manifest.json"
    assert main(["verify", "--dataset", str(manifest)]) == 0
    truth = tmp_path / "d" / "items" / "s000000" / "truth.json"
    truth.write_text(truth.read_text("utf-8").replace("synthgen", "tampered"), "utf-8")
    (tmp_path / "d" / "items" / "s000000" / "page-2.png").unlink()
    assert main(["verify", "--dataset", str(manifest)]) == 1
