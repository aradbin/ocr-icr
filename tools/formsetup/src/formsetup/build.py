"""Writes the form directory: ``draft`` from a blank form, ``build`` from the corrected sheet."""

from __future__ import annotations

import hashlib
import io
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml
import zxingcpp
from PIL import Image
from pydantic import ValidationError

from formsetup.detect import Box, corner_marks, detect
from formsetup.labels import LabelReader, read_page
from formsetup.pages import DPI, BlankPage, Gray, SetupError
from formsetup.presets import Preset, Presets
from formsetup.sheet import (
    Row,
    draft_rows,
    parse_boxes,
    read_rows,
    slug,
    unique_names,
    write_rows,
)
from ocricr.core.schemas.common import SCHEMA_VERSION
from ocricr.core.schemas.formdef import Charset, FormDefinition, parse_form_definition
from ocricr.validation.api import check_plugins

SETUP_FILE = "setup.yaml"
SHEET_FILE = "fields.csv"
FORM_FILE = "form.yaml"
_STAMP = "# Built from fields.csv by formsetup; change fields.csv, not this file. Content: "


def _region(box: Box) -> dict[str, float]:
    return {
        "x": round(box.x, 2),
        "y": round(box.y, 2),
        "width": round(box.width, 2),
        "height": round(box.height, 2),
    }


def _qr(image: Gray) -> tuple[str, Box] | None:
    formats = zxingcpp.BarcodeFormats(zxingcpp.BarcodeFormat.QRCode)
    found = zxingcpp.read_barcodes(image, formats=formats)
    if len(found) != 1:
        return None
    place = found[0].position
    xs = [p.x for p in (place.top_left, place.top_right, place.bottom_left, place.bottom_right)]
    ys = [p.y for p in (place.top_left, place.top_right, place.bottom_left, place.bottom_right)]
    mm = 25.4 / DPI
    left, top = max(0, min(xs)) * mm, max(0, min(ys)) * mm
    return found[0].text, Box(left, top, max(xs) * mm - left, max(ys) * mm - top)


def _names_a_form(payload: str) -> bool:
    """A web link is usually the bank's site, the same on every form: useless to tell them apart."""
    return bool(payload.strip()) and not re.match(r"(?i)https?:|www\.", payload)


def _page_entry(directory: Path, number: int, page: BlankPage) -> tuple[dict[str, Any], str | None]:
    path = f"template/page-{number}.png"
    out = io.BytesIO()
    Image.fromarray(page.image, "L").save(out, format="PNG", dpi=(DPI, DPI), optimize=True)
    (directory / path).write_bytes(out.getvalue())
    anchors = [
        {"id": f"corner_{corner}", "kind": "corner_mark", "region": _region(box)}
        for corner, box in corner_marks(page.image).items()
    ]
    qr = _qr(page.image)
    payload = None
    if qr is not None and _names_a_form(qr[0]):
        payload = qr[0]
        anchors.append({"id": "form_qr", "kind": "qr_code", "region": _region(qr[1])})
    width, height = page.size_mm
    entry = {
        "number": number,
        "size_mm": {"width": round(width, 2), "height": round(height, 2)},
        "template": {
            "path": path,
            "sha256": hashlib.sha256(out.getvalue()).hexdigest(),
            "dpi": DPI,
        },
        "anchors": anchors,
    }
    return entry, payload


def draft(
    directory: Path,
    pages: Sequence[BlankPage],
    reader: LabelReader,
    presets: Presets,
    *,
    form_id: str,
    title: str,
    document_type: str,
    version: str,
) -> list[Row]:
    """Templates, ``setup.yaml`` and ``fields.csv``. Refuses to overwrite an earlier draft."""
    if (directory / SETUP_FILE).exists() or (directory / SHEET_FILE).exists():
        raise SetupError("this directory already holds a draft; use a new one or delete it")
    (directory / "template").mkdir(parents=True, exist_ok=True)
    entries, payloads = [], set()
    for number, page in enumerate(pages, start=1):
        entry, payload = _page_entry(directory, number, page)
        entries.append(entry)
        payloads.add(payload)
    payloads.discard(None)
    identification: dict[str, Any] = {"title_text": [title]}
    if len(payloads) == 1:
        identification["qr_payload"] = payloads.pop()
    setup = {
        "form_id": form_id,
        "version": version,
        "title": {"en": title},
        "document_type": document_type,
        "identification": identification,
        # BUILD_PLAN §2.6, provisional. Not a measurement of this form.
        "accuracy_targets": {"critical": 0.995, "standard": 0.98},
        "pages": entries,
    }
    with ThreadPoolExecutor(max_workers=4) as pool:
        found = list(pool.map(lambda p: detect(p.image), pages))
        words = list(pool.map(lambda p, c: read_page(p.image, c, reader), pages, found))
    rows = unique_names(
        row
        for number, (items, text) in enumerate(zip(found, words, strict=True), start=1)
        for row in draft_rows(number, items, text, presets)
    )
    (directory / SETUP_FILE).write_text(_dump(setup), encoding="utf-8")
    write_rows(directory / SHEET_FILE, rows)
    return rows


def _dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)


