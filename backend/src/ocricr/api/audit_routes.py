"""Auditor routes (Phase 1 plan §5.13; ADR 0028)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ocricr.api.security import Principal, requires
from ocricr.core.audit import ActorKind, AuditEvent, AuditLog, AuditType, Outcome, verify
from ocricr.core.permissions import Permission
from ocricr.core.tenancy import tenant_scope

router = APIRouter(prefix="/audit", tags=["audit"])


class ChainCheck(BaseModel):
    ok: bool
    events: int
    head_seq: int
    head_hash: str
    """Compare with the latest ``audit.anchor`` record for this tenant in the SIEM."""
    problem: str | None
    """``hash_mismatch``, ``sequence_gap`` or ``head_mismatch``."""
    at_seq: int | None


@router.get("/verify")
def verify_chain(
    request: Request, principal: Annotated[Principal, requires(Permission.AUDIT_READ)]
) -> ChainCheck:
    """Recompute this tenant's audit chain. The check itself is audited."""
    result = verify(request.app.state.engine, principal.tenant)
    audit: AuditLog = request.app.state.audit
    with tenant_scope(principal.tenant):
        audit.record(
            request.app.state.engine,
            principal.tenant,
            AuditEvent(
                AuditType.AUDIT_VERIFIED,
                ActorKind.USER,
                outcome=Outcome.SUCCESS if result.ok else Outcome.FAILURE,
                actor=principal.subject,
                reason=result.problem,
            ),
        )
    return ChainCheck(
        ok=result.ok,
        events=result.events,
        head_seq=result.head_seq,
        head_hash=result.head_hash,
        problem=result.problem,
        at_seq=result.at_seq,
    )
