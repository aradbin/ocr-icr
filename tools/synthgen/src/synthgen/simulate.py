"""Simulated scan batches of a collection session, for tests and for rehearsing the workflow
before any real session (phase-0 §12 step 14).

Synthetic writers fill the forms of a print run from their sheets, and each writer's bundle is
scanned duplex as one TIFF: sheet, then that form's pages, sometimes an attachment. Writers make
mistakes, so the values written are not always those on the sheet; ``written.json`` records them.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path

import numpy as np
from PIL import Image

from ocricr.core.schemas.formdef import Charset, FieldDef, FieldType, TextLineSpec
from synthgen.edgecases import CHECKBOX, FieldPlan, misspell, wrong_char
from synthgen.fill import Pen, write_field
from synthgen.pages import blank_back
from synthgen.scan import ScanProfile, choose_dpi, scan
from synthgen.sheets import (
    SHEET_DPI,
    Sheet,
    SheetCase,
    SheetField,
    SheetSet,
    render_sheet,
    source_from_form,
)
from synthgen.specimens import attachment_page
from synthgen.template import FormBundle, load_bundle, page_dpi, render_page
from synthgen.values import Value
from synthgen.writers import WriterStyle, make_writer


@dataclass(frozen=True, slots=True)
class BundlePage:
    """One scanned side of paper."""

    sheet_id: str
    kind: str
    """'sheet', 'form', 'blank' or 'attachment'."""
    form_page: int | None
    image: Image.Image
    dpi: int


def _mistake(f: FieldDef, text: str, rng: np.random.Generator) -> str:
    if isinstance(f.spec, TextLineSpec):
        first, *rest = text.split(" ")
        return " ".join([misspell(first, rng), *rest])
    positions = [i for i, c in enumerate(text) if c != " "]
    i = positions[int(rng.integers(len(positions)))]
    return text[:i] + wrong_char(text[i], f.charset, rng) + text[i + 1 :]


def _plan(
    f: FieldDef,
    entry: SheetField | None,
    writer: WriterStyle,
    mistake_rate: float,
    rng: np.random.Generator,
) -> FieldPlan:
    """What this writer puts on paper for one line of the sheet."""
    if entry is None:  # a photo: staff paste a placeholder
        return FieldPlan(Value(True, True))
    value = entry.expected
    is_text = isinstance(value, str) and f.type is not FieldType.RADIO_GROUP
    if is_text and isinstance(value, str):
        if entry.case is None and rng.random() < mistake_rate:
            value = _mistake(f, value, rng)
        latin = f.charset is Charset.LATIN_TEXT and entry.case is not SheetCase.BANGLA_TEXT
        if latin and writer.case == "upper" and "@" not in value:
            value = value.upper()
    plan = FieldPlan(Value(value, value))
    if entry.case is SheetCase.OUTSIDE_BOX:
        plan.outside = True
    elif entry.case is SheetCase.SCRIBBLED_CHECKBOX:
        plan.scribbled = entry.cancelled_option or CHECKBOX
    elif entry.case in {SheetCase.STRIKE_THROUGH, SheetCase.OVERWRITE} and isinstance(value, str):
        if entry.position is None:
            plan.decoy = misspell(value.split()[0], rng)
        else:
            wrong = wrong_char(value[entry.position], f.charset, rng)
            mode = "overwrite" if entry.case is SheetCase.OVERWRITE else "strike"
            plan.box_fix = (entry.position, wrong, mode)
    return plan


def _form_pages(
    bundle: FormBundle,
    sheet: Sheet,
    writer: WriterStyle,
    mistake_rate: float,
    rng: np.random.Generator,
) -> tuple[list[tuple[int, Image.Image, int]], dict[str, str | bool | None]]:
    entries = {e.name: e for e in sheet.fields}
    written: dict[str, str | bool | None] = {}
    pages = []
    for page in bundle.form.pages:
        image, dpi = render_page(bundle, page.number), page_dpi(page)
        for f in bundle.form.fields:
            if f.page != page.number:
                continue
            entry = entries.get(f.name)
            plan = _plan(f, entry, writer, mistake_rate, rng)
            crossed = entry is not None and entry.case is SheetCase.CROSS_TICK
            pen = Pen(image, dpi, replace(writer, tick="cross") if crossed else writer, rng)
            write_field(pen, f, plan)
            written[f.name] = plan.value.written
        pages.append((page.number, image, dpi))
    return pages, written


def simulate_bundle(
    form_dir: Path,
    sheets: Sequence[Sheet],
    *,
    seed: int,
    profile: ScanProfile,
    dpi: int,
    mistake_rate: float = 0.02,
    attachment_rate: float = 0.2,
) -> tuple[list[BundlePage], dict[str, dict[str, str | bool | None]]]:
    """The scanned pages of one writer's bundle, and what the writer wrote on each form."""
    bundle, source = load_bundle(form_dir), source_from_form(form_dir)
    pages: list[BundlePage] = []
    written: dict[str, dict[str, str | bool | None]] = {}

    def add(
        sheet: Sheet,
        kind: str,
        number: int | None,
        image: Image.Image,
        source_dpi: int,
        rng: np.random.Generator,
    ) -> None:
        front = scan(image, source_dpi, profile, rng, dpi)
        pages.append(BundlePage(sheet.sheet_id, kind, number, front.image, dpi))
        back = scan(blank_back(image, rng), source_dpi, profile, rng, dpi)
        pages.append(BundlePage(sheet.sheet_id, "blank", None, back.image, dpi))

    for sheet in sheets:
        if (sheet.form_id, sheet.form_version) != (source.form_id, source.form_version):
            raise ValueError("the sheet belongs to another form")
        rng = np.random.default_rng([seed, *sheet.sheet_id.encode()])
        style = make_writer(int.from_bytes(sheet.writer_id.encode()[-4:], "big"), seed)
        for image in render_sheet(source, sheet):
            add(sheet, "sheet", None, image, SHEET_DPI, rng)
        filled, written[sheet.sheet_id] = _form_pages(bundle, sheet, style, mistake_rate, rng)
        for number, image, source_dpi in filled:
            add(sheet, "form", number, image, source_dpi, rng)
        if rng.random() < attachment_rate:
            add(sheet, "attachment", None, attachment_page(), SHEET_DPI, rng)
    return pages, written


