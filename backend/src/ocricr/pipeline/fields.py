"""The ``pipeline.crop`` stage and the stored field crops (Phase 1 plan §5.7; ADR 0036).

Once every form page of a document is registered, each field of its Form Definition is cropped
in the template frame (``cropping``), stored as an encrypted object, and read by the first
recognizer that supports its type (Phase 1: photo and signature presence). The crop's quad in
page pixels is its ``FieldLocation``. Then the document moves to ``extracted``.

Crops are written once. A repeated delivery finds the rows already there and only finishes the
document's transition; objects already stored are kept.
"""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np
from PIL import Image
from sqlalchemy import Connection, Engine, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.clock import Clock
from ocricr.core.crypto import ValueCipher
from ocricr.core.db import tenant_transaction
from ocricr.core.ids import DocumentId, PageId, TenantId
from ocricr.core.jobs import JobContext, PermanentJobError, RetryableJobError
from ocricr.core.log import get_logger
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.formdef import FieldDef, FieldType, FormDefinition
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.core.storage import ObjectExistsError, ObjectKey, ObjectStore
from ocricr.pipeline.card_values import CardStage, store_cards
from ocricr.pipeline.catalog import CatalogPageNotFoundError, FormCatalog, find_page
from ocricr.pipeline.cropping import CROP_DPI, FieldCrop, Reach, crop_field, picture_reach
from ocricr.pipeline.documents import DocumentLifecycle, TransactionalQueue
from ocricr.pipeline.pages import PageRegistry, PageStatus, PageView, homography_tag
from ocricr.pipeline.stages import CROP_JOB, review_job
from ocricr.pipeline.tables import pipeline_documents, pipeline_field_crops
from ocricr.recognition.api import Candidate, FieldImage, Recognition, Recognizers

log = get_logger(__name__)

COMPONENT: Final = SafeStr("pipeline.cropping")
COMPONENT_VERSION: Final = SafeStr("1.2.0")
_PRESENCE: Final = frozenset({FieldType.PHOTO, FieldType.SIGNATURE})


def crop_key(document_id: DocumentId, field_name: str, alignment: str | None = None) -> ObjectKey:
    """Where a field's crop is stored. Objects are write-once, so crops made after a manual
    alignment carry that alignment's tag and never collide with earlier ones (ADR 0040)."""
    name = field_name if alignment is None else f"{field_name}-{alignment}"
    return ObjectKey.of("documents", document_id, "fields", f"{name}.png")


def alignment_tag(page: PageView) -> str | None:
    """The tag of a manual alignment; None for automatic registration."""
    if page.alignment_method != "manual" or page.homography is None:
        return None
    return homography_tag(page.homography)


def _candidates_context(document_id: DocumentId, field_name: str) -> str:
    return f"pipeline_field_crops.candidates:{document_id}:{field_name}"


@dataclass(frozen=True, slots=True)
class FieldCropView:
    document_id: DocumentId
    field_name: str
    page_id: PageId
    crop_key: ObjectKey
    crop_dpi: float
    margin_mm: float
    quad: tuple[tuple[float, float], ...]
    """Corners of the field's region plus margin in page pixels, clockwise from top-left. The
    stored picture may show more around it (``cropping.picture_reach``)."""
    shift_mm: tuple[float, float]
    outside_scan: bool
    recognizer: str | None
    recognizer_version: str | None
    calibrated: bool | None
    confidence: float | None


class FieldCrops:
    """Read access to a document's field crops (for review and the API)."""

    def __init__(self, cipher: ValueCipher) -> None:
        self.cipher = cipher

    def for_document(self, conn: Connection, document_id: DocumentId) -> list[FieldCropView]:
        rows = conn.execute(
            select(pipeline_field_crops)
            .where(pipeline_field_crops.c.document_id == document_id)
            .order_by(pipeline_field_crops.c.field_name)
        ).all()
        return [
            FieldCropView(
                r.document_id,
                r.field_name,
                r.page_id,
                ObjectKey(r.crop_key),
                r.crop_dpi,
                r.margin_mm,
                tuple(zip(r.quad[0::2], r.quad[1::2], strict=True)),
                (r.shift_x_mm, r.shift_y_mm),
                r.outside_scan,
                r.recognizer,
                r.recognizer_version,
                r.calibrated,
                r.confidence,
            )
            for r in rows
        ]

    def candidates(
        self, conn: Connection, tenant: TenantId, document_id: DocumentId, field_name: str
    ) -> tuple[Candidate, ...]:
        """The recognizer's candidates for one field (decrypted), or () if none ran."""
        sealed = conn.execute(
            select(pipeline_field_crops.c.candidates).where(
                pipeline_field_crops.c.document_id == document_id,
                pipeline_field_crops.c.field_name == field_name,
            )
        ).scalar_one_or_none()
        return self.opened(tenant, document_id, field_name, sealed)

    def opened(
        self, tenant: TenantId, document_id: DocumentId, field_name: str, sealed: object
    ) -> tuple[Candidate, ...]:
        if not isinstance(sealed, bytes):
            return ()
        plain = self.cipher.open(tenant, _candidates_context(document_id, field_name), sealed)
        return tuple(Candidate(c["value"], c["confidence"]) for c in json.loads(plain))


