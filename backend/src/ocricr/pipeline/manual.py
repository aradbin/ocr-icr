"""What supervisors do by hand in the pipeline (Phase 1 plan §5.6, §5.7, §5.14; ADR 0040).

- **Classify** a page waiting for classification: page N of a published form, an attachment,
  blank, or rejected. The upload is then assembled once nothing else is waiting.
- **Align** a form page by its four corners: for a page registration couldn't align, or again after
  an operator reported a wrong crop. The page's crops are dropped and, once every form page of the
  document is registered, the document goes back to ``classified`` and is cropped again.
- **Retry** a failed document from the state it failed in, where that state has a stage to rerun.

The caller (``review.Supervision``) checks permissions, validates forms against the registry, and
audits; these functions check states and run in the caller's tenant transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import numpy as np
from numpy.typing import NDArray
from sqlalchemy import Connection, delete, select, update

from ocricr.core.ids import DocumentId, PageId, TenantId
from ocricr.core.queue import JobSpec
from ocricr.core.safe import SafeStr
from ocricr.core.schemas.lifecycle import DocumentState
from ocricr.pipeline.card_values import forget_cards
from ocricr.pipeline.documents import DocumentLifecycle, TransactionalQueue
from ocricr.pipeline.pages import (
    PageNotFoundError,
    PageRegistry,
    PageStatus,
    PageView,
    homography_tag,
)
from ocricr.pipeline.registration import AlignMethod
from ocricr.pipeline.stages import (
    CROP_JOB,
    REGISTER_JOB,
    assemble_if_ready,
    export_job,
    review_job,
)
from ocricr.pipeline.tables import pipeline_document_events, pipeline_field_crops, pipeline_pages

ACTOR: Final = SafeStr("supervisor")
MIN_AREA: Final = 0.2
"""The four corners must enclose at least this share of the scan."""
MARGIN: Final = 0.02
"""Corners may lie this far (share of the size) outside the scan: paper edges at the border."""


class ManualError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status, self.code = status, code


class PageKind(StrEnum):
    FORM_PAGE = "form_page"
    ATTACHMENT = "attachment"
    BLANK = "blank"
    REJECT = "reject"


@dataclass(frozen=True, slots=True)
class Classification:
    kind: PageKind
    form: tuple[str, str, int] | None = None
    """(form ID, version, page number), for a form page; validated by the caller."""


# ---------------------------------------------------------------- classification


def classify_page(
    conn: Connection,
    queue: TransactionalQueue,
    pages: PageRegistry,
    tenant: TenantId,
    page_id: PageId,
    choice: Classification,
) -> bool:
    """Settle a page waiting for classification; returns whether its upload's assembly is queued."""
    page = _page(conn, pages, page_id)
    if (choice.kind is PageKind.FORM_PAGE) != (choice.form is not None):
        raise ManualError(422, "form_required" if choice.form is None else "form_unexpected")
    pages.lock_upload(conn, page.record.upload_id)
    values: dict[str, object] = {
        "reason": None,
        "identify_method": "manual",
        "identify_score": None,
    }
    if choice.kind is PageKind.FORM_PAGE:
        assert choice.form is not None  # noqa: S101 - checked above
        form_id, version, number = choice.form
        values |= {
            "status": PageStatus.IDENTIFIED.value,
            "form_id": form_id,
            "form_version": version,
            "form_page": number,
        }
    elif choice.kind is PageKind.ATTACHMENT:
        values["status"] = PageStatus.UNIDENTIFIED.value  # assembly attaches it to its document
    elif choice.kind is PageKind.BLANK:
        values["status"] = PageStatus.BLANK.value
    else:
        values |= {"status": PageStatus.REJECTED.value, "reason": "rejected_by_supervisor"}
    changed = conn.execute(
        update(pipeline_pages)
        .where(
            pipeline_pages.c.id == page_id,
            pipeline_pages.c.status == PageStatus.NEEDS_CLASSIFICATION.value,
        )
        .values(values)
    ).rowcount
    if not changed:
        raise ManualError(409, "page_not_waiting")
    return assemble_if_ready(conn, queue, tenant, page.record.upload_id)


# ---------------------------------------------------------------- alignment


def corner_homography(
    corners_px: list[tuple[float, float]], page_mm: tuple[float, float], scan_px: tuple[int, int]
) -> NDArray[np.float64]:
    """The homography from the template page (mm) to the scan (px), given where the form's four
    corners are on the scan: top-left, top-right, bottom-right, bottom-left. Refuses corners
    that are out of the scan, not convex and clockwise, or enclose too little of it."""
    if len(corners_px) != 4:
        raise ManualError(422, "four_corners_required")
    width, height = scan_px
    points = np.asarray(corners_px, dtype=np.float64)
    if not np.all(np.isfinite(points)):
        raise ManualError(422, "corners_invalid")
    low, high = -MARGIN * np.array([width, height]), (1 + MARGIN) * np.array([width, height])
    if np.any(points < low) or np.any(points > high):
        raise ManualError(422, "corners_outside_scan")
    edges = np.roll(points, -1, axis=0) - points
    turns = (
        edges[:, 0] * np.roll(edges, -1, axis=0)[:, 1]
        - edges[:, 1] * np.roll(edges, -1, axis=0)[:, 0]
    )
    if not np.all(turns > 0):  # y points down: clockwise on screen is a positive turn
        raise ManualError(422, "corners_not_clockwise")
    area = 0.5 * abs(
        float(
            np.dot(points[:, 0], np.roll(points[:, 1], -1))
            - np.dot(points[:, 1], np.roll(points[:, 0], -1))
        )
    )
    if area < MIN_AREA * width * height:
        raise ManualError(422, "corners_too_close")
    w_mm, h_mm = page_mm
    source = [(0.0, 0.0), (w_mm, 0.0), (w_mm, h_mm), (0.0, h_mm)]
    rows, rhs = [], []
    for (x, y), (u, v) in zip(source, points.tolist(), strict=True):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        rhs.append(u)
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        rhs.append(v)
    solved = np.linalg.solve(np.asarray(rows), np.asarray(rhs))
    return np.append(solved, 1.0).reshape(3, 3)


