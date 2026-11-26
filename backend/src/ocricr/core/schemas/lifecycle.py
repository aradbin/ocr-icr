"""Document and field lifecycles (BUILD_PLAN §2.5). Transitions are data, checked in one place."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final


class DocumentState(StrEnum):
    RECEIVED = "received"
    PREPROCESSED = "preprocessed"
    CLASSIFIED = "classified"
    EXTRACTED = "extracted"
    IN_REVIEW = "in_review"
    VERIFIED = "verified"
    EXPORTED = "exported"
    REJECTED = "rejected"
    """Unreadable or unsupported, with a reason. Terminal."""
    FAILED = "failed"
    """System error. Retryable: resumes at a processing state."""


class FieldState(StrEnum):
    EXTRACTED = "extracted"
    AUTO_ACCEPTED = "auto_accepted"
    NEEDS_REVIEW = "needs_review"
    REVIEWED = "reviewed"
    DOUBLE_REVIEWED = "double_reviewed"
    FINAL = "final"


class InvalidTransitionError(ValueError):
    pass


_D = DocumentState
DOCUMENT_TRANSITIONS: Final[Mapping[DocumentState, frozenset[DocumentState]]] = {
    _D.RECEIVED: frozenset({_D.PREPROCESSED, _D.REJECTED, _D.FAILED}),
    # Unknown form types go straight to human classification.
    _D.PREPROCESSED: frozenset({_D.CLASSIFIED, _D.IN_REVIEW, _D.REJECTED, _D.FAILED}),
    # CLASSIFIED -> IN_REVIEW: a page failed registration; a supervisor aligns it (ADR 0024).
    _D.CLASSIFIED: frozenset({_D.EXTRACTED, _D.IN_REVIEW, _D.REJECTED, _D.FAILED}),
    # EXTRACTED -> VERIFIED is straight-through processing (no human touch).
    _D.EXTRACTED: frozenset({_D.IN_REVIEW, _D.VERIFIED, _D.FAILED}),
    _D.IN_REVIEW: frozenset({_D.CLASSIFIED, _D.VERIFIED, _D.REJECTED, _D.FAILED}),
    _D.VERIFIED: frozenset({_D.EXPORTED, _D.FAILED}),
    _D.EXPORTED: frozenset(),
    _D.REJECTED: frozenset(),
    _D.FAILED: frozenset({_D.RECEIVED, _D.PREPROCESSED, _D.CLASSIFIED, _D.EXTRACTED, _D.VERIFIED}),
}
DOCUMENT_INITIAL: Final = frozenset({_D.RECEIVED})

_F = FieldState
FIELD_TRANSITIONS: Final[Mapping[FieldState, frozenset[FieldState]]] = {
    _F.EXTRACTED: frozenset({_F.AUTO_ACCEPTED, _F.NEEDS_REVIEW}),
    # AUTO_ACCEPTED -> NEEDS_REVIEW: picked for QA sampling or failed a cross-field check.
    _F.AUTO_ACCEPTED: frozenset({_F.FINAL, _F.NEEDS_REVIEW}),
    _F.NEEDS_REVIEW: frozenset({_F.REVIEWED}),
    # REVIEWED -> NEEDS_REVIEW: second reviewer disagreed; goes to a senior verifier.
    _F.REVIEWED: frozenset({_F.DOUBLE_REVIEWED, _F.FINAL, _F.NEEDS_REVIEW}),
    _F.DOUBLE_REVIEWED: frozenset({_F.FINAL}),
    _F.FINAL: frozenset(),
}
# Phase 1 runs without recognition: fields start directly in NEEDS_REVIEW.
FIELD_INITIAL: Final = frozenset({_F.EXTRACTED, _F.NEEDS_REVIEW})


def check_document_transition(old: DocumentState | None, new: DocumentState) -> None:
    allowed = DOCUMENT_INITIAL if old is None else DOCUMENT_TRANSITIONS[old]
    if new not in allowed:
        raise InvalidTransitionError(f"document cannot move from {old} to {new}")


def check_field_transition(old: FieldState | None, new: FieldState) -> None:
    allowed = FIELD_INITIAL if old is None else FIELD_TRANSITIONS[old]
    if new not in allowed:
        raise InvalidTransitionError(f"field cannot move from {old} to {new}")
