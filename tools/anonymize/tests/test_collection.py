"""The handwriting collection workflow on synthetic data: instruction sheets → simulated scans →
pairing → pseudonymization → checking against the sheet → ground truth."""

import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image
from pydantic import ValidationError

from anonymize.cli import main
from anonymize.pair import (
    Correction,
    PairingInputError,
    PairingReport,
    PairProblem,
    ScanBatch,
    pair_batches,
)
from evalharness.data import load_form_dirs
from labeling.export import export_bundle
from labeling.labels import agreement_report, build_dataset, disputed_tasks
from labeling.models import LabelEvent
from ocricr.core.schemas.result import DocumentResult
from ocricr.ingestion.api import DecodedPage, FileKind, IntakeLimits
from ocricr.ingestion.decoding import decode
from ocricr.pipeline.api import load_catalog_form
from synthgen.cli import main as synthgen
from synthgen.config import SheetCaseRates
from synthgen.fonts import REPO_ROOT
from synthgen.scan import PROFILES
from synthgen.sheets import Sheet, make_sheet, source_from_form
from synthgen.simulate import BundlePage, simulate_bundle, write_batch

DEMO = REPO_ROOT / "forms" / "demo-aof"
CATALOG = [load_catalog_form(DEMO / "form.yaml")]
AT = datetime(2026, 1, 1, tzinfo=UTC)


class InProcessDecoder:
    """The decoder without its sandbox: faster, and these files are our own."""

    def decode(self, data: bytes, kind: FileKind, limits: IntakeLimits) -> Iterator[DecodedPage]:
        return decode(data, kind, limits)


@pytest.fixture(scope="module")
def scans() -> tuple[dict[str, Sheet], list[BundlePage]]:
    """Two forms of one writer, scanned duplex, the second with an attachment."""
    source = source_from_form(DEMO)
    source = replace(
        source, config=source.config.model_copy(update={"sheet_cases": SheetCaseRates.none()})
    )
    sheets = [
        make_sheet(source, batch="p", seed=0, writer_id="w0001", writer_role="customer", number=n)
        for n in range(2)
    ]
    pages: list[BundlePage] = []
    for sheet, attachments in zip(sheets, (0.0, 1.0), strict=True):
        part, _ = simulate_bundle(
            DEMO, [sheet], seed=1, profile=PROFILES["clean"], dpi=200, attachment_rate=attachments
        )
        pages += part
    return {s.sheet_id: s for s in sheets}, pages


type Pages = list[BundlePage]


def pair(
    tmp_path: Path, sheets: dict[str, Sheet], pages: Pages, *, forms: bool = True, **batch: Any
) -> tuple[PairingReport, list[dict[str, Any]]]:
    path = write_batch(tmp_path / "scans", "b1", [pages], "clean")
    if batch:
        path.write_text(json.dumps(json.loads(path.read_text("utf-8")) | batch), "utf-8")
    out = tmp_path / "paired"
    report = pair_batches([path], sheets, CATALOG if forms else [], out, InProcessDecoder())
    stored = PairingReport.model_validate_json((out / "pairing.json").read_text("utf-8"))
    assert stored == report
    return report, json.loads((out / "intake.json").read_text("utf-8"))


def of(pages: Pages, number: int, *kinds: str) -> Pages:
    """Pages of the first or second form, without the blank backs."""
    ids = list(dict.fromkeys(p.sheet_id for p in pages))
    return [p for p in pages if p.sheet_id == ids[number] and p.kind in kinds]


def test_a_clean_batch_is_paired(tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]) -> None:
    sheets, pages = scans
    report, intake = pair(tmp_path, sheets, pages)
    assert (report.paired, report.queue, report.sheets_not_scanned) == (2, (), ())
    assert [d["bank_ref"] for d in intake] == list(sheets)
    # Two form pages with their blank backs, then the attachment and its back; no sheet pages.
    assert [len(d["files"]) for d in intake] == [4, 6]
    collected = intake[0]["collected"]
    assert collected["expected"] == sheets[intake[0]["bank_ref"]].expected()
    assert collected["scanner"]["dpi"] == 200
    assert "resolution_low" in collected["page_warnings"]["1"]
    with Image.open(tmp_path / "paired" / intake[0]["files"][0]) as image:
        assert round(image.info["dpi"][0]) == 200


def second_sheet_missing(p: Pages) -> Pages:
    return [*of(p, 0, "sheet", "form"), *of(p, 1, "form")]


