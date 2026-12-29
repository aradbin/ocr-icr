"""Instruction sheets for the handwriting collection (``docs/data/handwriting-collection.md`` §5).

One sheet per form: a fictional identity in the order the form asks for it, for a volunteer to copy
by hand onto a blank form. ``sheets.json`` keeps what each field should contain, so a scanned form
can be checked against it. Sheets double as separator pages: each carries its opaque ID as a QR code
(twice, so a staple or a scanner streak can't hide it) and in print.

A sheet is made from a Form Definition, or from a plain field list for a form that must not have a
Form Definition yet (the Phase 3a rehearsal form).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

import numpy as np
import yaml
from PIL import Image, ImageDraw, ImageFont
from pydantic import Field, StringConstraints, model_validator

from ocricr.core.schemas.common import (
    FieldName,
    LocalizedText,
    OpaqueId,
    Probability,
    Rect,
    SemVer,
    Slug,
    StrictModel,
)
from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    Charset,
    CheckboxSpec,
    DateSpec,
    FieldDef,
    FieldSpec,
    FieldType,
    PiiClass,
    PresenceSpec,
    RadioGroupSpec,
    RadioOption,
    Script,
    TextLineSpec,
    load_form_definition,
)
from synthgen import fonts
from synthgen.config import FieldGenerator, SheetCaseRates, SynthConfig, load_config
from synthgen.edgecases import bangla_text
from synthgen.generate import generate_values
from synthgen.geometry import mm_to_px, pt_to_px
from synthgen.template import PDF_DATE, draw_qr
from synthgen.values import Value

SHEET_DPI: Final = 300
MAX_CASES: Final = 2
"""At most this many deliberate problems per sheet (protocol §5)."""

SheetId = Annotated[
    str, StringConstraints(pattern=r"^sh-[0-9a-hjkmnp-tv-z]{5}-[0-9a-hjkmnp-tv-z]{5}$")
]
"""Opaque sheet ID. The alphabet has no i, l, o or u, so it can be read out and typed."""
_ALPHABET: Final = "0123456789abcdefghjkmnpqrstvwxyz"
_QR_PREFIX: Final = "OCRICR-SHEET/1/"

type WriterRole = Literal["customer", "officer"]


class SheetCase(StrEnum):
    """Problems a sheet asks the writer to produce (BUILD_PLAN §4.4)."""

    STRIKE_THROUGH = "strike_through"
    OVERWRITE = "overwrite"
    OUTSIDE_BOX = "outside_box"
    CROSS_TICK = "cross_tick"
    SCRIBBLED_CHECKBOX = "scribbled_checkbox"
    BANGLA_TEXT = "bangla_text"


class SheetField(StrictModel):
    name: FieldName
    expected: str | bool | None
    """What a writer who follows the sheet puts in the field (None: nothing)."""
    case: SheetCase | None = None
    position: Annotated[int, Field(ge=0)] | None = None
    """Strike-through and overwrite in boxes: index of the character to get wrong first."""
    cancelled_option: Slug | None = None
    """Scribbled radio group: the option ticked first and then scribbled out."""


class Sheet(StrictModel):
    sheet_id: SheetId
    writer_id: OpaqueId
    writer_role: WriterRole
    form_id: Slug
    form_version: SemVer
    form_pages: Annotated[int, Field(ge=1)]
    fields: tuple[SheetField, ...]
    """Every field but photos: staff, not the sheet, decide which forms get a photo."""

    def expected(self) -> dict[str, str | bool | None]:
        return {f.name: f.expected for f in self.fields}

    def cases(self) -> dict[str, SheetCase]:
        return {f.name: f.case for f in self.fields if f.case is not None}


class SheetSet(StrictModel):
    """``sheets.json``: the ground truth of one print run. Stays in the controlled environment."""

    format_version: Literal["1"] = "1"
    batch: OpaqueId
    generator: str
    sheets: Annotated[tuple[Sheet, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        if len({s.sheet_id for s in self.sheets}) != len(self.sheets):
            raise ValueError("duplicate sheet ids")
        return self


def qr_payload(sheet_id: str) -> str:
    return _QR_PREFIX + sheet_id


def parse_qr(text: str) -> str | None:
    """The sheet ID in a QR code's text, or None if the code isn't a sheet's."""
    match = re.fullmatch(
        re.escape(_QR_PREFIX) + r"(sh-[0-9a-hjkmnp-tv-z]{5}-[0-9a-hjkmnp-tv-z]{5})", text
    )
    return match.group(1) if match else None


# ---------------------------------------------------------------- what the sheet is made from


class ListedOption(StrictModel):
    value: Slug
    label: LocalizedText


