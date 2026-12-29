"""``fields.csv``: the draft the engineer corrects in a spreadsheet, one row per box or option.

| column | meaning |
|---|---|
| keep | ``yes`` or ``no``; rows with ``no`` are left out |
| page | page of the Form Definition, from 1 |
| name | field name, e.g. ``father_name``; the options of one question share a name |
| label | the printed label (for ``radio``: the label of this option) |
| kind | char_boxes, text_line, checkbox, radio, date, signature, photo |
| preset | rules from ``presets.yaml``: character set, sensitivity, checks |
| required | ``yes`` or ``no`` |
| group | fields reviewed together, e.g. ``nominee`` |
| x, y, width, height | millimetres from the page's top-left corner |
| boxes | character boxes: their number, or ``x:width`` of each when unevenly spaced |
| note | why the tool was unsure; ignored by ``build`` |
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Sequence
from dataclasses import astuple, dataclass, fields, replace
from itertools import pairwise
from pathlib import Path

from formsetup.detect import Box, Candidate
from formsetup.labels import Word, heading_left_of, label_for
from formsetup.pages import SetupError
from formsetup.presets import KINDS, Presets

DATE_BOXES = (6, 8)


@dataclass(frozen=True, slots=True)
class Row:
    keep: str
    page: int
    name: str
    label: str
    kind: str
    preset: str
    required: str
    group: str
    x: float
    y: float
    width: float
    height: float
    boxes: str = ""
    note: str = ""

    @property
    def box(self) -> Box:
        return Box(self.x, self.y, self.width, self.height)


COLUMNS = tuple(f.name for f in fields(Row))


def slug(label: str) -> str:
    """``Father's name (in English)`` -> ``fathers_name_in_english``."""
    text = re.sub(r"[^a-z0-9]+", "_", re.sub(r"'", "", label.lower())).strip("_")
    if text[:1].isdigit():
        text = f"n{text}"  # a field name starts with a letter
    return text[:48].strip("_")


def _boxes(item: Candidate) -> tuple[str, bool]:
    """The ``boxes`` column, and whether they are evenly spread over the region."""
    count = len(item.boxes)
    step = item.region.width / count
    even = all(
        abs(b.x - (item.region.x + i * step)) <= 0.6 and abs(b.width - step) <= 1.0
        for i, b in enumerate(item.boxes)
    )
    if even:
        return str(count), True
    return " ".join(f"{b.x:g}:{b.width:g}" for b in item.boxes), False


def _row(page: int, item: Candidate, label: str, presets: Presets) -> Row:
    kind, note, boxes = item.kind, item.note, ""
    if item.boxes:
        boxes, even = _boxes(item)
        if len(item.boxes) in DATE_BOXES and re.search(r"\b(date|birth|dob|expiry)\b", label, re.I):
            if even:
                kind = "date"
            else:
                note = "a date with gaps between its boxes: kept as character boxes"
    region = item.region
    if kind == "text_line" and re.search(r"\bsignat(ure|ory)\b", label, re.I):
        kind = "signature"
        if item.room > region.height:
            region = Box(region.x, round(region.bottom - item.room, 2), region.width, item.room)
    if not label and item.keep:
        note = "; ".join(filter(None, [note, "no label read"]))
    return Row(
        "yes" if item.keep else "no",
        page,
        slug(label) or "field",
        label,
        kind,
        presets.propose(kind, label),
        "no",
        f"page_{page}",
        region.x,
        region.y,
        region.width,
        region.height,
        boxes,
        note,
    )


def _questions(
    rows: list[Row], words: Sequence[Word], regions: Sequence[Box], presets: Presets
) -> list[Row]:
    """Neighbouring tick boxes whose labels exclude each other (Yes / No) become one question."""
    result: list[Row] = []
    i = 0
    while i < len(rows):
        run = [rows[i]]
        while i + len(run) < len(rows):
            after = rows[i + len(run)]
            both = run[-1].kind == after.kind == "checkbox" and abs(run[-1].y - after.y) <= 2
            if not both or not presets.exclusive([r.label for r in [*run, after]]):
                break
            run.append(after)
        if len(run) >= 2:
            others = [b for b in regions if b not in [r.box for r in run]]
            question = heading_left_of(run[0].box, words, others)
            name = slug(question) or "question"
            preset = presets.propose("radio", question)
            note = "one question; check the name" if question else "one question: give it a name"
            run = [replace(r, kind="radio", name=name, preset=preset, note=note) for r in run]
        result += run
        i += len(run)
    return result