@pytest.mark.parametrize(
    ("change", "reasons", "paired"),
    [
        (lambda p: of(p, 0, "form") + of(p, 1, "sheet", "form"), {PairProblem.NO_SHEET}, 1),
        (second_sheet_missing, {PairProblem.PAGE_DUPLICATE}, 0),
        (lambda p: [*of(p, 0, "sheet"), *of(p, 1, "sheet", "form")], {PairProblem.NO_PAGES}, 1),
        (lambda p: of(p, 0, "sheet", "form")[:-1], {PairProblem.PAGE_MISSING}, 0),
        (
            lambda p: [*of(p, 0, "sheet", "form"), *of(p, 0, "sheet", "form")],
            {PairProblem.SHEET_REPEATED},
            0,
        ),
        (
            lambda p: [*of(p, 1, "sheet"), *of(p, 1, "attachment"), *of(p, 1, "form")],
            {PairProblem.PAGE_UNCLEAR},
            0,
        ),
    ],
)
def test_what_does_not_add_up_goes_to_a_supervisor(
    change: Callable[[Pages], Pages],
    reasons: set[PairProblem],
    paired: int,
    tmp_path: Path,
    scans: tuple[dict[str, Sheet], Pages],
) -> None:
    sheets, pages = scans
    report, intake = pair(tmp_path, sheets, change(pages))
    assert {g.reason for g in report.queue} == reasons
    assert report.paired == len(intake) == paired
    images = [p.image for g in report.queue for p in g.pages if p.image]
    assert all((tmp_path / "paired" / i).is_file() for i in images)


def test_unknown_and_conflicting_sheets(
    tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]
) -> None:
    sheets, pages = scans
    first, second = sheets
    both = of(pages, 0, "sheet")[0]
    pasted = both.image.copy()
    code = of(pages, 1, "sheet")[0].image.crop((1300, 60, 1600, 320))
    pasted.paste(code, (1300, 60))
    report, _ = pair(
        tmp_path,
        {second: sheets[second]},
        [*of(pages, 0, "sheet", "form"), replace(both, image=pasted), *of(pages, 0, "form")],
    )
    assert [(g.sheet_id, g.reason) for g in report.queue] == [
        (first, PairProblem.SHEET_UNKNOWN),
        (None, PairProblem.SHEET_UNCLEAR),
    ]
    assert report.sheets_not_scanned == (second,)


def test_a_page_of_another_form(tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]) -> None:
    sheets, pages = scans
    first = next(iter(sheets))
    definition = CATALOG[0].definition.model_copy(update={"form_id": "other.form"})
    # The sheet asks for "other.form", but the pages are the demo form's.
    other = replace(
        CATALOG[0],
        definition=definition,
        pages=[
            replace(p, form_id="other.form", has_qr=False, thumb=np.zeros_like(p.thumb))
            for p in CATALOG[0].pages
        ],
    )
    path = write_batch(tmp_path / "scans", "b1", [of(pages, 0, "sheet", "form")], "clean")
    renamed = {first: sheets[first].model_copy(update={"form_id": "other.form"})}
    report = pair_batches([path], renamed, [*CATALOG, other], tmp_path / "out", InProcessDecoder())
    assert [g.reason for g in report.queue] == [PairProblem.OTHER_FORM]


def test_a_form_without_definition_is_paired_by_page_count(
    tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]
) -> None:
    sheets, pages = scans
    kinds = ("sheet", "form", "attachment")
    pages = [*of(pages, 0, *kinds), *of(pages, 1, *kinds)]
    report, intake = pair(tmp_path, sheets, pages, forms=False)
    assert report.paired == 1
    assert [g.reason for g in report.queue] == [PairProblem.PAGE_COUNT]  # the attachment
    page = report.queue[0].pages[-1]
    mark = {"file": page.file, "page": page.page, "action": "attachment"}
    report, intake = pair(tmp_path / "again", sheets, pages, forms=False, corrections=[mark])
    assert report.paired == len(intake) == 2


def test_a_supervisor_can_correct_the_queue(
    tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]
) -> None:
    sheets, pages = scans
    second = list(sheets)[1]
    blank = Image.new("L", pages[0].image.size, 250)
    unreadable = replace(of(pages, 1, "sheet")[0], image=blank)
    batch = [
        *of(pages, 0, "sheet", "form"),
        unreadable,  # page 5
        *of(pages, 1, "form"),
        of(pages, 1, "form")[1],  # page 8: fed twice
    ]
    report, _ = pair(tmp_path, sheets, batch)
    assert report.paired == 0
    corrections = [
        {"file": "b1-001.tif", "page": 5, "action": "sheet", "sheet_id": second},
        {"file": "b1-001.tif", "page": 6, "action": "form_page", "form_page": 1},
        {"file": "b1-001.tif", "page": 8, "action": "skip"},
    ]
    report, intake = pair(tmp_path / "again", sheets, batch, corrections=corrections)
    assert (report.paired, report.queue) == (2, ())
    assert len(intake[1]["files"]) == 2


def test_an_unreadable_file_is_never_ignored(
    tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]
) -> None:
    sheets, pages = scans
    root = tmp_path / "scans"
    path = write_batch(
        root, "b1", [of(pages, 0, "sheet", "form"), of(pages, 1, "sheet", "form")], "clean"
    )
    (root / "broken.tif").write_bytes(b"not a scan")
    (root / "first.tif").write_bytes(b"II*\x00broken")
    batch = json.loads(path.read_text("utf-8"))
    batch["files"] = ["first.tif", batch["files"][0], "broken.tif", batch["files"][1]]
    path.write_text(json.dumps(batch), "utf-8")
    report = pair_batches([path], sheets, CATALOG, tmp_path / "out", InProcessDecoder())
    # The form before the broken file may lack pages; the one after it starts with its own sheet.
    assert [(g.sheet_id, g.reason) for g in report.queue] == [
        (None, PairProblem.NO_SHEET),
        (next(iter(sheets)), PairProblem.FILE_REJECTED),
    ]
    assert report.paired == 1


