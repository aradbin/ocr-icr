import csv
import json
import unicodedata
from dataclasses import replace
from datetime import date
from pathlib import Path

import numpy as np
import pytest
import yaml
from pydantic import ValidationError
from pypdf import PdfReader

from ocricr.core.schemas.formdef import Charset, FieldType
from ocricr.pipeline.identify import read_qr_codes
from synthgen import values as v
from synthgen.cli import main
from synthgen.config import SheetCaseRates
from synthgen.fonts import REPO_ROOT
from synthgen.sheets import (
    Sheet,
    SheetCase,
    SheetSet,
    SheetSource,
    display,
    instruction,
    load_sheets,
    make_sheet,
    parse_qr,
    qr_payload,
    render_sheet,
    source_from_form,
    source_from_list,
)

DEMO = REPO_ROOT / "forms" / "demo-aof"
SOURCE = source_from_form(DEMO)
ALWAYS = SheetCaseRates.model_validate({c.value: 1.0 for c in SheetCase})

FIELD_LIST = {
    "form_id": "rehearsal.aof",
    "form_version": "1.0.0",
    "title": {"en": "Rehearsal form"},
    "pages": 2,
    "reference_date": date(2026, 1, 15),
    "default_empty_rate": 0.0,
    "fields": [
        {"name": "name_en", "label": {"en": "Name"}, "generator": "person_name"},
        {
            "name": "name_bn",
            "label": {"en": "Name (Bangla)", "bn": "নাম"},
            "script": "bengali",
            "generator": "bangla",
            "params": {"field": "name_en"},
        },
        {
            "name": "address_bn",
            "label": {"en": "Address (Bangla)"},
            "script": "bengali",
            "generator": "bangla",
            "params": {"generator": "address"},
        },
        {"name": "area_bn", "label": {"en": "Area (Bangla)"}, "script": "bengali"},
        {"name": "birth_date", "label": {"en": "Date of birth"}, "type": "date"},
        {"name": "open_date", "label": {"en": "Date"}, "type": "date", "boxes": 8},
        {
            "name": "nid",
            "label": {"en": "NID"},
            "type": "char_boxes",
            "boxes": 10,
            "charset": "digits",
        },
        {
            "name": "kind",
            "label": {"en": "Account"},
            "page": 2,
            "type": "radio_group",
            "options": [
                {"value": "savings", "label": {"en": "Savings"}},
                {"value": "current", "label": {"en": "Current"}},
            ],
        },
        {"name": "sms", "label": {"en": "SMS"}, "page": 2, "type": "checkbox"},
        {"name": "sign", "label": {"en": "Signature"}, "page": 2, "type": "signature"},
    ],
}


def sheet(
    number: int = 0, *, source: SheetSource = SOURCE, batch: str = "t", seed: int = 0
) -> Sheet:
    return make_sheet(
        source, batch=batch, seed=seed, writer_id="w0001", writer_role="customer", number=number
    )


@pytest.fixture
def listed(tmp_path: Path) -> Path:
    path = tmp_path / "fields.yaml"
    path.write_text(yaml.safe_dump(FIELD_LIST, allow_unicode=True), "utf-8")
    return path


def test_sheets_are_reproducible_and_differ_between_batches() -> None:
    assert sheet() == sheet()
    others = [sheet(1), sheet(batch="u"), sheet(seed=1)]
    assert len({s.sheet_id for s in (sheet(), *others)}) == 4
    assert all(s.expected() != sheet().expected() for s in others)


def test_a_sheet_covers_every_field_but_photos() -> None:
    expected = {f.name for f in SOURCE.fields if f.type is not FieldType.PHOTO}
    assert set(sheet().expected()) == expected


def test_no_sheet_asks_for_more_than_two_problems_and_each_kind_occurs() -> None:
    source = replace(SOURCE, config=SOURCE.config.model_copy(update={"sheet_cases": ALWAYS}))
    by_name = {f.name: f for f in source.fields}
    seen = set()
    for number in range(60):
        planned = sheet(number, source=source)
        assert len(planned.cases()) == 2
        for entry in planned.fields:
            f = by_name[entry.name]
            if entry.case is None:
                assert instruction(f, entry) is None
                continue
            seen.add(entry.case)
            assert instruction(f, entry)
            if entry.position is not None:
                assert isinstance(entry.expected, str)
                assert entry.expected[entry.position] != " "
            if entry.case is SheetCase.BANGLA_TEXT:
                assert f.charset is Charset.LATIN_TEXT
                assert any("ঀ" <= c <= "৿" for c in str(entry.expected))
            if entry.case is SheetCase.SCRIBBLED_CHECKBOX and f.type is FieldType.CHECKBOX:
                assert entry.expected is False  # a scribbled-out tick counts as not ticked
            elif entry.case is SheetCase.SCRIBBLED_CHECKBOX:
                assert entry.cancelled_option not in {None, entry.expected}
    assert seen == set(SheetCase)


def test_character_position_counts_letters_not_gaps() -> None:
    f = next(f for f in SOURCE.fields if f.name == "applicant_name")
    entry = next(e for e in sheet().fields if e.name == "applicant_name")
    entry = entry.model_copy(
        update={"expected": "MD ALI", "case": SheetCase.OVERWRITE, "position": 3}
    )
    assert instruction(f, entry) == (
        "Write the 3rd character wrong, then write the correct one over it."
    )