def draft_rows(
    page: int, found: Sequence[Candidate], words: Sequence[Word], presets: Presets
) -> list[Row]:
    regions = [c.region for c in found if c.keep]
    rows = []
    for item in found:
        others = [r for r in regions if r is not item.region]
        rows.append(_row(page, item, label_for(item, words, others) if item.keep else "", presets))
    return _questions(rows, words, regions, presets)


def unique_names(rows: Iterable[Row]) -> list[Row]:
    """Numbers repeated names (``date``, ``date_2``); the options of one question share theirs."""
    used: set[str] = set()
    result: list[Row] = []
    question: tuple[int, str] | None = None
    given = ""
    before: Row | None = None
    for row in rows:
        same_question = (
            row.kind == "radio"
            and before is not None
            and before.kind == "radio"
            and question == (row.page, row.name)
            and abs(before.y - row.y) <= 2
            and row.label.lower() not in {r.label.lower() for r in result if r.name == given}
        )
        if not same_question:
            given, n = row.name, 2
            while given in used:
                given, n = f"{row.name}_{n}", n + 1
            used.add(given)
        question = (row.page, row.name)
        before = row
        result.append(replace(row, name=given))
    return result


def _cell(value: object) -> str:
    """Spreadsheets run cells that start like a formula; a customer's label must not."""
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return text.lstrip("=+-@\t\r") if isinstance(value, str) else text


def write_rows(path: Path, rows: Iterable[Row]) -> None:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows([_cell(v) for v in astuple(row)] for row in rows)
    path.write_text(out.getvalue(), encoding="utf-8-sig")  # the mark Excel needs for UTF-8


def _yes(value: str, column: str, line: int) -> str:
    text = value.strip().lower()
    if text in {"yes", "y", "true", "1"}:
        return "yes"
    if text in {"no", "n", "false", "0", ""}:
        return "no"
    raise SetupError(f"fields.csv line {line}: {column} must be yes or no")


def read_rows(path: Path) -> list[Row]:
    """The kept rows; every problem names its line in the file."""
    reader = csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig")))
    missing = set(COLUMNS) - {"note"} - set(reader.fieldnames or ())
    if missing:
        raise SetupError(f"fields.csv has no column {sorted(missing)[0]!r}")
    rows = []
    for raw in reader:
        line = reader.line_num
        data = {k: (raw.get(k) or "").strip() for k in COLUMNS}
        if not any(data.values()) or _yes(data["keep"], "keep", line) == "no":
            continue
        if data["kind"] not in KINDS:
            raise SetupError(f"fields.csv line {line}: kind must be one of {', '.join(KINDS)}")
        try:
            x, y, width, height = (float(data[k]) for k in ("x", "y", "width", "height"))
            page = int(data["page"])
        except ValueError:
            raise SetupError(
                f"fields.csv line {line}: page, x, y, width and height must be numbers"
            ) from None
        rows.append(
            Row(
                "yes",
                page,
                data["name"],
                data["label"],
                data["kind"],
                data["preset"],
                _yes(data["required"], "required", line),
                data["group"],
                x,
                y,
                width,
                height,
                boxes=data["boxes"],
                note=f"line {line}",
            )
        )
    if not rows:
        raise SetupError("fields.csv keeps no field")
    return rows


def parse_boxes(text: str, row: Row) -> tuple[int, tuple[Box, ...] | None]:
    """The ``boxes`` column: (count, positions when unevenly spaced)."""
    if text.isdigit() and int(text) > 0:
        return int(text), None
    try:
        pairs = [tuple(float(v) for v in part.split(":")) for part in text.split()]
        boxes = tuple(Box(x, row.y, width, row.height) for x, width in pairs)
    except ValueError:
        boxes = ()
    if not boxes or any(b.x < a.x for a, b in pairwise(boxes)):
        raise SetupError(
            f"fields.csv {row.note}: boxes must be a number, or x:width of each from the left"
        )
    return len(boxes), boxes
