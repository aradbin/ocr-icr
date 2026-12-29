"""Will scans of this form be recognized? Simulated scans of each page, filled in with made-up
handwriting, go through the pipeline's own identification and registration, before anyone prints or
publishes anything. Filled in, because handwriting makes similar pages harder to tell apart."""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Final

import numpy as np
from PIL import Image

from ocricr.core.schemas.formdef import (
    CharBoxesSpec,
    Charset,
    DateSpec,
    FieldDef,
    RadioGroupSpec,
    TextLineSpec,
)
from ocricr.pipeline.catalog import CatalogForm, TemplatePage
from ocricr.pipeline.identify import IdentifyOutcome, identify
from ocricr.pipeline.quality import assess, normalize
from ocricr.pipeline.registration import register
from synthgen.edgecases import FieldPlan
from synthgen.fill import Pen, write_field
from synthgen.scan import PROFILES, scan
from synthgen.values import Value
from synthgen.writers import make_writer

FILLED_SHARE: Final = 0.7


@dataclass(frozen=True, slots=True)
class PageTrial:
    page: int
    scans: int
    identified: int
    aligned: int

    @property
    def passed(self) -> bool:
        return self.identified == self.aligned == self.scans


def _made_up(field: FieldDef) -> Value:
    """Something to write: only its amount of ink matters."""
    spec = field.spec
    if isinstance(spec, RadioGroupSpec):
        return Value(spec.options[0].value, spec.options[0].value)
    if isinstance(spec, DateSpec):
        text = "28122026"[: spec.box_count or 8]
    elif isinstance(spec, CharBoxesSpec | TextLineSpec):
        text = "1234567890123" if field.charset is Charset.DIGITS else "SAMPLE NAME 12"
        if isinstance(spec, CharBoxesSpec):
            text = text[: spec.count]
    else:
        return Value(True, True)
    return Value(text, text)


def fill(page: TemplatePage, fields: Sequence[FieldDef], seed: int) -> Image.Image:
    """The page with most of its fields written in, another choice for each seed."""
    image = Image.fromarray(page.image, "L")
    rng = np.random.default_rng([page.page, seed])
    pen = Pen(image, round(page.dpi), make_writer(seed, 1), rng)
    for field in fields:
        if field.page == page.page and rng.random() < FILLED_SHARE:
            write_field(pen, field, FieldPlan(_made_up(field)))
    return image


def try_form(
    form: CatalogForm, others: Sequence[CatalogForm] = (), scans: int = 3
) -> list[PageTrial]:
    """``others``: the customer's other published forms, which must not be mistaken for it."""
    catalog = [form, *others]

    def attempt(job: tuple[TemplatePage, int]) -> tuple[int, bool, bool]:
        page, seed = job
        filled = fill(page, form.definition.fields, seed)
        rng = np.random.default_rng([page.page, seed])
        scanned = scan(filled, round(page.dpi), PROFILES["typical"], rng, dpi=200)
        gray = np.asarray(scanned.image.convert("L"), dtype=np.uint8)
        skew = assess(gray, 200.0, 8).skew_degrees
        flat = normalize(gray, 200.0)
        found = identify(flat, 200.0, skew, catalog)
        right = found.outcome is IdentifyOutcome.IDENTIFIED and (
            found.form_id,
            found.form_version,
            found.form_page,
        ) == (page.form_id, page.form_version, page.page)
        definition = form.definition.page(page.page)
        result = register(flat, 200.0, skew, page.image, page.dpi, definition)
        return page.page, right, result.accepted

    jobs = [(page, seed) for page in form.pages for seed in range(scans)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(attempt, jobs))
    return [
        PageTrial(
            page.page,
            scans,
            sum(right for n, right, _ in results if n == page.page),
            sum(aligned for n, _, aligned in results if n == page.page),
        )
        for page in form.pages
    ]