def test_sheet_ids_are_opaque_and_only_our_codes_are_read() -> None:
    planned = sheet()
    assert parse_qr(qr_payload(planned.sheet_id)) == planned.sheet_id
    assert planned.writer_id not in qr_payload(planned.sheet_id)
    for text in ("DEMOBANK-AOF-1.0.0", "OCRICR-SHEET/1/../../etc", "OCRICR-SHEET/1/sh-aaaaa-aaaai"):
        assert parse_qr(text) is None


def test_every_page_carries_the_code_twice() -> None:
    planned = sheet()
    pages = render_sheet(SOURCE, planned)
    assert len(pages) == 2
    for page in pages:
        assert page.size == (2480, 3508)
        assert read_qr_codes(np.asarray(page)) == [qr_payload(planned.sheet_id)] * 2


def test_plain_field_list_needs_no_form_definition(listed: Path) -> None:
    source = source_from_list(listed)
    planned = sheet(source=source)
    expected = planned.expected()
    assert planned.form_pages == 2
    # The same person in both scripts.
    assert expected["name_bn"] == v.to_bangla(str(expected["name_en"]))
    assert str(expected["address_bn"]).startswith(unicodedata.normalize("NFC", "বাড়ি "))
    assert not any(c.isascii() and c.isalnum() for c in str(expected["area_bn"]))
    # A date without boxes is written with slashes; in boxes, only the digits.
    assert str(expected["birth_date"])[2::3] == "//" + str(expected["birth_date"])[8]
    assert str(expected["open_date"]).isdigit()
    by_name = {f.name: f for f in source.fields}
    boxed = next(e for e in planned.fields if e.name == "open_date")
    assert display(by_name["open_date"], boxed).count(" ") == 2
    assert len(render_sheet(source, planned)) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"page": 9},
        {"name": "name_bn"},
        {"type": "char_boxes"},
    ],
)
def test_bad_field_lists_are_refused(change: dict[str, object], tmp_path: Path) -> None:
    fields = [dict(f) for f in FIELD_LIST["fields"]]  # type: ignore[attr-defined]
    fields[0].update(change)
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump({**FIELD_LIST, "fields": fields}, allow_unicode=True), "utf-8")
    with pytest.raises(ValueError, match=r"missing page|duplicate field names|number of boxes"):
        source_from_list(path)


def test_long_words_wrap_inside_the_sheet() -> None:
    planned = sheet()
    fields = tuple(
        e.model_copy(update={"expected": "x" * 90}) if e.name == "email" else e
        for e in planned.fields
    )
    for page in render_sheet(SOURCE, planned.model_copy(update={"fields": fields})):
        assert np.asarray(page)[:, 2330:].min() == 255  # nothing in the right margin


def test_every_generated_word_has_a_bangla_spelling() -> None:
    names = [*v._MALE, *v._FEMALE, *v._FAMILY, *v._AREAS, *v._CITIES, *v._PREFIX_MALE]
    for word in [*names, *v._PREFIX_FEMALE, "House", "Road"]:
        bangla = v.to_bangla(word)
        assert not any(c.isascii() and c.isalpha() for c in bangla)
        assert unicodedata.is_normalized("NFC", bangla)
    assert v.to_bangla("Road 12") == "রোড ১২"
    with pytest.raises(v.GenerationError):
        v.to_bangla("Zebra")


def test_cli_writes_a_print_run_once(tmp_path: Path, listed: Path) -> None:
    out = tmp_path / "run"
    args = ["sheets", "--form", str(DEMO), "--batch", "w0a", "--writers", "2",
            "--per-writer", "2", "--first-writer", "7", "--role", "officer",
            "--no-edge-cases", "--out", str(out)]  # fmt: skip
    assert main(args) == 0
    assert main(args) == 2  # never overwrite sheets that may be printed already
    result = SheetSet.model_validate_json((out / "sheets.json").read_text("utf-8"))
    assert [s.writer_id for s in result.sheets] == ["w0007", "w0007", "w0008", "w0008"]
    assert not any(s.cases() for s in result.sheets)
    assert len(PdfReader(out / "print" / "w0007.pdf").pages) == 4
    with (out / "handout.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["sheet_id"] for r in rows] == [s.sheet_id for s in result.sheets]
    assert {r["sheet_pages"] for r in rows} == {"2"}

    assert set(load_sheets([out / "sheets.json"])) == {s.sheet_id for s in result.sheets}
    with pytest.raises(ValueError, match="two sheet files"):
        load_sheets([out / "sheets.json", out / "sheets.json"])
    twice = json.loads((out / "sheets.json").read_text("utf-8"))
    twice["sheets"].append(twice["sheets"][0])
    with pytest.raises(ValidationError, match="duplicate sheet ids"):
        SheetSet.model_validate(twice)

    other = tmp_path / "listed"
    assert main(["sheets", "--fields", str(listed), "--batch", "r", "--writers", "1",
                 "--per-writer", "1", "--out", str(other)]) == 0  # fmt: skip


def test_cli_specimens(tmp_path: Path) -> None:
    for _ in range(2):  # may be repeated
        assert main(["specimens", "--out", str(tmp_path)]) == 0
    for name in ("photos", "attachment"):
        assert len(PdfReader(tmp_path / f"{name}.pdf").pages) == 1
    with pytest.raises(ValueError, match="does not fit"):
        main(["specimens", "--photo-width", "300", "--out", str(tmp_path)])
