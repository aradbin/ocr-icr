"""Setting up a form from its blank page. The demo form is the yardstick: its Form Definition says
where every field really is, and the tool sees only the blank template images."""

from __future__ import annotations

import csv
import io
import shutil
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
import yaml
from PIL import Image, ImageDraw, ImageFont

from formsetup.build import build, draft
from formsetup.cli import main
from formsetup.detect import Box, corner_marks, detect
from formsetup.labels import (
    LabelReader,
    NoReader,
    TesseractReader,
    Word,
    clean,
    label_for,
    parse_tsv,
    read_page,
)
from formsetup.pages import DPI, BlankPage, SetupError, parse_pages, prepare
from formsetup.presets import load_presets
from formsetup.sheet import COLUMNS, slug
from formsetup.trial import try_form
from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    DateSpec,
    FormDefinition,
    RadioGroupSpec,
    Script,
    VerificationMode,
    load_form_definition,
)
from ocricr.pipeline.catalog import load_catalog_form
from synthgen.fonts import REPO_ROOT

DEMO = REPO_ROOT / "forms" / "demo-aof"
needs_tesseract = pytest.mark.skipif(
    not TesseractReader().available, reason="tesseract is not installed"
)


@pytest.fixture(scope="module")
def truth() -> FormDefinition:
    return load_form_definition(DEMO / "form.yaml")


@pytest.fixture(scope="module")
def demo_pages() -> list[BlankPage]:
    pages = []
    for number in (1, 2):
        with Image.open(DEMO / "template" / f"page-{number}.png") as image:
            pages.append(prepare(image, 300.0, number))
    return pages


def _draft(directory: Path, pages: list[BlankPage], reader: LabelReader | None = None) -> None:
    draft(
        directory,
        pages,
        reader or NoReader(),
        load_presets(),
        form_id="test_bank.form",
        title="Test form",
        document_type="account_opening_form",
        version="1.0.0",
    )


