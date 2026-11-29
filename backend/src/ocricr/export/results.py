"""Assemble the canonical ``DocumentResult`` from the tables (Phase 1 plan §7; ADR 0032).

The result is built when it is needed (export, pull API) from what ``pipeline`` and ``review``
own, never stored as one blob. It carries values, provenance and review history: it is personal
data, so it is never logged, and only the delivery's SHA-256 is kept.

Codes stored by older stages may not be schema slugs (``unexpected:TypeError``); they are
mapped to slugs here (``unexpected.typeerror``) rather than dropped.
"""

from __future__ import annotations

import re
from typing import Any, Final, Literal, cast

from ocricr.core.ids import TenantId, UserId
from ocricr.core.schemas.common import SCHEMA_VERSION
from ocricr.core.schemas.formdef import FormDefinition
from ocricr.core.schemas.lifecycle import FieldState
from ocricr.core.schemas.result import (
    Actor,
    Alignment,
    Classification,
    ComponentRef,
    DocumentResult,
    ExportRef,
    FieldLocation,
    FieldResult,
    FinalValue,
    HumanActor,
    ImageQuality,
    PageResult,
    Point,
    Provenance,
    Quad,
    ReviewAction,
    RuleActor,
    StageRun,
    StateChange,
    ValidationOutcome,
)
from ocricr.pipeline.api import CropLocation, DocumentRecord, PageView
from ocricr.review.api import ActionRecord, FinalField, ReviewRecord

_SLUG: Final = re.compile(r"^[a-z][a-z0-9_]*(?:[.\-][a-z0-9_]+)*$")
_VERSION: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+\-]{0,63}$")
_MAX_PX: Final = 100_000.0
_ALIGN_METHODS: Final = frozenset({"corner_marks", "direct", "manual"})

_ACTIONS: Final[dict[tuple[str, str | None], str]] = {
    ("key", None): "key",
    ("correct", None): "correct",
    ("adjudicate", None): "adjudicate",
    ("mark", "illegible"): "mark_illegible",
    ("mark", "empty"): "mark_empty",
    ("correct", "illegible"): "mark_illegible",
    ("correct", "empty"): "mark_empty",
    ("adjudicate", "illegible"): "mark_illegible",
    ("adjudicate", "empty"): "mark_empty",
}


def slug(code: str) -> str:
    """A stored code as a schema slug: lower case, ``:`` as ``.``, anything else as ``_``."""
    text = re.sub(r"[^a-z0-9_.\-]", "_", code.lower().replace(":", "."))
    text = re.sub(r"[.\-]{2,}", ".", text).strip(".-")
    if not text:
        return "other"
    if not text[0].isalpha():
        text = "x" + text
    text = text[:64].rstrip(".-")
    return text if _SLUG.fullmatch(text) else "other"


def _version(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9.+\-]", "-", text)[:64]
    return cleaned if _VERSION.fullmatch(cleaned) else "0"


def _actor(produced_by: str) -> Actor:
    try:
        return HumanActor(user_id=UserId.parse(produced_by))
    except ValueError:
        return RuleActor(rule=slug(produced_by))


def _px(value: float) -> float:
    return min(max(float(value), 0.0), _MAX_PX)


def _location(crop: CropLocation | None, pages: set[Any]) -> FieldLocation | None:
    if crop is None or crop.page_id not in pages or len(crop.quad) != 8:
        return None
    q = [_px(v) for v in crop.quad]
    points = tuple(Point(x=q[i], y=q[i + 1]) for i in range(0, 8, 2))
    return FieldLocation(page_id=crop.page_id, quad=Quad(points=cast(Any, points)))


def _page(page: PageView) -> PageResult:
    r = page.record
    if page.role == "form_page" and page.form_page is not None:
        role: Literal["form_page", "attachment", "blank", "unknown"] = "form_page"
    elif page.role == "attachment":
        role = "attachment"
    elif page.status.value == "blank":
        role = "blank"
    else:
        role = "unknown"
    quality = None
    if r.dpi_x and r.dpi_y and page.skew_degrees is not None:
        quality = ImageQuality(
            dpi_x=max(1, round(r.dpi_x)),
            dpi_y=max(1, round(r.dpi_y)),
            skew_degrees=max(-90.0, min(90.0, page.skew_degrees)),
            blur_score=None if page.blur_score is None else max(0.0, page.blur_score),
            is_blank=page.status.value == "blank",
        )
    alignment = None
    if page.homography is not None and len(page.homography) == 9:
        manual = page.alignment_method == "manual"
        agreement = page.alignment_agreement
        if manual or agreement is not None:
            method = str(page.alignment_method) if page.alignment_method else None
            alignment = Alignment(
                quality=1.0 if manual or agreement is None else min(max(agreement, 0.0), 1.0),
                homography=cast(Any, tuple(float(v) for v in page.homography)),
                method=cast(Any, method if method in _ALIGN_METHODS else None),
            )
    return PageResult(
        page_id=page.page_id,
        source_index=r.source_index,
        role=role,
        form_page=page.form_page if role == "form_page" else None,
        image_key=r.image_key.value,
        image_sha256=r.sha256,
        width_px=r.width,
        height_px=r.height,
        quality=quality,
        alignment=alignment,
        upload_id=r.upload_id,
    )


