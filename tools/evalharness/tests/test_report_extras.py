import random
from datetime import timedelta
from pathlib import Path

import pytest

from evalharness import calibration as cal
from evalharness.baselines import write_predictions
from evalharness.cli import main
from evalharness.data import load_evaluation, load_forms
from evalharness.diff import diff, render_diff
from evalharness.html import _spread, _ticks, render_html
from evalharness.metrics import Report, build_report
from ocricr.core.schemas.dataset import DatasetManifest
from ocricr.core.schemas.result import ComponentRef, DocumentResult, StageRun

from .conftest import write_dataset


def evaluate(manifest: Path, kind: str, seed: int = 1) -> Report:
    preds = manifest.parent / f"preds-{kind}-{seed}"
    write_predictions(manifest, kind, preds, seed=seed)
    return build_report(
        load_evaluation(manifest, preds, load_forms(manifest.parent / "forms")), kind
    )


def test_ece_of_calibrated_and_overconfident_systems() -> None:
    rng = random.Random(0)
    calibrated = []
    for _ in range(20000):
        c = rng.uniform(0.5, 1)
        calibrated.append((c, rng.random() < c))
    overconfident = [(0.99, ok) for _, ok in calibrated]
    ece_good = cal.expected_calibration_error(calibrated)
    ece_bad = cal.expected_calibration_error(overconfident)
    assert ece_good is not None
    assert ece_good < 0.02
    assert ece_bad is not None
    assert ece_bad == pytest.approx(0.99 - 0.75, abs=0.02)
    assert cal.expected_calibration_error([]) is None


def test_reliability_bins() -> None:
    points = [(0.95, True), (0.95, False), (1.0, True), (0.15, False)]
    bins = cal.reliability(points)
    assert [(lo, n) for lo, _, n, _, _ in bins] == [(0.1, 1), (0.9, 3)]
    assert bins[1][4] == pytest.approx(2 / 3)


def test_risk_coverage_and_threshold() -> None:
    points = [(0.99, True)] * 900 + [(0.6, True)] * 50 + [(0.6, False)] * 50
    curve = cal.risk_coverage(points)
    assert curve[0] == (0.99, 0.9, 1.0)
    assert curve[-1] == (0.6, 1.0, 0.95)
    found = cal.threshold_for_target(points, 0.99)
    assert found is not None
    threshold, coverage, right, accepted = found
    assert (threshold, coverage, right, accepted) == (0.99, 0.9, 900, 900)
    assert cal.threshold_for_target(points, 0.999) is None  # 900 perfect fields can't prove 99.9%
    assert cal.aurc(points) is not None
    assert cal.aurc([]) is None


def test_risk_coverage_is_downsampled_but_keeps_ends() -> None:
    points = [(i / 5000, i % 3 != 0) for i in range(5000)]
    curve = cal.risk_coverage(points, max_points=50)
    assert len(curve) == 50
    assert curve[-1][1] == 1.0
    coverages = [c for _, c, _ in curve]
    assert coverages == sorted(coverages)


def test_report_has_calibration_and_operating_points(tmp_path: Path) -> None:
    report = evaluate(write_dataset(tmp_path, 300, seed=2), "noisy")
    assert set(report.calibration) == {"all", "critical", "standard"}
    allc = report.calibration["all"]
    assert allc.ece is not None
    assert allc.ece < 0.05  # the noisy system is calibrated by construction
    crit = report.calibration["critical"].operating_point
    assert crit is not None
    assert crit.target == 0.995
    assert report.timings is None


