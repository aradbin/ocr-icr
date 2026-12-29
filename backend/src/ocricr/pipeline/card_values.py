"""Stored results of reading the cards behind a form (docs/plans/nid-cards.md, step 5).

``CardStage`` runs inside ``pipeline.crop``, after the fields are read. ``CardValues`` is what
review and the API may see. Values are sealed with ``ValueCipher``, strips are encrypted objects.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import numpy as np
from PIL import Image
from sqlalchemy import Connection, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.ids import DocumentId, TenantId
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.formdef import FormDefinition, load_form_definition
from ocricr.core.storage import ObjectExistsError, ObjectKey, ObjectStore
from ocricr.pipeline.attached_cards import (
    CardPage,
    CardReading,
    CardSource,
    CardState,
    read_attached_cards,
)
from ocricr.pipeline.pages import PageStatus, PageView, homography_tag
from ocricr.pipeline.tables import pipeline_card_values
from ocricr.recognition.api import LineReader
from ocricr.validation.api import check_plugins

log = get_logger(__name__)

MAX_PAGES: Final = 20
"""Attachments searched for cards per document, in scan order."""


class CardDefinitionError(ValueError):
    pass


def load_card_definitions(folder: Path) -> tuple[FormDefinition, ...]:
    """Every ``<card>/form.yaml`` in ``folder``. A folder without a usable one is an error."""
    definitions = tuple(load_form_definition(p) for p in sorted(folder.glob("*/form.yaml")))
    if not definitions or any(check_plugins(d) for d in definitions):
        raise CardDefinitionError("no usable card definitions")
    return definitions


@dataclass(frozen=True, slots=True)
class CardValueView:
    field_name: str
    state: CardState
    source: CardSource | None
    crop_key: ObjectKey | None
    values: tuple[str, ...] = field(repr=False)
    """Every way the card states the value; the first one is offered. Empty unless read."""


def _context(document_id: DocumentId, field_name: str) -> str:
    return f"pipeline_card_values.reading:{document_id}:{field_name}"


class CardValues:
    def __init__(self, cipher: ValueCipher) -> None:
        self.cipher = cipher

    def get(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId, field_name: str
    ) -> CardValueView | None:
        t = pipeline_card_values
        row = conn.execute(
            select(t).where(t.c.document_id == document_id, t.c.field_name == field_name)
        ).one_or_none()
        if row is None:
            return None
        values: tuple[str, ...] = ()
        if row.reading is not None:
            plain = self.cipher.open(tenant, _context(document_id, field_name), row.reading)
            values = tuple(json.loads(plain))
        return CardValueView(
            field_name,
            CardState(row.state),
            None if row.source is None else CardSource(row.source),
            None if row.crop_key is None else ObjectKey(row.crop_key),
            values,
        )


def forget_cards(conn: Connection, document_id: DocumentId) -> None:
    """Before a document is read again (manual alignment)."""
    conn.execute(
        delete(pipeline_card_values).where(pipeline_card_values.c.document_id == document_id)
    )


class CardStage:
    """Reads the cards of one document. Without card definitions it does nothing."""

    def __init__(
        self,
        store: ObjectStore,
        clock: Clock,
        cipher: ValueCipher,
        definitions: Sequence[FormDefinition] = (),
        reader: LineReader | None = None,
    ) -> None:
        self.store, self.clock, self.cipher = store, clock, cipher
        self.definitions, self.reader = definitions, reader

    def wanted(self, form: FormDefinition, pages: Sequence[PageView]) -> bool:
        return bool(self.definitions and self._attachments(pages)) and any(
            f.card_fields for f in form.fields
        )

    @staticmethod
    def _attachments(pages: Sequence[PageView]) -> list[PageView]:
        return [
            p
            for p in pages
            if p.role == "attachment"
            and p.status is PageStatus.UNIDENTIFIED
            and p.normalized_key is not None
        ]

    def read(
        self,
        tenant: TenantId,
        document_id: DocumentId,
        form: FormDefinition,
        pages: Sequence[PageView],
        written: Mapping[str, str],
    ) -> list[dict[str, object]]:
        """Rows for ``pipeline_card_values``; the strips are stored on the way."""
        attachments = self._attachments(pages)
        searched = attachments[:MAX_PAGES]
        images = [self._page(tenant, p) for p in searched]
        readings = read_attached_cards(
            images, form, self.definitions, self.reader, written, self.clock.now().date()
        )
        log.info(
            "document.cards_read",
            document_id=document_id,
            pages=len(searched),
            pages_skipped=len(attachments) - len(searched),
            states=tuple(SafeStr(r.state) for r in readings),
        )
        return [self._row(tenant, document_id, searched, r) for r in readings]

    def _page(self, tenant: TenantId, page: PageView) -> CardPage:
        if page.normalized_key is None:  # filtered above
            raise AssertionError
        data = self.store.get(tenant, page.normalized_key)
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            return CardPage(np.asarray(image.convert("L"), np.uint8), page.record.dpi_x or 300.0)

    def _row(
        self,
        tenant: TenantId,
        document_id: DocumentId,
        pages: Sequence[PageView],
        reading: CardReading,
    ) -> dict[str, object]:
        page_id = key = sealed = None
        if reading.strip is not None and reading.page is not None:
            page = pages[reading.page]
            page_id = page.page_id
            key = strip_key(document_id, reading, page)
            out = io.BytesIO()
            Image.fromarray(reading.strip).save(out, format="PNG", compress_level=3)
            with suppress(ObjectExistsError):  # an earlier attempt: the key names the exact strip
                self.store.put(tenant, key, out.getvalue(), content_type="image/png")
        if reading.state is CardState.READ:
            sealed = self.cipher.seal(
                tenant,
                _context(document_id, reading.field_name),
                json.dumps(reading.values).encode(),
            )
        return {
            "tenant_id": tenant,
            "document_id": document_id,
            "field_name": reading.field_name,
            "state": reading.state.value,
            "source": None if reading.source is None else reading.source.value,
            "card_id": None if reading.card is None else reading.card.form_id,
            "card_version": None if reading.card is None else reading.card.version,
            "page_id": page_id,
            "crop_key": None if key is None else key.value,
            "confidence": reading.confidence,
            "reading": sealed,
            "created_at": self.clock.now(),
        }


def strip_key(document_id: DocumentId, reading: CardReading, page: PageView) -> ObjectKey:
    """Objects are written once, so the name says which part of which page it is."""
    tag = homography_tag((page.record.source_index, *reading.region))
    return ObjectKey.of("documents", document_id, "cards", f"{reading.field_name}-{tag}.png")


def store_cards(conn: Connection, rows: Sequence[dict[str, object]]) -> None:
    if rows:
        conn.execute(
            pg_insert(pipeline_card_values)
            .values(list(rows))
            .on_conflict_do_nothing(index_elements=["document_id", "field_name"])
        )