def _spec(kind: str, rows: Sequence[Row]) -> dict[str, Any]:
    row = rows[0]
    if kind == "char_boxes":
        count, boxes = parse_boxes(row.boxes, row)
        spec: dict[str, Any] = {"type": "char_boxes", "count": count}
        if boxes:
            spec["boxes"] = [_region(b) for b in boxes]
        return spec
    if kind == "date":
        if not row.boxes:
            return {"type": "date", "layout": "text"}
        count, boxes = parse_boxes(row.boxes, row)
        if boxes:
            raise SetupError(f"fields.csv {row.note}: a date needs evenly spaced boxes")
        return {"type": "date", "layout": "char_boxes", "box_count": count}
    if kind == "radio":
        options = [
            {"value": slug(r.label), "label": {"en": r.label}, "region": _region(r.box)}
            for r in rows
        ]
        if not all(option["value"] for option in options):
            raise SetupError(f"fields.csv {row.note}: every option of {row.name!r} needs a label")
        return {"type": "radio_group", "options": options}
    return {"type": kind}


def _around(rows: Sequence[Row]) -> Box:
    x, y = min(r.x for r in rows), min(r.y for r in rows)
    return Box(x, y, max(r.box.right for r in rows) - x, max(r.box.bottom for r in rows) - y)


def _field(rows: Sequence[Row], preset: Preset) -> dict[str, Any]:
    row = rows[0]
    text = row.kind in {"char_boxes", "text_line", "date"}
    label = row.name.replace("_", " ").capitalize() if row.kind == "radio" else row.label
    entry: dict[str, Any] = {
        "name": row.name,
        "label": {"en": label or row.name.replace("_", " ").capitalize()},
        "page": row.page,
        "region": _region(_around(rows)),
        "spec": _spec(row.kind, rows),
        "script": preset.script.value if text else "none",
    }
    if text and row.kind != "date":
        entry["charset"] = (preset.charset or Charset.ANY).value
    entry["required"] = any(r.required == "yes" for r in rows)
    entry["criticality"] = "critical" if preset.critical else "standard"
    entry["verification"] = "double_review" if preset.critical else "always_review"
    entry["pii"] = preset.pii.value
    for key, plugins in (("normalizers", preset.normalizers), ("validators", preset.validators)):
        if plugins:
            entry[key] = [p.model_dump(exclude_defaults=True) for p in plugins]
    if row.group:
        entry["group"] = row.group
    return entry


def _by_field(rows: Sequence[Row]) -> list[list[Row]]:
    fields: dict[str, list[Row]] = {}
    for row in rows:
        same = fields.setdefault(row.name, [])
        if same and (row.kind != "radio" or same[0].kind != "radio" or same[0].page != row.page):
            raise SetupError(f"fields.csv {row.note}: the name {row.name!r} is used twice")
        if same and same[0].preset != row.preset:
            raise SetupError(
                f"fields.csv {row.note}: the options of {row.name!r} have different presets"
            )
        same.append(row)
    return list(fields.values())


def _problem(exc: ValidationError, rows: Sequence[Sequence[Row]]) -> str:
    error = exc.errors(include_url=False)[0]
    where = error["loc"]
    if len(where) >= 2 and where[0] == "fields" and isinstance(where[1], int):
        row = rows[where[1]][0]
        return f"fields.csv {row.note} ({row.name}): {error['msg']}"
    return f"{'.'.join(str(p) for p in where) or 'form'}: {error['msg']}"


def build(directory: Path, presets: Presets, *, force: bool = False) -> FormDefinition:
    """``form.yaml`` from ``setup.yaml`` and ``fields.csv``. Won't discard edits made to it."""
    target = directory / FORM_FILE
    if target.exists() and not force and not _is_ours(target.read_text(encoding="utf-8")):
        raise SetupError("form.yaml was edited by hand; --force replaces it")
    setup = yaml.safe_load((directory / SETUP_FILE).read_text(encoding="utf-8"))
    if not isinstance(setup, dict):
        raise SetupError("setup.yaml must be a mapping")
    grouped = _by_field(read_rows(directory / SHEET_FILE))
    entries = []
    for rows in grouped:
        preset = presets.presets.get(rows[0].preset)
        if preset is None or rows[0].kind not in preset.kinds:
            allowed = [n for n, p in presets.presets.items() if rows[0].kind in p.kinds]
            raise SetupError(
                f"fields.csv {rows[0].note}: preset for {rows[0].kind} must be one of "
                + ", ".join(allowed)
            )
        entries.append(_field(rows, preset))
    data = {"schema_version": SCHEMA_VERSION, **setup, "fields": entries}
    try:
        FormDefinition.model_validate(data)
    except ValidationError as exc:
        raise SetupError(_problem(exc, grouped)) from None
    text = _dump(data)
    definition = parse_form_definition(text)
    problems = check_plugins(definition)
    if problems:
        raise SetupError(problems[0])
    target.write_text(_STAMP + _digest(text) + "\n" + text, encoding="utf-8")
    return definition


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _is_ours(text: str) -> bool:
    first, _, rest = text.partition("\n")
    return first == _STAMP + _digest(rest)