def _edit(directory: Path, change: Callable[[list[dict[str, str]]], object]) -> None:
    path = directory / "fields.csv"
    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
    change(rows)
    out = io.StringIO()
    writer = csv.DictWriter(out, COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(out.getvalue(), encoding="utf-8")


def _near(box: Box, rect: Rect, mm: float = 0.7) -> bool:
    return (
        abs(box.x - rect.x) <= mm
        and abs(box.y - rect.y) <= mm
        and abs(box.right - rect.right) <= mm
        and abs(box.bottom - rect.bottom) <= mm
    )


def _blank(
    width_mm: float = 210, height_mm: float = 100
) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    size = (round(width_mm * DPI / 25.4), round(height_mm * DPI / 25.4))
    image = Image.new("L", size, 255)
    return image, ImageDraw.Draw(image)


def _px(*mm: float) -> tuple[float, ...]:
    return tuple(v * DPI / 25.4 for v in mm)


def _array(image: Image.Image) -> np.ndarray[tuple[int, int], np.dtype[np.uint8]]:
    return np.array(image, dtype=np.uint8)


# ---------------------------------------------------------------- finding boxes


def test_every_field_of_the_demo_form_is_found(
    truth: FormDefinition, demo_pages: list[BlankPage]
) -> None:
    found = {n: detect(page.image) for n, page in enumerate(demo_pages, start=1)}
    expected = 0
    for field in truth.fields:
        kept = [c for c in found[field.page] if c.keep]
        if isinstance(field.spec, RadioGroupSpec):
            for option in field.spec.options:
                expected += 1
                assert any(c.kind == "checkbox" and _near(c.region, option.region) for c in kept)
            continue
        expected += 1
        match = [c for c in kept if _near(c.region, field.region)]
        assert len(match) == 1, field.name
        if isinstance(field.spec, CharBoxesSpec):
            assert len(match[0].boxes) == field.spec.count, field.name
        elif isinstance(field.spec, DateSpec):
            assert len(match[0].boxes) == field.spec.box_count, field.name
        else:
            assert match[0].kind == field.spec.type, field.name
    assert sum(c.keep for items in found.values() for c in items) == expected  # nothing invented


def test_corner_marks_are_found(truth: FormDefinition, demo_pages: list[BlankPage]) -> None:
    marks = corner_marks(demo_pages[0].image)
    for anchor in truth.page(1).anchors:
        if anchor.kind == "corner_mark":
            assert _near(marks[anchor.id.removeprefix("corner_")], anchor.region, 0.3)


def test_write_on_lines_solid_and_dotted() -> None:
    image, draw = _blank()
    draw.line(_px(30, 30, 90, 30), fill=0, width=3)
    for x in np.arange(30, 120, 0.8):
        draw.ellipse(_px(x, 50, x + 0.3, 50.3), fill=0)
    draw.line(_px(2, 80, 208, 80), fill=0, width=3)  # a separator
    found = detect(_array(image))
    assert [(c.kind, c.keep) for c in found] == [
        ("text_line", True),
        ("text_line", True),
        ("text_line", False),
    ]
    assert found[0].region.bottom == pytest.approx(30, abs=0.4)
    assert found[0].region.width == pytest.approx(60, abs=0.6)
    assert found[0].room == 14.0


def test_a_frame_around_fields_is_not_a_field() -> None:
    image, draw = _blank()
    draw.rectangle(_px(20, 20, 180, 60), outline=0, width=3)
    draw.rectangle(_px(60, 30, 160, 37), outline=0, width=2)
    kept = [c for c in detect(_array(image)) if c.keep]
    assert len(kept) == 1
    assert _near(kept[0].region, Rect(x=60, y=30, width=100, height=7))


def test_one_number_in_two_groups_of_boxes_and_hidden_boxes() -> None:
    image, draw = _blank()
    for i in (0, 1, 2, 3, 5, 6, 7, 8, 9):  # 1234 56789
        draw.rectangle(_px(20 + 6 * i, 20, 26 + 6 * i, 26), outline=0, width=2)
    for i in (0, 1, 4, 5, 6, 7):  # DD MM YYYY with the lines around MM not seen
        draw.rectangle(_px(20 + 5 * i, 50, 25 + 5 * i, 57), outline=0, width=2)
    draw.line(_px(30, 50, 40, 50), fill=0, width=2)
    found = [c for c in detect(_array(image)) if c.kind == "char_boxes"]
    assert [len(c.boxes) for c in found] == [9, 8]


def test_tick_boxes_on_a_grey_panel() -> None:
    image, draw = _blank()
    draw.rectangle(_px(10, 10, 200, 90), fill=185)
    draw.rectangle(_px(100, 40, 105, 45), outline=0, width=3)
    ticks = [c for c in detect(_array(image)) if c.keep and c.kind == "checkbox"]
    assert len(ticks) == 1
    assert _near(ticks[0].region, Rect(x=100, y=40, width=5, height=5))


def test_cells_with_printing_are_offered_but_switched_off() -> None:
    image, draw = _blank()
    draw.rectangle(_px(20, 20, 60, 27), outline=0, width=2)
    draw.text((295, 254), "Signature", fill=0, font=ImageFont.load_default(size=40))
    found = detect(_array(image))
    assert [(c.keep, c.note) for c in found] == [(False, "has printing inside")]


# ---------------------------------------------------------------- pages


def test_a_crooked_low_resolution_scan_is_straightened_and_enlarged(
    demo_pages: list[BlankPage],
) -> None:
    source = Image.fromarray(demo_pages[0].image, "L")
    small = source.resize((source.width // 2, source.height // 2), Image.Resampling.BOX)
    page = prepare(small.rotate(1.0, fillcolor=255), 150.0, 1)
    assert page.size_mm == pytest.approx((210, 297), abs=0.3)
    assert "straightened" in page.notes[0]
    assert sum(c.keep for c in detect(page.image)) >= 25
    assert "assumed" in prepare(source, None, 1).notes[0]
    assert "enlarged" in prepare(small.resize((827, 1170)), 100.0, 1).notes[0]


@pytest.mark.parametrize(("text", "pages"), [("2-4,7", [2, 3, 4, 7]), ("3", [3]), ("3,1", [3, 1])])
def test_page_ranges(text: str, pages: list[int]) -> None:
    assert parse_pages(text) == pages


@pytest.mark.parametrize("text", ["0", "4-2", "1,1", "x", ""])
def test_bad_page_ranges(text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        parse_pages(text)


# ---------------------------------------------------------------- labels


def _word(text: str, x: float, y: float) -> Word:
    return Word(text, Box(x, y, 2.0 * len(text), 3))


def test_labels_beside_above_and_inside() -> None:
    image, draw = _blank()
    draw.rectangle(_px(60, 20, 100, 27), outline=0, width=2)
    draw.rectangle(_px(60, 50, 100, 57), outline=0, width=2)
    draw.rectangle(_px(120, 50, 124, 54), outline=0, width=3)
    left, above, tick = [c for c in detect(_array(image)) if c.keep]
    words = [
        _word("Father's", 30, 22),
        _word("name:", 47, 22),
        _word("(a)", 60, 46),
        _word("District", 67, 46),
        _word("Savings", 126, 51),
    ]
    regions = [left.region, above.region, tick.region]
    labels = [
        label_for(c, words, [r for r in regions if r is not c.region]) for c in (left, above, tick)
    ]
    assert labels[0] == "Father's name"
    assert labels[1].endswith("District")
    assert labels[2] == "Savings"


def test_unclear_words_and_other_scripts_are_dropped() -> None:
    header = "\t".join(["c"] * 12)
    rows = [("96", "Name"), ("40", "nmae"), ("90", "\u09a8\u09be\u09ae"), ("30", "No"), ("95", " ")]
    body = [
        "\t".join(["5", "1", "1", "1", "1", "1", "0", "0", "100", "30", conf, text])
        for conf, text in rows
    ]
    assert [w.text for w in parse_tsv("\n".join([header, *body]))] == ["Name", "No"]


def test_cleaning_and_slugs() -> None:
    assert clean(["3.", "Link", "Account", "No.:"]) == "Link Account No"
    assert clean(["Name", "........."]) == "Name"
    assert clean(["(1)"]) == ""
    assert slug("Father's name (in English)") == "fathers_name_in_english"
    assert slug("1st applicant") == "n1st_applicant"


class _Snippets:
    """Sees nothing on the page, and "No" on a closer look."""

    def words(self, image: object) -> list[Word]:
        return []

    def snippet(self, image: object, area: Box) -> list[Word]:
        return [Word("No", Box(area.x + 1, area.y + 1, 4, 3))]


def test_a_closer_look_at_unlabelled_places() -> None:
    image, draw = _blank()
    draw.rectangle(_px(60, 20, 64, 24), outline=0, width=3)
    page = _array(image)
    found = detect(page)
    words = read_page(page, found, _Snippets())
    assert label_for(found[0], words, []) == "No"


# ---------------------------------------------------------------- draft, correct, build


def test_presets_propose_rules_from_the_label() -> None:
    presets = load_presets()
    assert presets.propose("char_boxes", "National ID (NID) number") == "nid"
    assert presets.propose("char_boxes", "Mobile no.") == "mobile"
    assert presets.propose("text_line", "Name of nominee") == "nominee"
    assert presets.propose("date", "Date of birth") == "date_of_birth"
    assert presets.propose("date", "Date") == "date"
    assert presets.propose("text_line", "NID/Passport/Birth Cert.") == "identity_number"
    assert presets.propose("text_line", "Passport no.") == "government_id"
    assert presets.propose("char_boxes", "Sector code") == "code"
    assert presets.propose("char_boxes", "If yes, no. of leaves") == "number"
    assert presets.propose("text_line", "Something else") == "text"
    assert presets.exclusive(["Yes", "No"])
    assert not presets.exclusive(["Yes", "Yes"])


def test_nothing_drafted_is_ever_accepted_automatically(
    tmp_path: Path, demo_pages: list[BlankPage]
) -> None:
    _draft(tmp_path, demo_pages)
    form = build(tmp_path, load_presets())
    assert all(f.verification is not VerificationMode.AUTO for f in form.fields)
    for name, preset in load_presets().presets.items():
        assert not preset.critical or name in {
            "account_type",
            "date_of_birth",
            "nominee_date",
            "nid",
            "identity_number",
            "mobile",
            "nominee_share",
            "nominee",
            "amount_in_words",
            "amount",
        }, "critical fields follow BUILD_PLAN 2.6; a change needs the human's approval"


def test_corrections_in_the_sheet_reach_the_form(
    tmp_path: Path, demo_pages: list[BlankPage]
) -> None:
    _draft(tmp_path, demo_pages[:1])

    def correct(rows: list[dict[str, str]]) -> None:
        ticks = [r for r in rows if r["keep"] == "yes" and r["kind"] == "checkbox"][:3]
        for row, label in zip(ticks, ["Savings", "Current", "SND"], strict=True):
            row.update(name="account_type", kind="radio", preset="account_type", label=label)
        boxes = next(r for r in rows if r["boxes"] == "17")
        boxes.update(name="nid", label="NID", preset="nid", required="yes", group="applicant")
        next(r for r in rows if r["keep"] == "yes" and r["kind"] == "text_line")["keep"] = "no"

    before = len(build(tmp_path, load_presets()).fields)
    _edit(tmp_path, correct)
    form = build(tmp_path, load_presets())
    assert len(form.fields) == before - 3  # three ticks became one question, one row dropped
    account = form.field("account_type").spec
    assert isinstance(account, RadioGroupSpec)
    assert [o.value for o in account.options] == ["savings", "current", "snd"]
    nid = form.field("nid")
    assert (nid.required, nid.group) == (True, "applicant")
    assert nid.verification is VerificationMode.DOUBLE_REVIEW
    assert load_catalog_form(tmp_path / "form.yaml").pages[0].has_qr


def test_a_bangla_field_is_left_to_a_person(tmp_path: Path, demo_pages: list[BlankPage]) -> None:
    _draft(tmp_path, demo_pages[:1])

    def correct(rows: list[dict[str, str]]) -> None:
        line = next(r for r in rows if r["keep"] == "yes" and r["kind"] == "text_line")
        line.update(name="name_bn", label="Name", preset="bangla_text")

    _edit(tmp_path, correct)
    form = build(tmp_path, load_presets())
    assert form.field("name_bn").script is Script.BENGALI  # the recognizer reads latin only
    assert all(f.script is not Script.BENGALI for f in form.fields if f.name != "name_bn")


def test_uneven_boxes_keep_their_positions(tmp_path: Path) -> None:
    image, draw = _blank()
    for i in (0, 1, 2, 3, 5, 6, 7, 8, 9):
        draw.rectangle(_px(20 + 6 * i, 20, 26 + 6 * i, 26), outline=0, width=2)
    _draft(tmp_path, [BlankPage(1, _array(image))])
    spec = build(tmp_path, load_presets()).fields[0].spec
    assert isinstance(spec, CharBoxesSpec)
    assert spec.count == 9
    assert spec.boxes is not None
    assert spec.boxes[4].x == pytest.approx(50, abs=0.5)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"kind": "tick"}, "line 2: kind must be one of"),
        ({"keep": "maybe"}, "line 2: keep must be yes or no"),
        ({"x": "left"}, "must be numbers"),
        ({"preset": "photo"}, "preset for"),
        ({"name": "Not A Name"}, "line 2"),
        ({"x": "400"}, "outside page"),
        ({"kind": "char_boxes", "preset": "text", "boxes": "5:1 3:1"}, "boxes must be a number"),
        ({"name": "same"}, "used twice"),
    ],
)
def test_mistakes_are_named(
    tmp_path: Path, demo_pages: list[BlankPage], change: dict[str, str], message: str
) -> None:
    _draft(tmp_path, demo_pages[:1])

    def spoil(rows: list[dict[str, str]]) -> None:
        rows[:] = [r for r in rows if r["keep"] == "yes" and r["kind"] == "text_line"]
        rows[0].update(change)
        rows[1].update(name="same")

    _edit(tmp_path, spoil)
    with pytest.raises(SetupError, match=message):
        build(tmp_path, load_presets())