class CropHandler:
    """``pipeline.crop``: field crops, field locations and recognizer candidates per document."""

    kind = CROP_JOB
    ACTOR: Final = SafeStr("job:pipeline.crop")

    def __init__(
        self,
        engine: Engine,
        store: ObjectStore,
        queue: TransactionalQueue,
        clock: Clock,
        catalog: FormCatalog,
        cipher: ValueCipher,
        recognizers: Recognizers,
        cards: CardStage | None = None,
    ) -> None:
        self.engine, self.store, self.clock = engine, store, clock
        self.catalog, self.cipher, self.recognizers = catalog, cipher, recognizers
        self.cards = cards
        self.pages = PageRegistry(clock)
        self.lifecycle = DocumentLifecycle(queue, clock)

    def _document(self, ctx: JobContext) -> DocumentId:
        document_id = ctx.payload.get("document_id")
        if not isinstance(document_id, DocumentId):
            raise PermanentJobError(SafeStr("bad_payload"))
        return document_id

    def run(self, ctx: JobContext) -> None:
        document_id = self._document(ctx)
        started = self.clock.now()
        with tenant_transaction(self.engine) as conn:
            document = self.lifecycle.get(conn, document_id)
            if document.state is not DocumentState.CLASSIFIED:
                return  # already cropped, or moved on
            if document.form_id is None or document.form_version is None:
                raise PermanentJobError(SafeStr("form_unknown"))
            pages = self.pages.for_document(conn, document_id)
            done = set(
                conn.execute(
                    select(pipeline_field_crops.c.field_name).where(
                        pipeline_field_crops.c.document_id == document_id
                    )
                ).scalars()
            )
        form_key = (str(document.form_id), str(document.form_version))
        form = self.catalog.form(ctx.tenant, *form_key)
        if form is None:
            raise PermanentJobError(SafeStr("form_not_in_catalog"))
        registered = {
            p.form_page: p
            for p in pages
            if p.role == "form_page" and p.status is PageStatus.REGISTERED
        }
        rows: list[dict[str, object]] = []
        for number in sorted({f.page for f in form.definition.fields}):
            fields = [f for f in form.definition.fields if f.page == number and f.name not in done]
            if not fields:
                continue
            page = registered.get(number)
            if page is None:
                raise PermanentJobError(SafeStr("page_not_registered"))
            reach = {f.name: picture_reach(f, form.definition.fields) for f in fields}
            rows += self._crop_page(ctx, document_id, form_key, page, fields, reach)

        card_rows: list[dict[str, object]] = []
        if self.cards is not None and self.cards.wanted(form.definition, pages):
            written = self._written(ctx.tenant, document_id, form.definition, rows)
            card_rows = self.cards.read(ctx.tenant, document_id, form.definition, pages, written)

        outside = sum(1 for r in rows if r["outside_scan"])
        with tenant_transaction(self.engine) as conn:
            conn.execute(
                select(pipeline_documents.c.id)
                .where(pipeline_documents.c.id == document_id)
                .with_for_update()
            ).one()
            if self.lifecycle.get(conn, document_id).state is not DocumentState.CLASSIFIED:
                return
            if rows:
                conn.execute(
                    pg_insert(pipeline_field_crops)
                    .values(rows)
                    .on_conflict_do_nothing(index_elements=["document_id", "field_name"])
                )
            store_cards(conn, card_rows)
            self.lifecycle.record_stage_run(
                conn,
                document_id,
                stage=SafeStr(CROP_JOB),
                component=COMPONENT,
                component_version=COMPONENT_VERSION,
                attempt=ctx.attempt,
                outcome=SafeStr("succeeded"),
                started_at=started,
                finished_at=self.clock.now(),
                job_id=ctx.job_id,
            )
            self.lifecycle.transition(
                conn,
                document_id,
                DocumentState.EXTRACTED,
                actor=self.ACTOR,
                next_jobs=[review_job(ctx.tenant, document_id, self._generation(pages))],
            )
        log.info("document.cropped", document_id=document_id, fields=len(rows), outside=outside)

    def _written(
        self,
        tenant: TenantId,
        document_id: DocumentId,
        form: FormDefinition,
        rows: Sequence[dict[str, object]],
    ) -> dict[str, str]:
        """What the machine read of the handwriting in the fields a card may state. Fields read
        by an earlier attempt (before a manual alignment) come from the database."""
        fresh = {r["field_name"]: r["candidates"] for r in rows}
        crops = FieldCrops(self.cipher)
        written = {}
        with tenant_transaction(self.engine) as conn:
            for f in form.fields:
                if not f.card_fields:
                    continue
                if f.name in fresh:
                    found = crops.opened(tenant, document_id, f.name, fresh[f.name])
                else:
                    found = crops.candidates(conn, tenant, document_id, f.name)
                if found and isinstance(found[0].value, str):
                    written[f.name] = found[0].value
        return written

    @staticmethod
    def _generation(pages: Sequence[PageView]) -> str | None:
        """Distinguishes the review routing after a manual re-alignment (jobs are idempotent by
        key, so the same key would never run again)."""
        tags = sorted(t for p in pages if (t := alignment_tag(p)) is not None)
        return None if not tags else hashlib.sha256(",".join(tags).encode()).hexdigest()[:12]

    def _crop_page(
        self,
        ctx: JobContext,
        document_id: DocumentId,
        form_key: tuple[str, str],
        page: PageView,
        fields: Sequence[FieldDef],
        reach: Mapping[str, Reach],
    ) -> list[dict[str, object]]:
        if page.homography is None or page.normalized_key is None or page.form_page is None:
            raise PermanentJobError(SafeStr("page_not_registered"))
        try:
            _, template = find_page(self.catalog, ctx.tenant, *form_key, page.form_page)
        except CatalogPageNotFoundError:
            raise PermanentJobError(SafeStr("form_page_not_in_catalog")) from None
        original = self._image(ctx, page.record.image_key)
        normalized = np.asarray(self._image(ctx, page.normalized_key).convert("L"), np.uint8)
        mm_to_px = np.asarray(page.homography, dtype=np.float64).reshape(3, 3)
        scan_dpi = page.record.dpi_x or CROP_DPI
        rows = []
        for field in fields:
            dpi = max(CROP_DPI, round(scan_dpi)) if field.type in _PRESENCE else CROP_DPI
            crop = crop_field(
                original, normalized, template.image, template.dpi, mm_to_px, field.region, dpi,
                reach=reach[field.name],
            )  # fmt: skip
            key = crop_key(document_id, field.name, alignment_tag(page))
            self._store(ctx, key, crop)
            recognition = self._recognize(field, crop)
            rows.append(self._row(ctx, document_id, page.page_id, field, key, crop, recognition))
        return rows

    def _image(self, ctx: JobContext, key: ObjectKey) -> Image.Image:
        with Image.open(io.BytesIO(self.store.get(ctx.tenant, key)), formats=["PNG"]) as image:
            image.load()
            return image.convert("RGB") if image.mode not in ("L", "RGB") else image.copy()

    def _store(self, ctx: JobContext, key: ObjectKey, crop: FieldCrop) -> None:
        out = io.BytesIO()
        crop.image.save(out, format="PNG", compress_level=3)
        try:
            self.store.put(ctx.tenant, key, out.getvalue(), content_type="image/png")
        except ObjectExistsError:  # written by an earlier attempt: crops are deterministic
            if self.store.head(ctx.tenant, key) is None:
                raise RetryableJobError(SafeStr("crop_store_conflict")) from None

    def _recognize(self, field: FieldDef, crop: FieldCrop) -> Recognition | None:
        recognizer = self.recognizers.for_field(field)
        if recognizer is None:
            return None
        return recognizer.recognize(
            FieldImage(field, crop.gray, crop.template, crop.dpi, crop.margin_mm)
        )

    def _row(
        self,
        ctx: JobContext,
        document_id: DocumentId,
        page_id: PageId,
        field: FieldDef,
        key: ObjectKey,
        crop: FieldCrop,
        recognition: Recognition | None,
    ) -> dict[str, object]:
        sealed = None
        if recognition is not None:
            plain = json.dumps(
                [{"value": c.value, "confidence": c.confidence} for c in recognition.candidates]
            ).encode()
            sealed = self.cipher.seal(
                ctx.tenant, _candidates_context(document_id, field.name), plain
            )
        return {
            "tenant_id": ctx.tenant,
            "document_id": document_id,
            "field_name": field.name,
            "page_id": page_id,
            "crop_key": key.value,
            "crop_dpi": crop.dpi,
            "margin_mm": crop.margin_mm,
            "quad": [float(v) for point in crop.quad for v in point],
            "shift_x_mm": crop.shift_mm[0],
            "shift_y_mm": crop.shift_mm[1],
            "outside_scan": crop.outside_scan,
            "recognizer": None if recognition is None else recognition.component.name,
            "recognizer_version": None if recognition is None else recognition.component.version,
            "calibrated": None if recognition is None else recognition.calibrated,
            "confidence": None if recognition is None else recognition.best.confidence,
            "candidates": sealed,
            "created_at": self.clock.now(),
        }

    def on_dead_letter(self, ctx: JobContext, reason: SafeStr) -> None:
        document_id = self._document(ctx)
        with tenant_transaction(self.engine) as conn:
            self.lifecycle.route_failure(conn, document_id, reason=reason, actor=self.ACTOR)
        log.info("document.crop_failed", document_id=document_id, reason=reason)
