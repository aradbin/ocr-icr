"""The committed demo form: valid, sane layout, and its images match the renderer exactly."""

import hashlib
import shutil
import tomllib
from itertools import combinations
from pathlib import Path

import pytest

from ocricr.core.schemas.formdef import Criticality, FieldType, PiiClass
from synthgen.cli import main
from synthgen.fonts import REPO_ROOT
from synthgen.template import (
    char_boxes,
    load_bundle,
    png_bytes,
    render_page,
    update_template_hashes,
)

DEMO = REPO_ROOT / "forms" / "demo-aof"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_demo_form_is_valid_and_covers_every_field_type() -> None:
    form = load_bundle(DEMO).form
    assert form.key == "demo_bank.aof_individual@1.0.0"
    assert {f.type for f in form.fields} == set(FieldType)
    assert len(form.fields) == 34


def test_critical_fields_follow_build_plan() -> None:
    form = load_bundle(DEMO).form
    critical = {f.name for f in form.fields if f.criticality is Criticality.CRITICAL}
    assert critical == {
        "account_type", "date_of_birth", "nid_number", "mobile_number", "initial_deposit",
        "nominee_name", "nominee_relationship", "nominee_share_percent",
        "nominee_date_of_birth", "nominee_nid_number", "account_number",
    }  # fmt: skip


def test_sensitive_fields_are_classified() -> None:
    form = load_bundle(DEMO).form
    assert form.field("nid_number").pii is PiiClass.GOVERNMENT_ID
    assert form.field("mobile_number").pii is PiiClass.CONTACT
    assert all(
        f.pii is PiiClass.BIOMETRIC
        for f in form.fields
        if f.type in {FieldType.SIGNATURE, FieldType.PHOTO}
    )


def test_no_two_fields_overlap() -> None:
    form = load_bundle(DEMO).form
    for a, b in combinations(form.fields, 2):
        if a.page != b.page:
            continue
        r, s = a.region, b.region
        overlap = r.x < s.right and s.x < r.right and r.y < s.bottom and s.y < r.bottom
        assert not overlap, f"{a.name} overlaps {b.name}"


def test_boxed_fields_have_readable_box_sizes() -> None:
    form = load_bundle(DEMO).form
    for f in form.fields:
        for box in char_boxes(f):
            assert 4.0 <= box.width <= 8.0, f.name
            assert 5.0 <= box.height <= 10.0, f.name


@pytest.mark.parametrize("number", [1, 2])
def test_committed_template_matches_renderer(number: int) -> None:
    bundle = load_bundle(DEMO)
    page = bundle.form.page(number)
    assert page.template is not None
    committed = (DEMO / page.template.path).read_bytes()
    assert hashlib.sha256(committed).hexdigest() == page.template.sha256
    rendered = png_bytes(render_page(bundle, number), page.template.dpi)
    assert rendered == committed, (
        "Template changed: run `uv run synthgen template --form forms/demo-aof`"
    )


def test_provenance_lists_every_media_file() -> None:
    provenance = tomllib.loads((DEMO / "PROVENANCE.toml").read_text(encoding="utf-8"))
    assert provenance["origin"] == "synthetic"
    media = {
        p.relative_to(DEMO).as_posix(): sha256(p)
        for p in DEMO.rglob("*")
        if p.suffix in {".png", ".pdf"}
    }
    assert provenance["files"] == media


def test_template_dimensions() -> None:
    bundle = load_bundle(DEMO)
    image = render_page(bundle, 1)
    assert image.size == (2480, 3508)
    assert image.mode == "L"


def test_cli_regenerates_identical_files(tmp_path: Path) -> None:
    copy = tmp_path / "demo-aof"
    shutil.copytree(DEMO, copy)
    for path in copy.rglob("*.png"):
        path.unlink()
    assert main(["template", "--form", str(copy)]) == 0
    for name in ["template/page-1.png", "template/page-2.png", "printable.pdf", "form.yaml"]:
        assert (copy / name).read_bytes() == (DEMO / name).read_bytes(), name


def test_update_hashes_requires_template_entry(tmp_path: Path) -> None:
    form = tmp_path / "form.yaml"
    form.write_text("pages: []\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no template entry"):
        update_template_hashes(form, {"template/page-9.png": "0" * 64})
