"""Where review finds a document's Form Definition (ADR 0030).

Review needs only the definition (fields, keying rules, plugins), not the decoded templates. The
API reads it from the registry (``admin``), the worker from its catalog; both implement this.
"""

from __future__ import annotations

from typing import Protocol

from ocricr.core.ids import TenantId
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.pipeline.api import FormCatalog


class Definitions(Protocol):
    def definition(self, tenant: TenantId, form_id: str, version: str) -> FormDefinition | None:
        """The published or retired version a document is pinned to, or None."""
        ...

    def published(self, tenant: TenantId) -> list[FormDefinition]:
        """The published versions, for supervisors classifying pages by hand."""
        ...


class CatalogDefinitions:
    """``Definitions`` from a pipeline catalog (the worker's, or a directory in development)."""

    def __init__(self, catalog: FormCatalog) -> None:
        self.catalog = catalog

    def definition(self, tenant: TenantId, form_id: str, version: str) -> FormDefinition | None:
        form = self.catalog.form(tenant, form_id, version)
        return None if form is None else form.definition

    def published(self, tenant: TenantId) -> list[FormDefinition]:
        return [form.definition for form in self.catalog.forms(tenant)]
