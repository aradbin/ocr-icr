import copy
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from ocricr.core.schemas.common import Rect
from ocricr.core.schemas.formdef import (
    Anchor,
    FieldType,
    FormDefinition,
    load_form_definition,
    parse_form_definition,
)

from .conftest import FIXTURES


def build(data: dict[str, Any]) -> FormDefinition:
    return FormDefinition.model_validate(data)


def field(data: dict[str, Any], name: str) -> dict[str, Any]:
    return next(f for f in data["fields"] if f["name"] == name)


def test_fixture_loads_with_every_field_type() -> None:
    form = load_form_definition(FIXTURES / "form-definition.yaml")
    assert form.key == "example_bank.mini_aof@1.0.0"
    assert {f.type for f in form.fields} == set(FieldType)
    assert form.accuracy_target(form.field("nid_number")) == 0.995  # from criticality
    assert form.accuracy_target(form.field("date_of_birth")) == 0.999  # field override
    assert form.accuracy_target(form.field("sms_banking")) == 0.98
    assert form.page(1).size_mm.width == 210
    with pytest.raises(KeyError):
        form.field("missing")


def test_model_is_immutable(formdef_data: dict[str, Any]) -> None:
    form = build(formdef_data)
    with pytest.raises(ValidationError):
        form.version = "2.0.0"  # type: ignore[misc]


def test_labels_are_nfc_normalized(formdef_data: dict[str, Any]) -> None:
    decomposed = unicodedata.normalize("NFD", "Café নাম")
    formdef_data["title"] = {"en": decomposed}
    assert build(formdef_data).title.en == unicodedata.normalize("NFC", decomposed)


def _mutations() -> list[tuple[str, Any]]:
    def unknown_key(d: dict[str, Any]) -> None:
        d["colour"] = "blue"

    def bad_schema_version(d: dict[str, Any]) -> None:
        d["schema_version"] = "2.0.0"

    def duplicate_field(d: dict[str, Any]) -> None:
        d["fields"].append(copy.deepcopy(d["fields"][0]))

    def missing_page(d: dict[str, Any]) -> None:
        d["fields"][0]["page"] = 2

    def outside_page(d: dict[str, Any]) -> None:
        d["fields"][0]["region"] = {"x": 200, "y": 50, "width": 20, "height": 10}

    def text_without_charset(d: dict[str, Any]) -> None:
        del field(d, "applicant_name")["charset"]

    def checkbox_with_script(d: dict[str, Any]) -> None:
        field(d, "sms_banking")["script"] = "latin"

    def photo_not_biometric(d: dict[str, Any]) -> None:
        field(d, "applicant_photo")["pii"] = "personal"

    def radio_option_outside(d: dict[str, Any]) -> None:
        opt = field(d, "account_type")["spec"]["options"][0]
        opt["region"] = {"x": 5, "y": 5, "width": 5, "height": 5}

    def radio_duplicate_values(d: dict[str, Any]) -> None:
        opts = field(d, "account_type")["spec"]["options"]
        opts[1]["value"] = opts[0]["value"]

    def boxes_count_mismatch(d: dict[str, Any]) -> None:
        field(d, "nid_number")["spec"]["boxes"] = [{"x": 20, "y": 65, "width": 5, "height": 10}]

    def box_outside_region(d: dict[str, Any]) -> None:
        field(d, "nid_number")["spec"] = {
            "type": "char_boxes",
            "count": 1,
            "boxes": [{"x": 0, "y": 0, "width": 5, "height": 5}],
        }

    def date_layout_mismatch(d: dict[str, Any]) -> None:
        field(d, "date_of_birth")["spec"] = {"type": "date", "layout": "text", "box_count": 8}

    def unknown_cross_field(d: dict[str, Any]) -> None:
        d["cross_field_rules"][0]["fields"] = ["date_of_birth", "no_such_field"]

    def no_identification(d: dict[str, Any]) -> None:
        d["identification"] = {}

    def pages_out_of_order(d: dict[str, Any]) -> None:
        d["pages"][0]["number"] = 2

    def duplicate_anchor(d: dict[str, Any]) -> None:
        anchors = d["pages"][0]["anchors"]
        anchors[1]["id"] = anchors[0]["id"]

    def anchor_outside(d: dict[str, Any]) -> None:
        d["pages"][0]["anchors"][0]["region"]["x"] = 209

    def template_path_traversal(d: dict[str, Any]) -> None:
        d["pages"][0]["template"]["path"] = "../secret.png"

    def accuracy_above_one(d: dict[str, Any]) -> None:
        d["accuracy_targets"]["critical"] = 1.2

    def bad_field_name(d: dict[str, Any]) -> None:
        d["fields"][0]["name"] = "Applicant Name"

    def unknown_field_type(d: dict[str, Any]) -> None:
        d["fields"][0]["spec"] = {"type": "barcode"}

    return [
        (f.__name__, f)
        for f in [
            unknown_key, bad_schema_version, duplicate_field, missing_page, outside_page,
            text_without_charset, checkbox_with_script, photo_not_biometric, radio_option_outside,
            radio_duplicate_values, boxes_count_mismatch, box_outside_region, date_layout_mismatch,
            unknown_cross_field, no_identification, pages_out_of_order, duplicate_anchor,
            anchor_outside, template_path_traversal, accuracy_above_one, bad_field_name,
            unknown_field_type,
        ]
    ]  # fmt: skip


