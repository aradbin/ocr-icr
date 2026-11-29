"""Canonical document result 1.0 (BUILD_PLAN §4.2 item 5; ADR 0006, frozen at 1.0.0 in Phase 1).

document → pages → fields → values, with confidence at every level, provenance (which component and
which Form Definition produced what), review history and lifecycle state. Every value is traceable
to an image region (``FieldResult.location``) and to whoever produced it (``Actor``).

This is data, not logs: it holds field values (PII) and is stored encrypted, access-controlled and
audited. Never log it.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from ocricr.core.ids import (
    BatchId,
    DeliveryId,
    DestinationId,
    DocumentId,
    PageId,
    SourceId,
    TenantId,
    UploadId,
    UserId,
)
from ocricr.core.schemas.common import (
    FieldName,
    NfcText,
    Probability,
    SchemaVersion,
    SemVer,
    Sha256Hex,
    Slug,
    StrictModel,
)
from ocricr.core.schemas.lifecycle import (
    DocumentState,
    FieldState,
    check_document_transition,
)

type FieldValue = Annotated[NfcText, Field(max_length=2000)] | bool | None
"""Text (also radio option values and ISO dates), checkbox/presence boolean, or None for empty."""

PixelCoord = Annotated[float, Field(ge=0.0, le=100_000.0, allow_inf_nan=False)]


class ComponentRef(StrictModel):
    """A pipeline component (model, algorithm, rule set) at an exact version."""

    name: Slug
    version: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.+\-]{0,63}$")]
    artifact_sha256: Sha256Hex | None = None
    """Hash of the model artifact, if any (BUILD_PLAN §5.2: hash-verified models)."""


class ModelActor(StrictModel):
    kind: Literal["model"] = "model"
    component: ComponentRef


class RuleActor(StrictModel):
    kind: Literal["rule"] = "rule"
    rule: Slug


class HumanActor(StrictModel):
    kind: Literal["human"] = "human"
    user_id: UserId


type Actor = Annotated[ModelActor | RuleActor | HumanActor, Field(discriminator="kind")]


class Point(StrictModel):
    x: PixelCoord
    y: PixelCoord


class Quad(StrictModel):
    """Four corners (clockwise from top-left) in page-image pixels."""

    points: tuple[Point, Point, Point, Point]


class FieldLocation(StrictModel):
    page_id: PageId
    quad: Quad
    confidence: Probability | None = None


class ValueCandidate(StrictModel):
    value: FieldValue
    """As read from the image."""
    normalized: FieldValue = None
    """After the field's normalizers; what would be exported if this candidate is accepted."""
    confidence: Probability
    """Calibrated probability that this value is exactly right."""
    source: ComponentRef


class CharAlternative(StrictModel):
    text: Annotated[NfcText, Field(min_length=1, max_length=16)]
    confidence: Probability


class CharDetail(StrictModel):
    """One grapheme cluster of the top candidate."""

    text: Annotated[NfcText, Field(min_length=1, max_length=16)]
    confidence: Probability
    alternatives: tuple[CharAlternative, ...] = ()


class ValidationOutcome(StrictModel):
    validator: Slug
    passed: bool
    code: Slug | None = None
    """Machine-readable failure code. Never contains the value."""


class RoutingDecision(StrictModel):
    route: Literal["auto_accept", "review", "double_review"]
    reasons: tuple[Slug, ...] = ()
    threshold: Probability | None = None


class ReviewAction(StrictModel):
    actor: UserId
    action: Literal["confirm", "correct", "mark_illegible", "mark_empty", "key", "adjudicate"]
    """``key``: a blind key typed from the crop (no machine candidate); ``adjudicate``: a senior
    verifier's decision between two keys; ``correct``: a key replaced within the undo window."""
    value: FieldValue
    at: AwareDatetime
    duration_ms: Annotated[int, Field(ge=0)] | None = None


class FinalValue(StrictModel):
    value: FieldValue
    """As written / as confirmed."""
    normalized: FieldValue
    """After the field's normalizers (what is exported and compared to ground truth)."""
    produced_by: Actor
    at: AwareDatetime
    mark: Literal["illegible", "empty"] | None = None
    """Set when the field was marked rather than keyed; ``value`` is then None."""


class FieldResult(StrictModel):
    name: FieldName
    state: FieldState
    location: FieldLocation | None = None
    confidence: Probability | None = None
    """Calibrated field-level confidence used for routing."""
    candidates: tuple[ValueCandidate, ...] = ()
    """Top-k, highest confidence first."""
    chars: tuple[CharDetail, ...] = ()
    validations: tuple[ValidationOutcome, ...] = ()
    routing: RoutingDecision | None = None
    reviews: tuple[ReviewAction, ...] = ()
    final: FinalValue | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        confidences = [c.confidence for c in self.candidates]
        if confidences != sorted(confidences, reverse=True):
            raise ValueError("candidates must be ordered by confidence, highest first")
        if (self.state is FieldState.FINAL) != (self.final is not None):
            raise ValueError("a final value is required in state 'final' and only there")
        if self.state is FieldState.AUTO_ACCEPTED and not self.candidates:
            raise ValueError("auto-accepted fields need a machine candidate")
        return self


