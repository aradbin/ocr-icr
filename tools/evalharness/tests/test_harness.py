import json
from pathlib import Path

import pytest

from evalharness.baselines import corrupt, write_predictions
from evalharness.cli import main
from evalharness.data import EvaluationInputError, load_evaluation, load_forms
from evalharness.metrics import Report, build_report
from ocricr.core.schemas.dataset import DatasetManifest, Split
from ocricr.core.schemas.result import DocumentResult

from .conftest import write_dataset


def evaluate(manifest: Path, kind: str, splits: set[Split] | None = None) -> Report:
    preds = manifest.parent / f"preds-{kind}"
    write_predictions(manifest, kind, preds, seed=1)
    forms = load_forms(manifest.parent / "forms")
    return build_report(load_evaluation(manifest, preds, forms, splits), kind)


def test_oracle_scores_perfectly(dataset: Path) -> None:
    report = evaluate(dataset, "oracle")
    s = report.summary
    assert s.accuracy.value == s.automation.value == s.auto_accuracy.value == 1.0
    assert s.cer == 0.0
    assert report.stp.value == 1.0
    assert set(report.by_field_type) == {
        "char_boxes", "text_line", "date", "radio_group", "checkbox", "photo", "signature",
    }  # fmt: skip


def test_null_system_automates_nothing(dataset: Path) -> None:
    report = evaluate(dataset, "null")
    s = report.summary
    assert s.automation.value == 0.0
    assert s.auto_accuracy.n == 0
    assert report.stp.value == 0.0
    assert all(t.status == "no_auto_accepted" for t in report.targets)


def test_noisy_system_matches_its_construction(tmp_path: Path) -> None:
    """Confidence ~ U(0.5, 1) and wrong with probability 1 - c: accuracy ~ 75%, and auto-accepted
    fields (c >= 0.9) are right ~95% of the time. Both must fall inside the reported intervals."""
    manifest = write_dataset(tmp_path, 400, seed=3)
    s = evaluate(manifest, "noisy").summary
    assert s.accuracy.n == 400 * 7
    assert s.accuracy.ci_low <= 0.75 <= s.accuracy.ci_high
    assert s.automation.ci_low <= 0.2 <= s.automation.ci_high
    assert s.auto_accuracy.ci_low <= 0.95 <= s.auto_accuracy.ci_high


def test_target_requires_lower_bound(tmp_path: Path) -> None:
    small = evaluate(write_dataset(tmp_path / "s", 50), "oracle")
    status = {t.scope: t.status for t in small.targets}
    assert status["criticality:critical"] == "insufficient_evidence"  # 100% but too few samples
    big = evaluate(write_dataset(tmp_path / "b", 300), "oracle")
    status = {t.scope: t.status for t in big.targets}
    assert status["criticality:critical"] == "met"  # 900 critical fields, zero errors
    assert status["field:date_of_birth"] == "insufficient_evidence"  # 300 < ~740 needed for 99.9%


def test_split_filter_and_missing_predictions(dataset: Path) -> None:
    preds = dataset.parent / "preds"
    write_predictions(dataset, "oracle", preds)
    (preds / "d00000.json").unlink()
    forms = load_forms(dataset.parent / "forms")
    evaluation = load_evaluation(dataset, preds, forms)
    report = build_report(evaluation, "x")
    assert evaluation.missing_predictions == ["d00000"]
    assert report.summary.accuracy.k == report.summary.accuracy.n - 7
    assert any("no prediction file" in w for w in report.warnings)
    test_only = load_evaluation(dataset, preds, forms, {Split.TEST})
    assert {r.split for r in test_only.records} == {Split.TEST}


def test_report_never_contains_field_values(dataset: Path) -> None:
    """Reports are aggregate-only: no truth or predicted value may appear (BUILD_PLAN §5.2)."""
    text = evaluate(dataset, "noisy").model_dump_json()
    manifest = DatasetManifest.model_validate_json(dataset.read_text("utf-8"))
    for item in manifest.items:
        truth = DocumentResult.model_validate_json(
            (dataset.parent / item.ground_truth.path).read_text("utf-8")
        )
        for f in truth.fields:
            assert f.final is not None
            for v in (f.final.value, f.final.normalized):
                if isinstance(v, str) and len(v) >= 4 and v not in {"savings", "current"}:
                    assert v not in text, f.name


def test_unknown_form_is_an_error(dataset: Path) -> None:
    write_predictions(dataset, "null", dataset.parent / "p")
    with pytest.raises(EvaluationInputError, match="no Form Definition"):
        load_evaluation(dataset, dataset.parent / "p", {})
    tiny = write_dataset(dataset.parent / "tiny", 2)  # both documents are in the train split
    write_predictions(tiny, "null", tiny.parent / "p")
    with pytest.raises(EvaluationInputError, match="no items"):
        load_evaluation(tiny, tiny.parent / "p", load_forms(tiny.parent / "forms"), {Split.TEST})


def test_corrupt_always_changes_value() -> None:
    import random

    rng = random.Random(0)
    for value in ["রহিম", "0171", "ABC", "", None, True, False, "Q", "7"]:
        assert corrupt(value, rng) != value


def test_cli_baseline_and_run(dataset: Path, capsys: pytest.CaptureFixture[str]) -> None:
    preds, out = dataset.parent / "cli-preds", dataset.parent / "report"
    baseline = ["baseline", "--kind", "oracle", "--dataset", str(dataset), "--out", str(preds)]
    assert main(baseline) == 0
    assert "wrote 40 oracle predictions" in capsys.readouterr().out
    run = [
        "run",
        "--dataset",
        str(dataset),
        "--predictions",
        str(preds),
        "--forms",
        str(dataset.parent / "forms"),
        "--out",
        str(out),
        "--split",
        "test",
        "--no-timestamp",
    ]
    assert main(run) == 0
    text = capsys.readouterr().out
    assert "# Evaluation: cli-preds" in text
    assert "Synthetic data" in text
    report = json.loads((out / "report.json").read_text("utf-8"))
    assert report["created_at"] is None
    assert report["dataset"]["splits"] == ["test"]
    assert (out / "summary.md").read_text("utf-8") == text