@pytest.mark.parametrize(("name", "mutate"), _mutations())
def test_invalid_definitions_rejected(formdef_data: dict[str, Any], name: str, mutate: Any) -> None:
    mutate(formdef_data)
    with pytest.raises(ValidationError):
        build(formdef_data)


def test_yaml_must_be_mapping() -> None:
    with pytest.raises(ValueError, match="mapping"):
        parse_form_definition("- just\n- a list\n")


def test_yaml_unsafe_tags_rejected() -> None:
    with pytest.raises(Exception, match="python/object"):
        parse_form_definition("!!python/object/apply:os.system ['true']\n")


def test_yaml_size_limit() -> None:
    with pytest.raises(ValueError, match="too large"):
        parse_form_definition("a: " + "x" * 1_000_001)


def test_load_from_path(tmp_path: Path) -> None:
    path = tmp_path / "form.yaml"
    path.write_text((FIXTURES / "form-definition.yaml").read_text(encoding="utf-8"), "utf-8")
    assert load_form_definition(path).form_id == "example_bank.mini_aof"


coords = st.floats(min_value=0, max_value=500, allow_nan=False)
sizes = st.floats(min_value=0.1, max_value=500, allow_nan=False)
rects = st.builds(Rect, x=coords, y=coords, width=sizes, height=sizes)


@given(rects)
def test_rect_contains_itself(r: Rect) -> None:
    assert r.contains(r)


@given(rects, rects, rects)
def test_rect_containment_is_transitive(a: Rect, b: Rect, c: Rect) -> None:
    if a.contains(b, tolerance=0) and b.contains(c, tolerance=0):
        assert a.contains(c, tolerance=0)


def test_only_printed_text_anchors_have_a_text() -> None:
    region = {"x": 1, "y": 1, "width": 5, "height": 2}
    anchor = Anchor.model_validate(
        {"id": "a", "kind": "printed_text", "text": "Date of Birth", "region": region}
    )
    assert anchor.text == "Date of Birth"
    with pytest.raises(ValidationError, match="only printed_text"):
        Anchor.model_validate({"id": "a", "kind": "line", "text": "x", "region": region})


def test_barcode_definitions(formdef_data: dict[str, Any]) -> None:
    value = {"key": "NW", "name": "nid_number", "kind": "digits", "pii": "government_id"}
    barcode = {"page": 1, "symbology": "pdf417", "layout": "prefixes", "values": [value]}
    assert build({**formdef_data, "barcodes": [barcode]}).barcodes[0].values[0].key == "NW"
    with pytest.raises(ValidationError, match="missing page"):
        build({**formdef_data, "barcodes": [{**barcode, "page": 99}]})
    with pytest.raises(ValidationError, match="must be unique"):
        build({**formdef_data, "barcodes": [{**barcode, "values": [value, value]}]})
    with pytest.raises(ValidationError):
        build({**formdef_data, "barcodes": [{**barcode, "values": [{**value, "key": "a(b"}]}]})