def test_timings_from_stage_records(dataset: Path) -> None:
    preds = dataset.parent / "timed"
    write_predictions(dataset, "oracle", preds)
    for path in preds.glob("*.json"):
        result = DocumentResult.model_validate_json(path.read_text("utf-8"))
        start = result.history[0].at
        stages = tuple(
            StageRun(
                stage=name,
                component=ComponentRef(name=name, version="0.1.0"),
                started_at=start + timedelta(seconds=i),
                finished_at=start + timedelta(seconds=i + 1),
            )
            for i, name in enumerate(["preprocess", "recognize"])
        )
        path.write_text(result.model_copy(update={"stages": stages}).model_dump_json(), "utf-8")
    report = build_report(
        load_evaluation(dataset, preds, load_forms(dataset.parent / "forms")), "t"
    )
    assert report.timings is not None
    assert report.timings.document_p95_s == pytest.approx(2.0)
    assert report.timings.stages["recognize"].runs == 40
    assert report.timings.pages_per_hour_single_worker == pytest.approx(1800)


def test_html_is_self_contained_and_value_free(tmp_path: Path) -> None:
    manifest = write_dataset(tmp_path, 60, seed=4)
    page = render_html(evaluate(manifest, "noisy"))
    assert page.startswith("<!doctype html>")
    for needle in ("http://", "https://", "<link", "src="):
        assert needle not in page  # opens offline: no external resources
    assert "Reliability: all fields" in page
    assert "Accuracy vs automation" in page
    assert "prefers-color-scheme:dark" in page
    data = DatasetManifest.model_validate_json(manifest.read_text("utf-8"))
    for item in data.items:
        truth = DocumentResult.model_validate_json(
            (tmp_path / item.ground_truth.path).read_text("utf-8")
        )
        for f in truth.fields:
            assert f.final is not None
            v = f.final.value
            if isinstance(v, str) and len(v) >= 4 and v not in {"savings", "current"}:
                assert v not in page


def test_chart_helpers() -> None:
    assert _ticks(0.0, 1.0) == [0.0, 0.25, 0.5, 0.75, 1.0]
    assert _ticks(0.7, 1.0) == [0.7, 0.8, 0.9, 1.0]
    assert _ticks(0.95, 1.0) == [0.95, 0.96, 0.97, 0.98, 0.99, 1.0]
    assert _spread([(100.0, "a"), (105.0, "b")]) == {"a": 100.0, "b": 114.0}


def test_diff_flags_critical_regressions(tmp_path: Path) -> None:
    manifest = write_dataset(tmp_path, 300, seed=6)
    oracle, noisy = evaluate(manifest, "oracle"), evaluate(manifest, "noisy")
    worse = diff(oracle, noisy)
    assert worse.same_dataset
    assert "criticality:critical accuracy" in worse.regressions
    assert "field:nid_number accuracy" in worse.regressions
    assert all(not r.startswith("field:applicant_name") for r in worse.regressions)  # not critical
    assert "Critical regressions:" in render_diff(worse)
    better = diff(noisy, oracle)
    assert better.regressions == []
    assert any(c.verdict == "improvement" for c in better.changes)
    same = diff(oracle, oracle)
    assert same.regressions == []


def test_cli_writes_html_and_diff_exit_codes(
    dataset: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = dataset.parent
    for kind in ("oracle", "noisy"):
        main(["baseline", "--kind", kind, "--dataset", str(dataset), "--out", str(root / kind)])
        main(
            [
                "run",
                "--dataset",
                str(dataset),
                "--predictions",
                str(root / kind),
                "--forms",
                str(root / "forms"),
                "--out",
                str(root / f"r-{kind}"),
                "--no-timestamp",
            ]
        )
        assert (root / f"r-{kind}" / "report.html").is_file()
    base, cand = root / "r-oracle" / "report.json", root / "r-noisy" / "report.json"
    assert (
        main(["diff", "--base", str(base), "--candidate", str(cand), "--out", str(root / "d1")])
        == 1
    )
    assert (
        main(["diff", "--base", str(cand), "--candidate", str(base), "--out", str(root / "d2")])
        == 0
    )
    assert (root / "d1" / "diff.md").read_text("utf-8").startswith("# Diff: noisy vs oracle")
