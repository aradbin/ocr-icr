"""Form Definition preview (plan §5.8)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np

from ocricr.pipeline.catalog import load_catalog_form
from ocricr.pipeline.preview import render_preview
from synthgen.config import load_config
from synthgen.generate import generate_item
from synthgen.scan import PROFILES, scan
from synthgen.template import load_bundle
from synthgen.writers import make_writer

FORM = Path(__file__).resolve().parents[3] / "forms" / "demo-aof"


def test_the_preview_draws_templates_and_a_registered_sample_scan() -> None:
    bundle = load_bundle(FORM)
    item = generate_item(bundle, load_config(FORM / "synth.yaml"), 1, 9, make_writer(0, 9))
    page = next(p for p in item.pages if p.form_page == 2)
    damage = replace(PROFILES["typical"], rotation_sd_deg=2.0)
    scanned = scan(page.image, page.dpi, damage, np.random.default_rng(4), dpi=200)
    gray = np.asarray(scanned.image.convert("L"))
    html = render_preview(
        load_catalog_form(FORM / "form.yaml"), [(2, gray, 200.0), (9, gray, 200.0)]
    )
    assert html.startswith("<!doctype html>")
    assert html.count("<figure>") == 3  # two templates, one scan; page 9 doesn't exist
    assert "Page 2: sample scan, registered by" in html
    assert "(accepted)" in html
    assert "<script" not in html
