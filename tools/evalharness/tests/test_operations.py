"""Alignment and handling-time reports (plan §12.1, §12.2) on real generator output."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from evalharness.baselines import write_predictions
from evalharness.data import load_evaluation, load_forms
from evalharness.html import render_html
from evalharness.metrics import Report, build_report
from evalharness.operations import corner_error_mm
from evalharness.summary import render
from ocricr.core.ids import UserId
from ocricr.core.schemas.result import (
    Alignment,
    DocumentResult,
    FieldResult,
    PageResult,
    Provenance,
    ReviewAction,
)
from synthgen.config import EdgeCaseRates, load_config
from synthgen.fonts import REPO_ROOT
from synthgen.generate import generate_dataset
from synthgen.template import load_bundle

DEMO = REPO_ROOT / "forms" / "demo-aof"
AT = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
A4 = (210.0, 297.0)


def test_corner_error_of_a_known_shift() -> None:
    px = 300 / 25.4
    true = (px, 0.0, 10.0, 0.0, px, 20.0, 0.0, 0.0, 1.0)
    shifted = (px, 0.0, 10.0 + 2 * px, 0.0, px, 20.0 + 1.5 * px, 0.0, 0.0, 1.0)
    assert corner_error_mm(true, true, *A4, 300) == 0.0
    assert corner_error_mm(shifted, true, *A4, 300) == pytest.approx(2.5)  # 2 mm by 1.5 mm


def _reviews(*durations: int | None) -> tuple[ReviewAction, ...]:
    actions: list[Literal["key", "adjudicate", "correct"]] = ["key", "key", "adjudicate", "correct"]
    return tuple(
        ReviewAction(actor=UserId.new(), action=actions[i], value="X", at=AT, duration_ms=d)
        for i, d in enumerate(durations)
    )


def _with_reviews(
    result: DocumentResult, reviews: dict[str, tuple[ReviewAction, ...]]
) -> tuple[FieldResult, ...]:
    return tuple(
        f.model_copy(update={"reviews": reviews[f.name]}) if f.name in reviews else f
        for f in result.fields
    )


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> Report:
    root = tmp_path_factory.mktemp("ops")
    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    generate_dataset(
        load_bundle(DEMO), config, count=3, seed=7, writer_count=4, out=root / "data", command="t"
    )
    manifest = root / "data" / "manifest.json"
    preds = root / "preds"
    write_predictions(manifest, "oracle", preds)
    files = sorted(preds.glob("*.json"))
    docs = [DocumentResult.model_validate_json(p.read_text("utf-8")) for p in files]

    def aligned(
        page: PageResult, method: Literal["corner_marks", "direct", "manual"], shift_px: float = 0.0
    ) -> PageResult:
        """The page aligned by ``method``: the true homography, ``shift_px`` off to the right."""
        assert page.alignment is not None
        h = page.alignment.homography
        moved = (*h[:2], h[2] + shift_px, *h[3:])
        return page.model_copy(
            update={"alignment": Alignment(quality=0.9, homography=moved, method=method)}
        )

    upload = Provenance(channel="upload")
    folder = Provenance(channel="watched_folder")
    p0, p1, p2 = (d.pages for d in docs)
    dpi = p1[0].quality.dpi_x if p1[0].quality else 300
    # item 0: both pages aligned exactly by corner marks; keyed, double keyed and adjudicated.
    docs[0] = docs[0].model_copy(
        update={
            "provenance": upload,
            "pages": tuple(aligned(p, "corner_marks") for p in p0),
            "fields": _with_reviews(
                docs[0],
                {"nid_number": _reviews(4000, 5000, 3000), "applicant_name": _reviews(2000, None)},
            ),
        }
    )
    # item 1: page 1 aligned 2 mm off (accepted: a gate escape); page 2 aligned by a person.
    docs[1] = docs[1].model_copy(
        update={
            "provenance": folder,
            "pages": (aligned(p1[0], "direct", 2 * dpi / 25.4), aligned(p1[1], "manual")),
            "fields": _with_reviews(docs[1], {"branch_name": _reviews(1000)}),
        }
    )
    # item 2: page 1 not identified at all; page 2 identified but never aligned.
    docs[2] = docs[2].model_copy(
        update={"provenance": upload, "pages": (p2[1].model_copy(update={"alignment": None}),)}
    )
    for path, doc in zip(files, docs, strict=True):
        path.write_text(doc.model_dump_json(), "utf-8")
    return build_report(load_evaluation(manifest, preds, load_forms(REPO_ROOT / "forms")), "ops")


def test_alignment_rates_and_breakdowns(report: Report) -> None:
    a = report.alignment
    assert a is not None
    assert (a.identified_pages, a.unidentified_pages) == (5, 1)
    assert (a.automatic.k, a.manual.k, a.not_aligned.k) == (3, 1, 1)
    assert a.automatic.value == pytest.approx(0.6)
    assert a.automatic.ci_low < 0.6 < a.automatic.ci_high
    assert {k: (r.k, r.n) for k, r in a.automatic_by_channel.items()} == {
        "upload": (2, 3),
        "watched_folder": (1, 2),
    }
    assert {k: (r.k, r.n) for k, r in a.automatic_by_form.items()} == {
        "demo_bank.aof_individual@1.0.0": (3, 5)
    }


def test_corner_error_validates_the_gate(report: Report) -> None:
    c = report.alignment.corner_error if report.alignment else None
    assert c is not None
    assert c.pages == 3
    assert c.max_mm == pytest.approx(2.0, abs=1e-6)
    assert c.mean_mm == pytest.approx(2.0 / 3, abs=1e-6)
    assert c.accepted_above_check == 1


def test_handling_time_per_field_type_and_document(report: Report) -> None:
    h = report.handling
    assert h is not None
    assert h.per_document.count == 2
    assert h.per_document.median_s == pytest.approx((14.0 + 1.0) / 2)
    char_boxes = h.per_field_by_type["char_boxes"]  # nid_number 12 s, applicant_name 2 s
    assert char_boxes.count == 2
    assert char_boxes.median_s == pytest.approx(7.0)
    assert h.per_field_by_type["text_line"].median_s == pytest.approx(1.0)
    assert h.actions == {"adjudicate": 1, "key": 5}  # 2 + 2 (one untimed) + 1
    assert h.untimed_actions == 1


def test_sections_render_and_carry_no_values(report: Report) -> None:
    text, html = render(report), render_html(report)
    for out in (text, html):
        assert "Alignment" in out
        assert "Handling time" in out
    assert "accepted pages above 1.0 mm: 1" in text
    assert "1990" not in text  # aggregates only
    assert report.report_version == "0.2"


def test_reports_without_pages_or_reviews_have_no_such_sections(tmp_path: Path) -> None:
    config = load_config(DEMO / "synth.yaml").model_copy(
        update={"edge_cases": EdgeCaseRates.none()}
    )
    generate_dataset(
        load_bundle(DEMO), config, count=1, seed=1, writer_count=4, out=tmp_path / "d", command="t"
    )
    manifest = tmp_path / "d" / "manifest.json"
    write_predictions(manifest, "null", tmp_path / "p")
    plain = build_report(
        load_evaluation(manifest, tmp_path / "p", load_forms(REPO_ROOT / "forms")), "null"
    )
    assert plain.handling is None
    assert "Handling time" not in render(plain)