class ListedField(StrictModel):
    """One field of a plain field list: what the form asks for, without where it is."""

    name: FieldName
    label: LocalizedText
    page: Annotated[int, Field(ge=1)] = 1
    type: FieldType = FieldType.TEXT_LINE
    options: tuple[ListedOption, ...] = ()
    boxes: Annotated[int, Field(ge=1, le=64)] | None = None
    """Number of character boxes (``char_boxes``, and dates written in boxes)."""
    max_length: Annotated[int, Field(ge=1, le=1000)] | None = None
    script: Script = Script.LATIN
    charset: Charset | None = None
    required: bool = False
    generator: Slug | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    empty_rate: Probability | None = None

    def _spec(self) -> FieldSpec:
        if self.type is FieldType.CHAR_BOXES:
            if self.boxes is None:
                raise ValueError("char_boxes fields need the number of boxes")
            return CharBoxesSpec(count=self.boxes)
        if self.type is FieldType.CHECKBOX:
            return CheckboxSpec()
        if self.type is FieldType.RADIO_GROUP:
            options = tuple(
                RadioOption(value=o.value, label=o.label, region=_NOWHERE) for o in self.options
            )
            return RadioGroupSpec(options=options)
        if self.type is FieldType.DATE:
            return DateSpec(layout="char_boxes" if self.boxes else "text", box_count=self.boxes)
        if self.type is FieldType.TEXT_LINE:
            return TextLineSpec(max_length=self.max_length)
        return PresenceSpec(type=self.type)

    def definition(self) -> FieldDef:
        spec = self._spec()
        written = isinstance(spec, CharBoxesSpec | TextLineSpec | DateSpec)
        charset = self.charset
        if charset is None and written and not isinstance(spec, DateSpec):
            charset = Charset.LATIN_TEXT if self.script is Script.LATIN else Charset.ANY
        return FieldDef(
            name=self.name,
            label=self.label,
            page=self.page,
            region=_NOWHERE,
            spec=spec,
            script=self.script if written else Script.NONE,
            charset=charset,
            required=self.required,
            pii=PiiClass.BIOMETRIC if isinstance(spec, PresenceSpec) else PiiClass.PERSONAL,
        )


_NOWHERE: Final = Rect(x=0, y=0, width=1, height=1)
"""A field list has no positions; generators and sheets never look at them."""


