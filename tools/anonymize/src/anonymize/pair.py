"""Pair the scans of our own handwriting collection with their instruction sheets
(``docs/data/handwriting-collection.md`` §8 step 1; ADR 0044).

A batch is scanned as: sheet, that form's pages, sheet, that form's pages ... The pages go through
the product's own intake steps: decoding in the sandbox, image checks, QR reading and form
identification. Each sheet page starts a group; the pages after it belong to that sheet. The sheet
pages themselves are dropped.

A group is paired only if everything about it adds up. Anything else goes to the supervisor queue
in ``pairing.json`` with a reason, and is never guessed. A supervisor either rescans the bundle or
adds ``corrections`` to the batch file and runs the pairing again.

A sheet that was missed or is unreadable would silently hand its form to the sheet before it. That
shows as a repeated page, a page of another form or a wrong number of pages, so it is caught here;
the label report (``labeling agreement``) catches the rest, because a form paired with the wrong
sheet differs from it almost everywhere.
"""

from __future__ import annotations

import io
import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Literal, Self

import numpy as np
from PIL import Image
from pydantic import Field, TypeAdapter, model_validator

from anonymize.pseudonymize import IntakeDocument, clean_png
from labeling.models import CollectedItem
from ocricr.core.schemas.common import OpaqueId, StrictModel
from ocricr.ingestion.api import (
    DEFAULT_LIMITS,
    DecodedPage,
    Decoder,
    DecodeRejected,
    detect_kind,
)
from ocricr.pipeline.api import CatalogForm
from ocricr.pipeline.catalog import thumbnail
from ocricr.pipeline.identify import (
    IdentifyOutcome,
    correlate,
    identify,
    read_qr_codes,
)
from ocricr.pipeline.quality import DEFAULT_THRESHOLDS, Gray, assess, normalize
from synthgen.sheets import Sheet, SheetId, parse_qr


class PairProblem(StrEnum):
    NO_SHEET = "no_sheet"
    """Pages before the first sheet of a batch."""
    SHEET_UNKNOWN = "sheet_unknown"
    """The sheet's ID is in none of the given sheet files."""
    SHEET_UNCLEAR = "sheet_unclear"
    """One page shows the codes of two sheets."""
    SHEET_REPEATED = "sheet_repeated"
    """The same sheet starts two groups: scanned twice, or out of order."""
    NO_PAGES = "no_pages"
    """A sheet with no form behind it."""
    FILE_REJECTED = "file_rejected"
    """A scan file could not be read, so pages of this group may be missing."""
    PAGE_MISSING = "page_missing"
    PAGE_DUPLICATE = "page_duplicate"
    OTHER_FORM = "other_form"
    """A page of a different form than the sheet's."""
    PAGE_UNCLEAR = "page_unclear"
    """A page that can't be told apart, or an unknown page before the form's first page."""
    PAGE_COUNT = "page_count"
    """No Form Definition to check against, and not the number of pages the sheet expects."""


class ScannerSettings(StrictModel):
    model: Annotated[str, Field(min_length=1, max_length=100)]
    kind: Literal["adf", "multifunction", "flatbed"]
    dpi: Annotated[int, Field(ge=50, le=1200)]
    colour: Literal["grey", "colour", "bitonal"]
    compression: Annotated[str, Field(min_length=1, max_length=50)]
    off_standard: bool
    """Scanned outside the capture standard on purpose (protocol §7); reported separately."""


class Correction(StrictModel):
    """A supervisor's decision about one page, after looking at the paper or the scan."""

    file: str
    page: Annotated[int, Field(ge=1)]
    action: Literal["sheet", "form_page", "attachment", "skip"]
    sheet_id: SheetId | None = None
    form_page: Annotated[int, Field(ge=1)] | None = None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if (self.action == "sheet") != (self.sheet_id is not None):
            raise ValueError("sheet_id goes with action 'sheet', and only with it")
        if (self.action == "form_page") != (self.form_page is not None):
            raise ValueError("form_page goes with action 'form_page', and only with it")
        return self