def test_bad_batch_files_are_refused(tmp_path: Path, scans: tuple[dict[str, Sheet], Pages]) -> None:
    sheets, pages = scans
    front = of(pages, 0, "sheet")
    skip = {"file": "b1-001.tif", "page": 99, "action": "skip"}
    with pytest.raises(PairingInputError, match="missing page"):
        pair(tmp_path / "a", sheets, front, corrections=[skip])
    (tmp_path / "secret.tif").write_bytes(b"")
    with pytest.raises(PairingInputError, match="file 1 is not there"):
        pair(tmp_path / "b", sheets, front, files=["../../secret.tif"])
    path = write_batch(tmp_path / "c", "b1", [front], "clean")
    with pytest.raises(PairingInputError, match="same id"):
        pair_batches([path, path], sheets, CATALOG, tmp_path / "out", InProcessDecoder())
    with pytest.raises(PairingInputError, match="not empty"):
        pair_batches([path], sheets, CATALOG, tmp_path / "c", InProcessDecoder())
    good = json.loads(path.read_text("utf-8"))
    for change in (
        {"files": ["a.tif", "a.tif"]},
        {"corrections": [skip, skip]},
        {"corrections": [skip | {"file": "other.tif"}]},
    ):
        with pytest.raises(ValidationError):
            ScanBatch.model_validate(good | change)
    for incomplete in ("sheet", "form_page"):
        with pytest.raises(ValidationError):
            Correction.model_validate(skip | {"action": incomplete})


def test_the_whole_workflow(tmp_path: Path) -> None:
    """Every command in order, through the real sandbox. The labels must reproduce what the
    simulated writers wrote, not what the sheets asked for."""
    forms, run = str(REPO_ROOT / "forms"), tmp_path / "run"
    sheets, scans, paired, pseudo = (str(run / n) for n in ("sheets", "scans", "paired", "pseudo"))
    assert synthgen(["sheets", "--form", str(DEMO), "--batch", "e2e", "--writers", "2",
                     "--per-writer", "1", "--out", sheets]) == 0  # fmt: skip
    assert synthgen(["simulate", "--form", str(DEMO), "--sheets", f"{sheets}/sheets.json",
                     "--out", scans, "--profile", "clean",
                     "--mistake-rate", "0.2"]) == 0  # fmt: skip
    pairing = ["pair", "--sheets", f"{sheets}/sheets.json", "--batch", f"{scans}/batch.json",
               "--forms", forms, "--out", paired]  # fmt: skip
    assert main(pairing) == 0
    assert main(pairing) == 2  # the output is not empty
    assert main(["pseudonymize", "--intake", f"{paired}/intake.json", "--forms", forms,
                 "--out", pseudo, "--mapping-out", str(run / "map.json")]) == 0  # fmt: skip
    written = json.loads((run / "scans" / "written.json").read_text("utf-8"))
    assert json.loads((run / "map.json").read_text("utf-8")) == {"documents": {}, "groups": {}}

    bundle = export_bundle(
        run / "pseudo" / "scans.json",
        load_form_dirs(REPO_ROOT / "forms"),
        ["a01", "a02"],
        run / "bundle",
        double_rate=1.0,
        provenance="real-controlled",
    )
    assert {i.item_id for i in bundle.items} == set(written)
    assert {i.group_key for i in bundle.items} == {"w0001", "w0002"}
    events = [
        LabelEvent(task_id=t.task_id, annotator=a, value=written[t.item_id][t.field], at=AT,
                   duration_ms=1, guide_version="1.1.0")
        for t in bundle.tasks for a in t.assigned_to
    ]  # fmt: skip
    # Both annotators agree, so every dispute left is a difference from the sheet.
    disputes = disputed_tasks(bundle, events)
    assert disputes
    for answers in list(disputes.values()):
        events.append(answers[0].model_copy(update={"annotator": "s01", "role": "adjudicator"}))
    report: Any = agreement_report(bundle, events)["instruction_sheets"]
    assert sum(r["differed"] for r in report["by_field_type"].values()) == len(disputes)
    assert report["items_to_check"] == []

    build_dataset(bundle, events, run / "bundle", run / "golden", "golden", "1.0.0")
    for item in bundle.items:
        base = run / "golden" / "items" / item.item_id
        truth = DocumentResult.model_validate_json((base / "truth.json").read_text("utf-8"))
        masked = set(bundle.masked[item.item_id])
        for f in truth.fields:
            if f.name not in masked:
                assert f.final is not None
                assert f.final.value == written[item.item_id][f.name], f.name
        meta = json.loads((base / "meta.json").read_text("utf-8"))["collection"]
        assert "expected" not in meta
        assert meta["writer_role"] == "customer"
        fields = {
            t.field for t in bundle.tasks if t.task_id in disputes and t.item_id == item.item_id
        }
        assert set(meta["differs_from_sheet"]) == fields
