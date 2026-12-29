"""Will scans of this form be recognized? Simulated scans of each blank page go through the
pipeline's own identification and registration, before anyone prints or publishes anything."""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np
from PIL import Image

from ocricr.pipeline.catalog import CatalogForm, TemplatePage
from ocricr.pipeline.identify import IdentifyOutcome, identify
from ocricr.pipeline.quality import assess, normalize
from ocricr.pipeline.registration import register
from synthgen.scan import PROFILES, scan


@dataclass(frozen=True, slots=True)
class PageTrial:
    page: int
    scans: int
    identified: int
    aligned: int

    @property
    def passed(self) -> bool:
        return self.identified == self.aligned == self.scans


def try_form(
    form: CatalogForm, others: Sequence[CatalogForm] = (), scans: int = 3
) -> list[PageTrial]:
    """``others``: the customer's other published forms, which must not be mistaken for it."""
    catalog = [form, *others]

    def attempt(job: tuple[TemplatePage, int]) -> tuple[int, bool, bool]:
        page, seed = job
        blank = Image.fromarray(page.image, "L")
        rng = np.random.default_rng([page.page, seed])
        scanned = scan(blank, round(page.dpi), PROFILES["typical"], rng, dpi=200)
        gray = np.asarray(scanned.image.convert("L"), dtype=np.uint8)
        skew = assess(gray, 200.0, 8).skew_degrees
        flat = normalize(gray, 200.0)
        found = identify(flat, skew, catalog)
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