class ScanBatch(StrictModel):
    """``batch.json``: one scanning run, with its files in scan order. A form may continue from
    one file into the next, but never from one batch into another."""

    batch_id: OpaqueId
    scanner: ScannerSettings
    files: Annotated[tuple[str, ...], Field(min_length=1)]
    """Paths relative to the batch file."""
    corrections: tuple[Correction, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len(set(self.files)) != len(self.files):
            raise ValueError("a file is listed twice")
        pages = [(c.file, c.page) for c in self.corrections]
        if len(set(pages)) != len(pages):
            raise ValueError("two corrections for one page")
        if not {f for f, _ in pages} <= set(self.files):
            raise ValueError("a correction names a file that is not in the batch")
        return self


class QueuedPage(StrictModel):
    file: str
    page: int
    image: str | None
    """Path under the output directory; None for sheet pages and unreadable files."""


class QueuedGroup(StrictModel):
    batch_id: OpaqueId
    sheet_id: str | None
    reason: PairProblem
    pages: tuple[QueuedPage, ...]


class PairingReport(StrictModel):
    """``pairing.json``."""

    paired: int
    queue: tuple[QueuedGroup, ...]
    sheets_not_scanned: tuple[str, ...]
    """Sheets of the given print runs seen in none of the batches."""


@dataclass(frozen=True, slots=True)
class _Page:
    queued: QueuedPage
    blank: bool
    warnings: tuple[str, ...]
    outcome: IdentifyOutcome | None
    """None if there is no Form Definition to identify the page with, or it is blank."""
    form: tuple[str, str] | None = None
    form_page: int | None = None


@dataclass(slots=True)
class _Group:
    batch: ScanBatch
    sheet_id: str | None
    problem: PairProblem | None = None
    sheet_pages: list[QueuedPage] = field(default_factory=list)
    pages: list[_Page] = field(default_factory=list)

    def flag(self, problem: PairProblem) -> None:
        self.problem = self.problem or problem


class PairingInputError(ValueError):
    pass


_NO_PAGE: Final = 0
"""Page number that stands for a whole unreadable file in the queue."""


EXPECTED_MATCH_MIN: Final = 0.25
EXPECTED_MATCH_LEAD: Final = 0.1
"""Template match needed for a page of the form the sheet names. Lower than the product's 0.4,
which has to pick among all forms with no hint: filled pages with a dark photo score from 0.34,
attachments at most 0.19 (ADR 0044)."""


def _expected_page(
    flat: Gray, skew: float, forms: Sequence[CatalogForm], key: tuple[str, str]
) -> int | None:
    """The page of form ``key`` that this page looks like, if it looks like no other page."""
    thumb = thumbnail(flat, skew)
    scored = sorted(
        ((correlate(thumb, p.thumb), f.key, p.page) for f in forms for p in f.pages), reverse=True
    )
    if not scored:
        return None
    score, form, page = scored[0]
    lead = score - scored[1][0] if len(scored) > 1 else score
    clear = score >= EXPECTED_MATCH_MIN and lead >= EXPECTED_MATCH_LEAD
    return page if form == key and clear else None


def _decode(path: Path, decoder: Decoder) -> Iterator[DecodedPage]:
    data = path.read_bytes()
    kind = detect_kind(data[:1024])
    if kind is None:
        raise DecodeRejected("unsupported_type")
    yield from decoder.decode(data, kind, DEFAULT_LIMITS)


class _Pairer:
    def __init__(
        self,
        sheets: Mapping[str, Sheet],
        forms: Sequence[CatalogForm],
        decoder: Decoder,
        out: Path,
    ) -> None:
        self.sheets, self.forms, self.decoder, self.out = sheets, forms, decoder, out
        self.by_key = {f.key: f for f in forms}
        self.groups: list[_Group] = []
        self.started: dict[str, _Group] = {}

    # ------------------------------------------------------------ pages into groups

    def add_batch(self, batch: ScanBatch, root: Path) -> None:
        corrections = {(c.file, c.page): c for c in batch.corrections}
        used = set()
        group: _Group | None = None
        for number, name in enumerate(batch.files, start=1):
            path = (root / name).resolve()
            if not path.is_relative_to(root.resolve()) or not path.is_file():
                raise PairingInputError(f"batch {batch.batch_id}: file {number} is not there")
            try:
                for page in _decode(path, self.decoder):
                    where = (name, page.source_index + 1)
                    correction = corrections.get(where)
                    if correction is not None:
                        used.add(where)
                    stem = f"pages/{batch.batch_id}/f{number:03d}-p{page.source_index + 1:04d}.png"
                    group = self._add_page(batch, group, where, page, correction, stem)
            except DecodeRejected:
                group = group or self._start(batch, None, PairProblem.NO_SHEET)
                group.flag(PairProblem.FILE_REJECTED)
                group.sheet_pages.append(QueuedPage(file=name, page=_NO_PAGE, image=None))
        if used != set(corrections):
            raise PairingInputError(f"batch {batch.batch_id}: a correction names a missing page")

    def _start(
        self, batch: ScanBatch, sheet_id: str | None, problem: PairProblem | None = None
    ) -> _Group:
        group = _Group(batch, sheet_id, problem)
        self.groups.append(group)
        if sheet_id is None:
            return group
        if sheet_id not in self.sheets:
            group.flag(PairProblem.SHEET_UNKNOWN)
        earlier = self.started.setdefault(sheet_id, group)
        if earlier is not group:
            earlier.flag(PairProblem.SHEET_REPEATED)
            group.flag(PairProblem.SHEET_REPEATED)
        return group

    def _add_page(
        self,
        batch: ScanBatch,
        group: _Group | None,
        where: tuple[str, int],
        page: DecodedPage,
        correction: Correction | None,
        image_path: str,
    ) -> _Group | None:
        if correction is not None and correction.action == "skip":
            return group
        with Image.open(io.BytesIO(page.png), formats=["PNG"]) as image:
            grey = image.convert("L")
        pixels = np.asarray(grey, dtype=np.uint8)
        dpi = page.dpi_x or float(batch.scanner.dpi)
        qa = assess(pixels, dpi, page.source_bits)
        # Not ``qa.outcome``: a deliberately off-standard scan is rejected before it is found blank.
        blank = qa.ink_ratio < DEFAULT_THRESHOLDS.blank_ink_ratio
        flat = normalize(pixels, dpi)
        if correction is not None:
            found = {correction.sheet_id} if correction.sheet_id else set()
        elif blank:
            found = set()  # a sheet's code can show through, mirrored, on its blank back
        else:
            found = {s for text in read_qr_codes(flat) if (s := parse_qr(text)) is not None}
        file, number = where
        if found:
            sheet_page = QueuedPage(file=file, page=number, image=None)
            sheet_id = next(iter(found)) if len(found) == 1 else None
            continues = (
                group is not None
                and sheet_id is not None
                and group.sheet_id == sheet_id
                and not group.pages
            )
            if group is None or not continues:  # else: another page of the same sheet
                unclear = PairProblem.SHEET_UNCLEAR if sheet_id is None else None
                group = self._start(batch, sheet_id, unclear)
            group.sheet_pages.append(sheet_page)
            return group
        if group is None:
            if blank:
                return None
            group = self._start(batch, None, PairProblem.NO_SHEET)
        if blank and not group.pages and correction is None:
            return group  # the back of the sheet

        target = self.out / image_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(clean_png(grey, round(dpi)))
        warnings = (*((qa.reason,) if qa.reason else ()), *qa.warnings)
        queued = QueuedPage(file=file, page=number, image=image_path)
        sheet = self.sheets.get(group.sheet_id or "")
        form = (sheet.form_id, sheet.form_version) if sheet else None
        if correction is not None:
            outcome = (
                IdentifyOutcome.IDENTIFIED
                if correction.action == "form_page"
                else IdentifyOutcome.UNIDENTIFIED
            )
            entry = _Page(queued, False, warnings, outcome, form, correction.form_page)
        elif blank or form not in self.by_key:
            entry = _Page(queued, blank, () if blank else warnings, None)
        else:
            result = identify(flat, dpi, qa.skew_degrees, self.forms)
            found_form = (
                (result.form_id, result.form_version)
                if result.form_id is not None and result.form_version is not None
                else None
            )
            outcome, form_page = result.outcome, result.form_page
            if outcome is IdentifyOutcome.UNIDENTIFIED and form is not None:
                form_page = _expected_page(flat, qa.skew_degrees, self.forms, form)
                if form_page is not None:
                    outcome, found_form = IdentifyOutcome.IDENTIFIED, form
            entry = _Page(queued, False, warnings, outcome, found_form, form_page)
        group.pages.append(entry)
        return group

    # ------------------------------------------------------------ checking the groups

    def _check(self, group: _Group, sheet: Sheet) -> PairProblem | None:
        content = [p for p in group.pages if not p.blank]
        if not content:
            return PairProblem.NO_PAGES
        key = (sheet.form_id, sheet.form_version)
        form = self.by_key.get(key)
        if form is None:
            # Attachments can't be recognized without the form; a supervisor marks them.
            attachments = sum(p.outcome is IdentifyOutcome.UNIDENTIFIED for p in content)
            wrong = len(content) - attachments != sheet.form_pages
            return PairProblem.PAGE_COUNT if wrong else None
        if any(p.outcome is IdentifyOutcome.NEEDS_CLASSIFICATION for p in content):
            return PairProblem.PAGE_UNCLEAR
        numbered = [p for p in content if p.outcome is IdentifyOutcome.IDENTIFIED]
        if any(p.form != key for p in numbered):
            return PairProblem.OTHER_FORM
        counts = Counter(p.form_page for p in numbered)
        if any(n > 1 for n in counts.values()):
            return PairProblem.PAGE_DUPLICATE
        required = {p.number for p in form.definition.pages if p.required}
        if not required <= set(counts):
            return PairProblem.PAGE_MISSING
        if content[0].outcome is not IdentifyOutcome.IDENTIFIED:
            return PairProblem.PAGE_UNCLEAR  # perhaps a sheet page whose codes can't be read
        return None

    def finish(self) -> tuple[list[IntakeDocument], PairingReport]:
        documents: list[IntakeDocument] = []
        queue: list[QueuedGroup] = []
        for group in self.groups:
            sheet = self.sheets.get(group.sheet_id or "")
            problem = group.problem
            if problem is None and sheet is not None:
                problem = self._check(group, sheet)
            if problem is not None or sheet is None:
                queue.append(
                    QueuedGroup(
                        batch_id=group.batch.batch_id,
                        sheet_id=group.sheet_id,
                        reason=problem or PairProblem.SHEET_UNKNOWN,
                        pages=(*group.sheet_pages, *(p.queued for p in group.pages)),
                    )
                )
                continue
            documents.append(self._document(group, sheet))
        report = PairingReport(
            paired=len(documents),
            queue=tuple(queue),
            sheets_not_scanned=tuple(s for s in self.sheets if s not in self.started),
        )
        return documents, report

    @staticmethod
    def _document(group: _Group, sheet: Sheet) -> IntakeDocument:
        warnings = {n: p.warnings for n, p in enumerate(group.pages, start=1) if p.warnings}
        return IntakeDocument(
            bank_ref=sheet.sheet_id,
            branch=sheet.writer_id,
            form_id=sheet.form_id,
            form_version=sheet.form_version,
            files=tuple(p.queued.image for p in group.pages if p.queued.image is not None),
            collected=CollectedItem(
                writer_role=sheet.writer_role,
                batch_id=group.batch.batch_id,
                scanner=group.batch.scanner.model_dump(),
                expected=sheet.expected(),
                instructed_cases={n: c.value for n, c in sheet.cases().items()},
                page_warnings=warnings,
            ),
        )


def pair_batches(
    batch_paths: Sequence[Path],
    sheets: Mapping[str, Sheet],
    forms: Sequence[CatalogForm],
    out: Path,
    decoder: Decoder,
) -> PairingReport:
    """Pair every batch and write ``intake.json`` (input of ``anonymize pseudonymize``),
    ``pairing.json`` and the page images to ``out``, a new directory."""
    if out.exists() and any(out.iterdir()):
        raise PairingInputError("the output directory is not empty")
    batches = [(ScanBatch.model_validate_json(p.read_text("utf-8")), p.parent) for p in batch_paths]
    if len({b.batch_id for b, _ in batches}) != len(batches):
        raise PairingInputError("two batches have the same id")
    pairer = _Pairer(sheets, forms, decoder, out)
    for batch, root in batches:
        pairer.add_batch(batch, root)
    documents, report = pairer.finish()
    out.mkdir(parents=True, exist_ok=True)
    (out / "intake.json").write_bytes(
        TypeAdapter(list[IntakeDocument]).dump_json(documents, indent=2)
    )
    (out / "pairing.json").write_text(
        json.dumps(report.model_dump(mode="json"), indent=2), encoding="utf-8"
    )
    return report
