"""Published Form Definitions and their template pages, as identification needs them (ADR 0025).

``FormCatalog`` is the interface. Until the Form Definition registry with maker-checker publishing
exists (Phase 1 step 12), ``DirectoryFormCatalog`` reads Form Definitions from a directory
(``forms/<form>/form.yaml`` plus template images). Template images are verified against the
SHA-256 in their Form Definition before use.
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageFilter

from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.pipeline.quality import Gray, normalize


class CatalogError(ValueError):
    pass


THUMB_SIZE: Final = (62, 88)
"""Width and height of the correlation thumbnails (A4 aspect)."""


THUMB_BLUR: Final = 1.0
"""Gaussian blur (thumbnail pixels) so thin form rules still overlap after a small shift."""


def thumbnail(gray: Gray, skew_degrees: float = 0.0) -> NDArray[np.float64]:
    """Zero-mean, unit-variance, slightly blurred thumbnail of a page, deskewed first."""
    image = Image.fromarray(gray, "L")
    if abs(skew_degrees) > 0.1:
        image = image.rotate(skew_degrees, resample=Image.Resampling.BILINEAR, fillcolor=255)
    image = image.resize(THUMB_SIZE, Image.Resampling.BOX).filter(
        ImageFilter.GaussianBlur(THUMB_BLUR)
    )
    small = np.asarray(image, dtype=np.float64)
    result: NDArray[np.float64] = (small - small.mean()) / (small.std() + 1e-9)
    return result


@dataclass(frozen=True, slots=True)
class TemplatePage:
    form_id: str
    form_version: str
    page: int
    image: Gray
    """Normalized template page (same preprocessing as scans), at ``dpi``."""
    dpi: float
    has_qr: bool
    thumb: NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class CatalogForm:
    definition: FormDefinition
    pages: Sequence[TemplatePage]

    @property
    def key(self) -> tuple[str, str]:
        return self.definition.form_id, self.definition.version


class CatalogPageNotFoundError(LookupError):
    pass


def catalog_page(
    forms: Sequence[CatalogForm], form_id: str, version: str, number: int
) -> tuple[CatalogForm, TemplatePage]:
    for form in forms:
        if form.key == (form_id, version):
            for page in form.pages:
                if page.page == number:
                    return form, page
    raise CatalogPageNotFoundError("form page is not in the catalog")


class FormCatalog(Protocol):
    def forms(self) -> Sequence[CatalogForm]:
        """Published forms that incoming pages may belong to."""
        ...


def load_catalog_form(definition_path: Path) -> CatalogForm:
    definition = load_form_definition(definition_path)
    pages: list[TemplatePage] = []
    for page in definition.pages:
        if page.template is None:
            continue
        data = (definition_path.parent / page.template.path).read_bytes()
        if hashlib.sha256(data).hexdigest() != page.template.sha256:
            raise CatalogError("template image does not match the SHA-256 in its Form Definition")
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            gray = np.asarray(image.convert("L"), dtype=np.uint8)
        normalized = normalize(gray, page.template.dpi)
        pages.append(
            TemplatePage(
                definition.form_id,
                definition.version,
                page.number,
                normalized,
                float(page.template.dpi),
                any(anchor.kind == "qr_code" for anchor in page.anchors),
                thumbnail(normalized),
            )
        )
    return CatalogForm(definition, tuple(pages))


class DirectoryFormCatalog:
    """Every ``*/form.yaml`` under ``root``. Loaded once; restart workers to pick up changes."""

    def __init__(self, root: Path) -> None:
        self._forms = tuple(load_catalog_form(p) for p in sorted(root.glob("*/form.yaml")))
        keys = [f.key for f in self._forms]
        if len(keys) != len(set(keys)):
            raise CatalogError("two Form Definitions with the same form ID and version")

    def forms(self) -> Sequence[CatalogForm]:
        return self._forms