class FieldList(StrictModel):
    """A form described only by what it asks for, in order (YAML)."""

    form_id: Slug
    form_version: SemVer
    title: LocalizedText
    pages: Annotated[int, Field(ge=1, le=50)]
    reference_date: date
    default_empty_rate: Probability = 0.3
    fields: Annotated[tuple[ListedField, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len({f.name for f in self.fields}) != len(self.fields):
            raise ValueError("duplicate field names")
        if any(f.page > self.pages for f in self.fields):
            raise ValueError("a field refers to a missing page")
        return self


@dataclass(frozen=True, slots=True)
class SheetSource:
    form_id: str
    form_version: str
    title: LocalizedText
    pages: int
    fields: tuple[FieldDef, ...]
    config: SynthConfig


def source_from_form(root: Path) -> SheetSource:
    form = load_form_definition(root / "form.yaml")
    config = load_config(root / "synth.yaml")
    return SheetSource(form.form_id, form.version, form.title, len(form.pages), form.fields, config)


def source_from_list(path: Path) -> SheetSource:
    listed = FieldList.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    generators = {
        f.name: FieldGenerator(generator=f.generator, params=f.params, empty_rate=f.empty_rate)
        for f in listed.fields
        if f.generator is not None
    }
    config = SynthConfig(
        reference_date=listed.reference_date,
        default_empty_rate=listed.default_empty_rate,
        fields=generators,
    )
    fields = tuple(f.definition() for f in listed.fields)
    return SheetSource(
        listed.form_id, listed.form_version, listed.title, listed.pages, fields, config
    )


# ---------------------------------------------------------------- choosing the content


def _sheet_id(digest: bytes) -> str:
    number = int.from_bytes(digest[:8], "big")
    chars = []
    for _ in range(10):
        number, index = divmod(number, 32)
        chars.append(_ALPHABET[index])
    return f"sh-{''.join(chars[:5])}-{''.join(chars[5:])}"


def _expected(f: FieldDef, value: Value) -> str | bool | None:
    written = value.written
    if isinstance(f.spec, DateSpec) and f.spec.layout == "text" and isinstance(written, str):
        return f"{written[:2]}/{written[2:4]}/{written[4:]}"  # no boxes: written with slashes
    return None if written == "" else written


def _apply_case(
    case: SheetCase, f: FieldDef, entry: SheetField, rng: np.random.Generator
) -> SheetField | None:
    """``entry`` with the problem planned into it, or None if the field can't show it."""
    spec, value = f.spec, entry.expected
    if case is SheetCase.SCRIBBLED_CHECKBOX:
        if isinstance(spec, CheckboxSpec):
            return entry.model_copy(update={"case": case, "expected": False})
        if isinstance(spec, RadioGroupSpec) and value is not None:
            others = [o.value for o in spec.options if o.value != value]
            cancelled = others[int(rng.integers(len(others)))]
            return entry.model_copy(update={"case": case, "cancelled_option": cancelled})
        return None
    if case is SheetCase.CROSS_TICK:
        ticked = value is True if isinstance(spec, CheckboxSpec) else value is not None
        if isinstance(spec, CheckboxSpec | RadioGroupSpec) and ticked:
            return entry.model_copy(update={"case": case})
        return None
    if not isinstance(value, str) or isinstance(spec, RadioGroupSpec):
        return None
    if case is SheetCase.BANGLA_TEXT:
        if not isinstance(spec, TextLineSpec) or f.charset is not Charset.LATIN_TEXT:
            return None
        if "@" in value:
            return None
        text = bangla_text(rng, places="address" in f.name)
        return entry.model_copy(update={"case": case, "expected": text})
    if case is SheetCase.OUTSIDE_BOX:
        return entry.model_copy(update={"case": case})
    boxed = isinstance(spec, CharBoxesSpec) or (
        isinstance(spec, DateSpec) and spec.box_count is not None
    )
    if not boxed:
        # On a free line a whole word is written wrong; only boxes have a character to point at.
        return entry.model_copy(update={"case": case}) if case is SheetCase.STRIKE_THROUGH else None
    positions = [i for i, c in enumerate(value) if c != " "]
    position = positions[int(rng.integers(len(positions)))]
    return entry.model_copy(update={"case": case, "position": position})


def _plan_cases(
    fields: Sequence[FieldDef],
    entries: dict[str, SheetField],
    rates: SheetCaseRates,
    rng: np.random.Generator,
) -> None:
    wanted = [case for case in SheetCase if rng.random() < getattr(rates, case.value)]
    order = [wanted[int(i)] for i in rng.permutation(len(wanted))][:MAX_CASES]
    for case in order:
        options = [
            planned
            for f in fields
            if f.name in entries
            and entries[f.name].case is None
            and (planned := _apply_case(case, f, entries[f.name], rng)) is not None
        ]
        if options:
            chosen = options[int(rng.integers(len(options)))]
            entries[chosen.name] = chosen


def make_sheet(
    source: SheetSource,
    *,
    batch: str,
    seed: int,
    writer_id: str,
    writer_role: WriterRole,
    number: int,
) -> Sheet:
    """The ``number``-th sheet of this form for this writer. The same arguments always give the
    same sheet; a different batch gives different people and different IDs."""
    key = f"{seed}/{batch}/{source.form_id}@{source.form_version}/{writer_id}/{number}"
    digest = hashlib.sha256(key.encode()).digest()
    rng = np.random.default_rng(int.from_bytes(digest[8:], "big"))
    values = generate_values(source.fields, source.config, rng)
    entries = {
        f.name: SheetField(name=f.name, expected=_expected(f, values[f.name]))
        for f in source.fields
        if f.type is not FieldType.PHOTO
    }
    _plan_cases(source.fields, entries, source.config.sheet_cases, rng)
    return Sheet(
        sheet_id=_sheet_id(digest),
        writer_id=writer_id,
        writer_role=writer_role,
        form_id=source.form_id,
        form_version=source.form_version,
        form_pages=source.pages,
        fields=tuple(entries.values()),
    )


# ---------------------------------------------------------------- printing


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _option_label(f: FieldDef, value: str) -> str:
    if not isinstance(f.spec, RadioGroupSpec):
        raise TypeError("only radio groups have options")
    return next(o.label.en for o in f.spec.options if o.value == value)


def display(f: FieldDef, entry: SheetField | None) -> str:
    """What the sheet tells the writer to put in the field."""
    if entry is None:
        return "Leave empty (staff will add a picture)"
    value = entry.expected
    if entry.case is SheetCase.SCRIBBLED_CHECKBOX and isinstance(f.spec, CheckboxSpec):
        return "See the note"
    if value is None or value is False:
        return "Leave empty"
    if value is True:
        return "Tick" if isinstance(f.spec, CheckboxSpec) else "Sign with an invented signature"
    if isinstance(f.spec, RadioGroupSpec):
        return f"Tick: {_option_label(f, value)}"
    if isinstance(f.spec, DateSpec) and f.spec.box_count is not None:
        return f"{value[:2]} {value[2:4]} {value[4:]}"
    return value


def instruction(f: FieldDef, entry: SheetField | None) -> str | None:
    """The deliberate problem, in words."""
    if entry is None or entry.case is None:
        return None
    match entry.case:
        case SheetCase.STRIKE_THROUGH if entry.position is None:
            return "Write a wrong first word, cross it out, then write the correct text after it."
        case SheetCase.STRIKE_THROUGH | SheetCase.OVERWRITE:
            characters = str(entry.expected)
            # Count what the writer sees: characters, not the gaps between words.
            nth = len(characters[: (entry.position or 0) + 1].replace(" ", ""))
            fix = (
                "cross it out and write the correct one above it."
                if entry.case is SheetCase.STRIKE_THROUGH
                else "then write the correct one over it."
            )
            return f"Write the {_ordinal(nth)} character wrong, {fix}"
        case SheetCase.OUTSIDE_BOX:
            return "Write so large that it goes outside the box or line."
        case SheetCase.CROSS_TICK:
            return "Use a cross (X) instead of a tick."
        case SheetCase.SCRIBBLED_CHECKBOX if entry.cancelled_option is None:
            return "Tick the box, then scribble the tick out."
        case SheetCase.SCRIBBLED_CHECKBOX:
            first = _option_label(f, str(entry.cancelled_option))
            return f"First tick {first} and scribble it out."
        case SheetCase.BANGLA_TEXT:
            return "Write this in Bangla, as shown."


_LEFT, _RIGHT, _TOP, _BOTTOM = 14.0, 196.0, 47.0, 255.0
_LABEL_W, _VALUE_X = 72.0, 98.0
_QR_MM = 26.0


class _SheetPainter:
    """Draws one sheet as black-and-white A4 pages."""

    def __init__(self, source: SheetSource, sheet: Sheet) -> None:
        self.source, self.sheet = source, sheet
        self.pages: list[Image.Image] = []
        self._new_page()

    def _px(self, mm: float) -> int:
        return round(mm_to_px(mm, SHEET_DPI))

    def _font(self, text: str, size_pt: float, bold: bool = False) -> ImageFont.FreeTypeFont:
        bengali = any("ঀ" <= c <= "৿" for c in text)
        key = "hindsiliguri" if bengali else "lato_bold" if bold else "lato"
        return fonts.load(key, pt_to_px(size_pt, SHEET_DPI))

    def _text(self, x: float, y: float, text: str, size_pt: float, bold: bool = False) -> None:
        font = self._font(text, size_pt, bold)
        self.draw.text((self._px(x), self._px(y)), text, font=font, fill=0, anchor="ls")

    def _wrap(self, text: str, size_pt: float, width_mm: float, bold: bool = False) -> list[str]:
        """Lines no wider than ``width_mm``. A word that is too long on its own is split."""
        font, width = self._font(text, size_pt, bold), self._px(width_mm)
        lines, line = [], ""
        for word in text.split():
            candidate = f"{line} {word}".strip()
            if font.getlength(candidate) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
            while font.getlength(word) > width:
                cut = next(n for n in range(len(word), 0, -1) if font.getlength(word[:n]) <= width)
                lines.append(word[:cut])
                word = word[cut:]
            line = word
        return [*lines, line]

    def _new_page(self) -> None:
        image = Image.new("L", (self._px(210), self._px(297)), 255)
        self.pages.append(image)
        self.draw = ImageDraw.Draw(image)
        payload = qr_payload(self.sheet.sheet_id)
        for x, y in ((_RIGHT - _QR_MM, 10.0), (_LEFT, 297 - 10 - _QR_MM)):
            draw_qr(image, payload, Rect(x=x, y=y, width=_QR_MM, height=_QR_MM), SHEET_DPI)
        self._text(_LEFT, 17, "Instruction sheet", 18, bold=True)
        self._text(_LEFT, 24, self.source.title.en, 11)
        self._text(_LEFT, 31, self.sheet.sheet_id, 13, bold=True)
        self._text(_LEFT, 37, "Copy these details onto the blank form in your own handwriting.", 9)
        self._text(
            _LEFT, 41.5, "The person is invented. Never write your own details or signature.", 9
        )
        self.y = _TOP

    def _room(self, height: float) -> None:
        if self.y + height > _BOTTOM:
            self._new_page()

    def _rule(self, grey: int = 150) -> None:
        y = self._px(self.y)
        self.draw.line([(self._px(_LEFT), y), (self._px(_RIGHT), y)], fill=grey, width=2)

    def heading(self, text: str) -> None:
        self._room(24)  # never a heading alone at the foot of a page
        self._text(_LEFT, self.y + 6, text, 11, bold=True)
        self.y += 8.5
        self._rule(0)

    def row(self, number: int, f: FieldDef, entry: SheetField | None) -> None:
        labels = self._wrap(f.label.en, 9, _LABEL_W)
        if f.label.bn:
            labels += self._wrap(f.label.bn, 9, _LABEL_W)
        values = self._wrap(display(f, entry), 12, _RIGHT - _VALUE_X)
        note = instruction(f, entry)
        notes = self._wrap(f"Note: {note}", 9, _RIGHT - _VALUE_X, bold=True) if note else []
        height = max(4.2 * len(labels), 5.6 * len(values) + 4.4 * len(notes)) + 2.0
        self._room(height)
        self._text(_LEFT, self.y + 4.6, f"{number}.", 9)
        for i, line in enumerate(labels):
            self._text(_LEFT + 8, self.y + 4.6 + 4.2 * i, line, 9)
        for i, line in enumerate(values):
            self._text(_VALUE_X, self.y + 5.0 + 5.6 * i, line, 12)
        for i, line in enumerate(notes):
            self._text(_VALUE_X, self.y + 4.4 + 5.6 * len(values) + 4.4 * i, line, 9, bold=True)
        self.y += height
        self._rule()

    def finish(self) -> list[Image.Image]:
        for number, page in enumerate(self.pages, start=1):
            self.draw = ImageDraw.Draw(page)
            self._text(150, 285, f"Sheet page {number} of {len(self.pages)}", 9)
        return self.pages


def render_sheet(source: SheetSource, sheet: Sheet) -> list[Image.Image]:
    """The printed sheet, one grey image per A4 page at ``SHEET_DPI``."""
    painter = _SheetPainter(source, sheet)
    entries = {e.name: e for e in sheet.fields}
    number = 0
    for page in range(1, source.pages + 1):
        on_page = [f for f in source.fields if f.page == page]
        if on_page:
            painter.heading(f"Page {page} of the form")
        for f in on_page:
            number += 1
            painter.row(number, f, entries.get(f.name))
    return painter.finish()


def append_pdf(path: Path, pages: Iterable[Image.Image], title: str) -> None:
    """Add pages to a printable PDF, creating it if needed. One page at a time, so a writer's
    whole pack never has to be in memory."""
    for image in pages:
        image.point(lambda v: 255 if v > 160 else 0, mode="1").save(
            path,
            format="PDF",
            append=path.exists(),
            resolution=SHEET_DPI,
            title=title,
            creationDate=PDF_DATE,
            modDate=PDF_DATE,
        )


def generate_sheets(
    source: SheetSource,
    *,
    batch: str,
    seed: int,
    writers: Sequence[str],
    writer_role: WriterRole,
    per_writer: int,
    out: Path,
    command: str,
) -> SheetSet:
    """Write a print run to ``out`` (a new directory): ``print/<writer>.pdf`` packs, the
    ``handout.csv`` list for session staff, and ``sheets.json``."""
    if out.exists() and any(out.iterdir()):
        raise FileExistsError("the output directory is not empty")
    (out / "print").mkdir(parents=True, exist_ok=True)
    sheets, handout = [], ["writer_id,writer_role,form_id,form_version,sheet_id,sheet_pages"]
    for writer in writers:
        for number in range(per_writer):
            sheet = make_sheet(
                source,
                batch=batch,
                seed=seed,
                writer_id=writer,
                writer_role=writer_role,
                number=number,
            )
            pages = render_sheet(source, sheet)
            append_pdf(out / "print" / f"{writer}.pdf", pages, "Instruction sheets")
            sheets.append(sheet)
            handout.append(
                f"{writer},{writer_role},{sheet.form_id},{sheet.form_version},"
                f"{sheet.sheet_id},{len(pages)}"
            )
    result = SheetSet(batch=batch, generator=command, sheets=tuple(sheets))
    (out / "sheets.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    (out / "handout.csv").write_text("\n".join(handout) + "\n", encoding="utf-8")
    return result


def load_sheets(paths: Iterable[Path]) -> dict[str, Sheet]:
    """Sheets of one or more print runs by ID."""
    sheets: dict[str, Sheet] = {}
    for path in paths:
        for sheet in SheetSet.model_validate_json(path.read_text(encoding="utf-8")).sheets:
            if sheet.sheet_id in sheets:
                raise ValueError("the same sheet id appears in two sheet files")
            sheets[sheet.sheet_id] = sheet
    return sheets
