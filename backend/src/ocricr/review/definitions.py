"""Where review finds a document's Form Definition (ADR 0030).

Review needs only the definition (fields, keying rules, plugins), not the decoded templates. The
API reads it from the registry (``admin``), the worker from its catalog; both implement this.
"""

from __future__ import annotations

from typing import Protocol

from ocricr.core.ids import TenantId
from ocricr.core.schemas.formdef import FormDefinition


class Definitions(Protocol):
    def definition(self, tenant: TenantId, form_id: str, version: str) -> FormDefinition | None:
        """The published or retired version a document is pinned to, or None."""
        ...