def write_batch(
    out: Path, batch_id: str, bundles: Sequence[Sequence[BundlePage]], profile: str
) -> Path:
    """One multi-page TIFF per bundle, plus the batch description that ``anonymize pair`` reads."""
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for index, pages in enumerate(bundles, start=1):
        name = f"{batch_id}-{index:03d}.tif"
        # Copies: Pillow keeps PNG settings on a saved image, and its TIFF encoder fails on them.
        first, *rest = [p.image.copy() for p in pages]
        dpi = pages[0].dpi
        first.save(
            out / name,
            format="TIFF",
            save_all=True,
            append_images=rest,
            compression="tiff_deflate",
            dpi=(dpi, dpi),
        )
        files.append(name)
    batch = {
        "batch_id": batch_id,
        "scanner": {
            "model": f"simulated ({profile})",
            "kind": "adf",
            "dpi": bundles[0][0].dpi,
            "colour": "grey",
            "compression": "lossless",
            "off_standard": False,
        },
        "files": files,
    }
    path = out / "batch.json"
    path.write_text(json.dumps(batch, indent=2), encoding="utf-8")
    return path


def simulate_batch(
    form_dir: Path,
    sheets: SheetSet,
    out: Path,
    *,
    batch_id: str,
    seed: int,
    profile: ScanProfile,
    mistake_rate: float = 0.02,
) -> Path:
    """Fill and scan every sheet of a print run. Returns the path of ``batch.json``."""
    dpi = choose_dpi(profile, np.random.default_rng([seed, 1]))  # one scanner setting per batch
    bundles, written = [], {}
    for _, group in groupby(sheets.sheets, key=lambda s: s.writer_id):
        pages, values = simulate_bundle(
            form_dir, list(group), seed=seed, profile=profile, dpi=dpi, mistake_rate=mistake_rate
        )
        bundles.append(pages)
        written.update(values)
    path = write_batch(out, batch_id, bundles, profile.name)
    (out / "written.json").write_text(
        json.dumps(written, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path