def _classification(record: DocumentRecord) -> Classification | None:
    doc = record.document
    if doc.form_id is None or doc.form_version is None:
        return None
    form_pages = [p for p in record.pages if p.role == "form_page"]
    methods = {str(p.identify_method) for p in form_pages if p.identify_method is not None}
    method: Literal["qr_code", "anchors", "classifier", "human", "template"]
    if "manual" in methods:
        method, confidence = "human", 1.0
    else:
        method = "qr_code" if "qr_code" in methods else "template"
        scores = [p.identify_score for p in form_pages if p.identify_score is not None]
        confidence = min(max(min(scores), 0.0), 1.0) if scores else 1.0
    return Classification(
        form_id=str(doc.form_id),
        form_version=str(doc.form_version),
        confidence=confidence,
        method=method,
    )


def _review(action: ActionRecord) -> ReviewAction | None:
    kind = _ACTIONS.get((action.action, action.mark))
    if kind is None:
        return None
    return ReviewAction(
        actor=action.actor,
        action=cast(Any, kind),
        value=None if action.mark is not None else action.written,
        at=action.at,
        duration_ms=action.duration_ms,
    )


def _field(
    name: str, final: FinalField, crop: CropLocation | None, pages: set[Any], reviews: list[Any]
) -> FieldResult:
    return FieldResult(
        name=name,
        state=FieldState.FINAL,
        location=_location(crop, pages),
        validations=tuple(
            ValidationOutcome(validator=slug(w), passed=False, code="confirmed")
            for w in final.warnings
        ),
        reviews=tuple(reviews),
        final=FinalValue(
            value=None if final.mark is not None else final.written,
            normalized=None if final.mark is not None else final.normalized,
            produced_by=_actor(final.produced_by),
            at=final.at,
            mark=cast(Any, final.mark),
        ),
    )


def build_result(
    tenant: TenantId,
    record: DocumentRecord,
    review: ReviewRecord | None,
    definition: FormDefinition | None,
    provenance: Provenance | None = None,
    exports: tuple[ExportRef, ...] = (),
) -> DocumentResult:
    """The document as it is now. Raises ``pydantic.ValidationError`` if the tables disagree
    with the schema (a bug, never input: the caller reports a constant reason)."""
    doc = record.document
    pages = [_page(p) for p in record.pages]
    page_ids = {p.page_id for p in pages}
    fields: list[FieldResult] = []
    if review is not None:
        order = [f.name for f in definition.fields] if definition is not None else []
        names = [n for n in order if n in review.fields]
        names += sorted(set(review.fields) - set(names))
        by_field: dict[str, list[ReviewAction]] = {}
        for action in review.actions:
            converted = _review(action)
            if converted is not None:
                by_field.setdefault(action.field_name, []).append(converted)
        fields = [
            _field(n, review.fields[n], record.crops.get(n), page_ids, by_field.get(n, []))
            for n in names
        ]
    history = tuple(
        StateChange(
            from_state=e.from_state,
            to_state=e.to_state,
            at=e.at,
            reason=None if e.reason is None else slug(str(e.reason)),
        )
        for e in record.events
    )
    stages = tuple(
        StageRun(
            stage=slug(r.stage),
            component=ComponentRef(name=slug(r.component), version=_version(r.component_version)),
            started_at=r.started_at,
            finished_at=r.finished_at,
        )
        for r in record.stage_runs
    )
    return DocumentResult(
        schema_version=SCHEMA_VERSION,
        document_id=doc.document_id,
        tenant_id=tenant,
        batch_id=doc.batch_id,
        state=doc.state,
        state_reason=None if doc.reason is None else slug(str(doc.reason)),
        history=history,
        classification=_classification(record),
        pages=tuple(pages),
        fields=tuple(fields),
        stages=stages,
        warnings=tuple(slug(w) for w in review.warnings) if review is not None else (),
        provenance=provenance,
        exports=exports,
    )
