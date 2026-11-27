"""Published Form Definitions and their template pages, as identification needs them (ADR 0025).

``FormCatalog`` is the interface. Until the Form Definition registry with maker-checker publishing
exists (Phase 1 step 12), ``DirectoryFormCatalog`` reads Form Definitions from a directory
(``forms/<form>/form.yaml`` plus template images). Template images are verified against the
SHA-256 in their Form Definition before use.
"""

from __future__ import annotations

import hashlib
import io
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageFilter

from ocricr.core.ids import TenantId
from ocricr.core.schemas.formdef import (
    FormDefinition,
    load_form_definition,
    parse_form_definition,
)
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
    def forms(self, tenant: TenantId) -> Sequence[CatalogForm]:
        """The tenant's published forms: what incoming pages may be identified as."""
        ...

    def form(self, tenant: TenantId, form_id: str, version: str) -> CatalogForm | None:
        """A published or retired version: documents pinned to it are finished with it."""
        ...


def find_page(
    catalog: FormCatalog, tenant: TenantId, form_id: str, version: str, number: int
) -> tuple[CatalogForm, TemplatePage]:
    form = catalog.form(tenant, form_id, version)
    if form is None:
        raise CatalogPageNotFoundError("form version is not in the catalog")
    return catalog_page([form], form_id, version, number)


def load_catalog_form(definition_path: Path) -> CatalogForm:
    definition = load_form_definition(definition_path)
    files = {
        page.template.path: (definition_path.parent / page.template.path).read_bytes()
        for page in definition.pages
        if page.template is not None
    }
    return catalog_form(definition_path.read_text(encoding="utf-8"), files)


def catalog_form(definition_yaml: str, files: Mapping[str, bytes]) -> CatalogForm:
    """A catalog entry from a Form Definition's YAML and its template bytes (by path), each
    checked against the SHA-256 in the YAML. Templates are approved configuration (ADR 0029)."""
    definition = parse_form_definition(definition_yaml)
    pages: list[TemplatePage] = []
    for page in definition.pages:
        if page.template is None:
            continue
        data = files.get(page.template.path)
        if data is None:
            raise CatalogError("a template image is missing")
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

    def forms(self, tenant: TenantId) -> Sequence[CatalogForm]:
        """The same forms for every tenant: development and tests."""
        return self._forms

    def form(self, tenant: TenantId, form_id: str, version: str) -> CatalogForm | None:
        return next((f for f in self._forms if f.key == (form_id, version)), None)


class FormSource(Protocol):
    """Where a registry-backed catalog reads published forms (``admin`` implements it)."""

    def revision(self, tenant: TenantId) -> str:
        """Changes whenever the tenant's published or retired forms change; cheap to compute."""
        ...

    def packages(self, tenant: TenantId) -> Sequence[tuple[str, str, Mapping[str, bytes]]]:
        """(status, YAML, template bytes by path) of each published or retired version."""
        ...


@dataclass(slots=True)
class _Loaded:
    checked_at: float
    revision: str
    published: tuple[CatalogForm, ...]
    every: dict[tuple[str, str], CatalogForm]


class RegistryFormCatalog:
    """The tenant's forms from the registry (plan §5.8). A form approved for publishing is picked
    up within ``refresh_seconds``, without restarting workers; templates are decoded once per
    revision."""

    def __init__(
        self,
        source: FormSource,
        refresh_seconds: float = 30.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source, self._refresh, self._now = source, refresh_seconds, monotonic
        self._cache: dict[TenantId, _Loaded] = {}
        self._lock = threading.Lock()

    def _load(self, tenant: TenantId) -> _Loaded:
        with self._lock:
            now = self._now()
            loaded = self._cache.get(tenant)
            if loaded is not None and now - loaded.checked_at < self._refresh:
                return loaded
            revision = self._source.revision(tenant)
            if loaded is not None and loaded.revision == revision:
                loaded.checked_at = now
                return loaded
            published, every = [], {}
            for status, text, files in self._source.packages(tenant):
                form = catalog_form(text, files)
                every[form.key] = form
                if status == "published":
                    published.append(form)
            loaded = _Loaded(now, revision, tuple(published), every)
            self._cache[tenant] = loaded
            return loaded

    def forms(self, tenant: TenantId) -> Sequence[CatalogForm]:
        return self._load(tenant).published

    def form(self, tenant: TenantId, form_id: str, version: str) -> CatalogForm | None:
        return self._load(tenant).every.get((form_id, version))