class Classification(StrictModel):
    form_id: Slug
    form_version: SemVer
    confidence: Probability
    method: Literal["qr_code", "anchors", "classifier", "human", "template"]
    """``template``: thumbnail template matching (ADR 0025)."""


class Alignment(StrictModel):
    quality: Probability
    """Agreement of the registration; 1.0 for a person's four-corner alignment."""
    homography: tuple[float, float, float, float, float, float, float, float, float]
    """Row-major 3x3 matrix mapping template millimetres to page-image pixels."""
    method: Literal["corner_marks", "direct", "manual"] | None = None
    """How the page was aligned (ADR 0024, 0040)."""


class ImageQuality(StrictModel):
    dpi_x: Annotated[int, Field(ge=1, le=10_000)]
    dpi_y: Annotated[int, Field(ge=1, le=10_000)]
    skew_degrees: Annotated[float, Field(ge=-90.0, le=90.0)]
    blur_score: Annotated[float, Field(ge=0.0)] | None = None
    is_blank: bool = False


class PageResult(StrictModel):
    page_id: PageId
    source_index: Annotated[int, Field(ge=0)]
    """0-based position of the page in the uploaded file."""
    role: Literal["form_page", "attachment", "blank", "unknown"]
    form_page: Annotated[int, Field(ge=1)] | None = None
    """Page number in the Form Definition, for role 'form_page'."""
    image_key: Annotated[str, Field(min_length=1, max_length=512)]
    """ObjectKey of the stored page image (tenant-relative)."""
    image_sha256: Sha256Hex
    width_px: Annotated[int, Field(ge=1, le=100_000)]
    height_px: Annotated[int, Field(ge=1, le=100_000)]
    quality: ImageQuality | None = None
    alignment: Alignment | None = None
    upload_id: UploadId | None = None
    """The file the page came from."""

    @model_validator(mode="after")
    def _form_page_iff_role(self) -> Self:
        if (self.role == "form_page") != (self.form_page is not None):
            raise ValueError("form_page is set exactly for pages with role 'form_page'")
        return self


class StateChange(StrictModel):
    from_state: DocumentState | None
    to_state: DocumentState
    at: AwareDatetime
    actor: Actor | None = None
    reason: Slug | None = None


class StageRun(StrictModel):
    stage: Slug
    component: ComponentRef
    started_at: AwareDatetime
    finished_at: AwareDatetime

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.finished_at < self.started_at:
            raise ValueError("stage finished before it started")
        return self


class Provenance(StrictModel):
    """How the document's files arrived (ADR 0038, 0039)."""

    channel: Literal["upload", "api", "watched_folder"]
    source_id: SourceId | None = None
    """The watched-folder source, for channel ``watched_folder``."""


class ExportRef(StrictModel):
    """A delivery of this document made before this result was built (ADR 0032)."""

    delivery_id: DeliveryId
    destination_id: DestinationId
    delivered_at: AwareDatetime
    payload_sha256: Sha256Hex
    """SHA-256 of the bytes delivered: the receipt."""


class DocumentResult(StrictModel):
    schema_version: SchemaVersion
    document_id: DocumentId
    tenant_id: TenantId
    batch_id: BatchId | None = None
    state: DocumentState
    state_reason: Slug | None = None
    """Required for 'rejected' and 'failed'."""
    history: Annotated[tuple[StateChange, ...], Field(min_length=1)]
    classification: Classification | None = None
    pages: tuple[PageResult, ...] = ()
    fields: tuple[FieldResult, ...] = ()
    stages: tuple[StageRun, ...] = ()
    warnings: tuple[Slug, ...] = ()
    """Cross-field rules that failed at verification (warnings, not errors; ADR 0030)."""
    provenance: Provenance | None = None
    exports: tuple[ExportRef, ...] = ()
    """Deliveries already made, oldest first. A delivery's own payload never lists itself."""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        needs_reason = self.state in {DocumentState.REJECTED, DocumentState.FAILED}
        if needs_reason and self.state_reason is None:
            raise ValueError("rejected and failed documents need a state_reason")
        previous: DocumentState | None = None
        for change in self.history:
            if change.from_state != previous:
                raise ValueError("history is not a continuous chain of states")
            check_document_transition(change.from_state, change.to_state)
            previous = change.to_state
        if previous != self.state:
            raise ValueError("history must end in the current state")
        times = [c.at for c in self.history]
        if times != sorted(times):
            raise ValueError("history must be in time order")
        page_ids = [p.page_id for p in self.pages]
        if len(set(page_ids)) != len(page_ids):
            raise ValueError("duplicate page ids")
        names = [f.name for f in self.fields]
        if len(set(names)) != len(names):
            raise ValueError("duplicate field names")
        if self.state in {DocumentState.VERIFIED, DocumentState.EXPORTED} and any(
            f.state is not FieldState.FINAL for f in self.fields
        ):
            raise ValueError("verified and exported documents need every field in state 'final'")
        known_pages = set(page_ids)
        for f in self.fields:
            if f.location is not None and f.location.page_id not in known_pages:
                raise ValueError(f"field {f.name!r} points to an unknown page")
        return self
