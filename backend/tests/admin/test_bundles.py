"""Form Definition bundles and the engineer tool, offline (ADR 0029 addendum)."""

from __future__ import annotations

import base64
import shutil
from pathlib import Path

import pytest

from ocricr.admin import cli
from ocricr.admin.api import BundleError, FormBundle, bundle_from_directory, check_bundle

FORM = Path(__file__).resolve().parents[3] / "forms" / "demo-aof"
PAGE_1 = "template/page-1.png"


def demo() -> FormBundle:
    return bundle_from_directory(FORM)


def changed(**updates: object) -> FormBundle:
    return demo().model_copy(update=updates)


def test_the_demo_form_bundles_and_checks() -> None:
    checked = check_bundle(demo())
    assert checked.definition.form_id == "demo_bank.aof_individual"
    assert sorted(checked.templates) == [1, 2]
    assert checked.templates[1][0] == PAGE_1


@pytest.mark.parametrize(
    ("bundle", "code"),
    [
        (lambda: changed(definition_yaml="form_id: [not, valid"), "definition_invalid"),
        (lambda: changed(definition_yaml="pages: []"), "definition_invalid"),
        (lambda: changed(templates={PAGE_1: demo().templates[PAGE_1]}), "templates_mismatch"),
        (
            lambda: changed(templates={**demo().templates, "template/extra.png": "AAAA"}),
            "templates_mismatch",
        ),
        (
            lambda: changed(templates={**demo().templates, PAGE_1: "not base64!"}),
            "template_encoding_invalid",
        ),
        (
            lambda: changed(
                templates={**demo().templates, PAGE_1: base64.b64encode(b"GIF89a....").decode()}
            ),
            "template_not_png",
        ),
        (
            lambda: changed(
                templates={
                    **demo().templates,
                    PAGE_1: base64.b64encode(b"\x89PNG\r\n\x1a\nother bytes").decode(),
                }
            ),
            "template_hash_mismatch",
        ),
    ],
)
def test_bad_bundles_are_refused_without_decoding_images(bundle, code: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(BundleError) as caught:
        check_bundle(bundle())
    assert caught.value.code == code


def test_oversized_templates_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from ocricr.admin import forms

    monkeypatch.setattr(forms, "MAX_TEMPLATE_BYTES", 1000)
    with pytest.raises(BundleError, match="template_too_large"):
        check_bundle(demo())


def test_the_cli_validates_and_bundles(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "bundle.json"
    assert cli.main(["formdef", "validate", str(FORM)]) == 0
    assert (
        "valid: demo_bank.aof_individual 1.0.0: 2 page(s), 34 field(s)" in capsys.readouterr().out
    )
    assert cli.main(["formdef", "bundle", str(FORM), "--out", str(out)]) == 0
    assert FormBundle.model_validate_json(out.read_text()) == demo()


def test_the_cli_refuses_a_form_whose_template_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = tmp_path / "form"
    shutil.copytree(FORM, copy)
    with (copy / PAGE_1).open("ab") as image:
        image.write(b"\x00")
    assert cli.main(["formdef", "validate", str(copy)]) == 1
    assert "template_hash_mismatch" in capsys.readouterr().err


def test_the_cli_previews_with_a_sample_scan_decoded_in_the_sandbox(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from PIL import Image

    template = Image.open(FORM / PAGE_1)
    scan = tmp_path / "scan.png"
    template.convert("L").save(scan, dpi=(300, 300))
    out = tmp_path / "preview.html"
    assert (
        cli.main(["formdef", "preview", str(FORM), "--out", str(out), "--scan", f"1={scan}"]) == 0
    )
    html = out.read_text(encoding="utf-8")
    assert html.count("<figure>") == 3
    assert "Page 1: sample scan, registered by corner_marks" in html
    not_an_image = tmp_path / "notes.txt"
    not_an_image.write_text("not a scan")
    assert (
        cli.main(
            ["formdef", "preview", str(FORM), "--out", str(out), "--scan", f"1={not_an_image}"]
        )
        == 1
    )
    assert "scan refused: scan_type_unsupported" in capsys.readouterr().err


def test_unknown_plugins_are_refused_with_details() -> None:
    bundle = demo()
    text = bundle.definition_yaml.replace("{name: bd_mobile_format}", "{name: luhn}")
    with pytest.raises(BundleError) as caught:
        check_bundle(bundle.model_copy(update={"definition_yaml": text}))
    assert caught.value.code == "plugins_invalid"
    assert caught.value.details == ("mobile_number.validators: unknown plugin 'luhn'",)