def test_work_is_not_overwritten(tmp_path: Path, demo_pages: list[BlankPage]) -> None:
    _draft(tmp_path, demo_pages[:1])
    build(tmp_path, load_presets())
    build(tmp_path, load_presets())  # its own output may be replaced
    form = tmp_path / "form.yaml"
    form.write_text(form.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
    with pytest.raises(SetupError, match="edited by hand"):
        build(tmp_path, load_presets())
    build(tmp_path, load_presets(), force=True)
    with pytest.raises(SetupError, match="already holds a draft"):
        _draft(tmp_path, demo_pages[:1])


def test_a_label_cannot_become_a_spreadsheet_formula(tmp_path: Path) -> None:
    class Reader(_Snippets):
        def snippet(self, image: object, area: Box) -> list[Word]:
            return [Word('=HYPERLINK("x")', Box(area.x + 1, area.y + 1, 4, 3))]

    image, draw = _blank()
    draw.rectangle(_px(60, 20, 64, 24), outline=0, width=3)
    _draft(tmp_path, [BlankPage(1, _array(image))], Reader())
    text = (tmp_path / "fields.csv").read_text(encoding="utf-8-sig")
    assert not any(cell.startswith("=") for row in csv.reader(io.StringIO(text)) for cell in row)


def test_simulated_scans_are_recognized() -> None:
    trials = try_form(load_catalog_form(DEMO / "form.yaml"), scans=1)
    assert [t.passed for t in trials] == [True, True]


# ---------------------------------------------------------------- the whole way


def test_from_a_blank_pdf_to_a_valid_form(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "form"
    blank = str(DEMO / "printable.pdf")
    options = ["--form-id", "test_bank.aof", "--title", "Account opening form"]
    assert main(["draft", blank, "--out", str(out), *options, "--pages", "2"]) == 0
    assert "boxes proposed" in capsys.readouterr().out
    assert main(["build", str(out)]) == 0
    assert (out / "preview.html").exists()
    assert main(["try", str(out)]) == 0
    assert "identified 3/3, aligned 3/3 ok" in capsys.readouterr().out
    assert main(["draft", blank, "--out", str(out), *options]) == 1
    other = tmp_path / "other"
    assert main(["draft", blank, "--out", str(other), *options, "--pages", "9"]) == 1
    (tmp_path / "not-a-form.pdf").write_text("hello", encoding="utf-8")
    assert main(["draft", str(tmp_path / "not-a-form.pdf"), "--out", str(other), *options]) == 1
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.7 broken")
    assert main(["draft", str(tmp_path / "broken.pdf"), "--out", str(other), *options]) == 1
    assert main(["build", str(other)]) == 1


@needs_tesseract
def test_labels_are_read_from_the_demo_form(
    tmp_path: Path, demo_pages: list[BlankPage], truth: FormDefinition
) -> None:
    _draft(tmp_path, demo_pages, TesseractReader())
    form = build(tmp_path, load_presets())
    names = {f.name for f in form.fields}
    assert {"branch", "email_if_any", "occupation", "gender"} <= names
    assert form.field("gender").spec.type == "radio_group"
    text = yaml.safe_dump([f.label.en for f in form.fields])
    for label in ("Father's name", "Mobile number", "Nominee's NID number", "Debit card"):
        assert label in text
    mobile = next(f for f in form.fields if f.label.en == "Mobile number")
    assert mobile.criticality == "critical"
    shutil.rmtree(tmp_path)