def align_page(
    conn: Connection,
    queue: TransactionalQueue,
    lifecycle: DocumentLifecycle,
    pages: PageRegistry,
    tenant: TenantId,
    page_id: PageId,
    homography: NDArray[np.float64],
) -> bool:
    """Register a form page by hand; returns whether the document is being cropped again."""
    page = _page(conn, pages, page_id)
    if page.document_id is None or page.role != "form_page":
        raise ManualError(409, "page_not_alignable")
    if page.status not in (PageStatus.ALIGNMENT_FAILED, PageStatus.REGISTERED):
        raise ManualError(409, "page_not_alignable")
    document_id = page.document_id
    if lifecycle.get(conn, document_id).state is not DocumentState.IN_REVIEW:
        raise ManualError(409, "document_not_waiting")
    conn.execute(
        update(pipeline_pages)
        .where(pipeline_pages.c.id == page_id)
        .values(
            status=PageStatus.REGISTERED.value,
            reason=None,
            homography=[float(v) for v in homography.ravel()],
            alignment_method=AlignMethod.MANUAL.value,
            alignment_agreement=None,
            alignment_residual_mm=None,
        )
    )
    conn.execute(
        delete(pipeline_field_crops).where(
            pipeline_field_crops.c.document_id == document_id,
            pipeline_field_crops.c.page_id == page_id,
        )
    )
    forget_cards(conn, document_id)  # matched again with the fields' new readings
    statuses = [
        PageStatus(s)
        for s in conn.execute(
            select(pipeline_pages.c.status).where(
                pipeline_pages.c.document_id == document_id, pipeline_pages.c.role == "form_page"
            )
        ).scalars()
    ]
    if not all(s is PageStatus.REGISTERED for s in statuses):
        return False  # another form page still needs aligning
    lifecycle.transition(
        conn,
        document_id,
        DocumentState.CLASSIFIED,
        actor=ACTOR,
        next_jobs=[
            JobSpec(
                CROP_JOB,
                tenant,
                f"{CROP_JOB}:{document_id}:manual:{homography_tag(homography.ravel().tolist())}",
                {"document_id": document_id},
            )
        ],
    )
    return True


# ---------------------------------------------------------------- retries


def retry_document(
    conn: Connection,
    queue: TransactionalQueue,
    lifecycle: DocumentLifecycle,
    pages: PageRegistry,
    tenant: TenantId,
    document_id: DocumentId,
) -> DocumentState:
    """Resume a failed document where it failed: ``classified`` reruns registration of its form
    pages that aren't registered (or cropping, if all are); ``extracted`` reruns review routing.
    Returns the state it resumed in."""
    if lifecycle.get(conn, document_id).state is not DocumentState.FAILED:
        raise ManualError(409, "document_not_failed")
    e = pipeline_document_events
    failure = conn.execute(
        select(e.c.id, e.c.from_state)
        .where(e.c.document_id == document_id, e.c.to_state == DocumentState.FAILED.value)
        .order_by(e.c.id.desc())
        .limit(1)
    ).one_or_none()
    resume = None if failure is None else DocumentState(failure.from_state)
    # Jobs are idempotent by key: a retry needs keys of its own, one set per failure.
    suffix = f"retry:{failure.id}" if failure is not None else "retry"
    jobs: list[JobSpec] = []
    if resume is DocumentState.CLASSIFIED:
        form_pages = [p for p in pages.for_document(conn, document_id) if p.role == "form_page"]
        stuck = [p for p in form_pages if p.status is not PageStatus.REGISTERED]
        for page in stuck:
            conn.execute(
                update(pipeline_pages)
                .where(pipeline_pages.c.id == page.page_id)
                .values(status=PageStatus.IDENTIFIED.value, reason=None)
            )
            jobs.append(
                JobSpec(
                    REGISTER_JOB,
                    tenant,
                    f"{REGISTER_JOB}:{page.page_id}:{suffix}",
                    {"page_id": page.page_id},
                )
            )
        if not stuck:
            jobs.append(
                JobSpec(
                    CROP_JOB,
                    tenant,
                    f"{CROP_JOB}:{document_id}:{suffix}",
                    {"document_id": document_id},
                )
            )
    elif resume is DocumentState.EXTRACTED:
        jobs.append(review_job(tenant, document_id, suffix.replace(":", "-")))
    elif resume is DocumentState.VERIFIED:
        jobs.append(export_job(tenant, document_id, suffix.replace(":", "-")))
    else:
        raise ManualError(409, "retry_not_available")
    lifecycle.transition(conn, document_id, resume, actor=ACTOR, next_jobs=jobs)
    return resume


def _page(conn: Connection, pages: PageRegistry, page_id: PageId) -> PageView:
    try:
        return pages.get(conn, page_id)
    except PageNotFoundError:
        raise ManualError(404, "not_found") from None
