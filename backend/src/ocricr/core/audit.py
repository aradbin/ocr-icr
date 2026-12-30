"""The audit log: append-only, hash-chained per tenant (Phase 1 plan §5.13; ADR 0028).

Each event stores ``hash = SHA-256(previous hash || canonical JSON of the event)`` and a sequence
number; the first event of a tenant chains from 32 zero bytes. ``append`` runs inside the caller's
transaction, so an action and its audit record commit or fail together. It locks the tenant's
chain head, so concurrent appends form one chain.

Events hold **no field values**: what happened, to which objects (typed IDs), by whom, with what
outcome and reason code, from which request. ``anchor_all`` writes each chain head to the log stream
(which banks forward to their SIEM); ``verify`` recomputes a chain and compares it with its head
and with anchors, so a truncated or rewritten chain is detected.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from ipaddress import ip_address
from typing import Any, Final

from sqlalchemy import Connection, Engine, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ocricr.core.clock import Clock
from ocricr.core.db import system_transaction, tenant_transaction
from ocricr.core.ids import EntityId, TenantId
from ocricr.core.log import current_request_id, get_logger
from ocricr.core.safe import Count, Digest
from ocricr.core.tables import core_audit_chain_heads, core_audit_events, core_tenants
from ocricr.core.tenancy import require_tenant, tenant_scope

log = get_logger(__name__)

GENESIS: Final = bytes(32)
CANONICAL_VERSION: Final = 1


class AuditType(StrEnum):
    """Event types (plan §5.13). New ones are added here, never built from input."""

    LOGIN = "auth.login"
    LOGIN_FAILED = "auth.login_failed"
    LOGOUT = "auth.logout"
    REAUTHENTICATED = "auth.reauthenticated"
    SESSION_EXPIRED = "auth.session_expired"
    SESSIONS_REVOKED = "auth.sessions_revoked"
    """Sessions ended by their user (the others), by a supervisor or system admin, or by
    ``ocricr-admin`` (ASVS V7.4, internal review finding 3)."""
    ROLES_BOOTSTRAPPED = "admin.roles_bootstrapped"
    TENANT_CREATED = "admin.tenant_created"
    """The first event of a tenant's chain (``ocricr-admin tenants create``)."""
    CHANGE_PROPOSED = "change.proposed"
    CHANGE_APPROVED = "change.approved"
    """The change was applied in the same transaction."""
    CHANGE_REJECTED = "change.rejected"
    CHANGE_WITHDRAWN = "change.withdrawn"
    UPLOAD_RECEIVED = "intake.upload_received"
    BATCH_SUBMITTED = "intake.batch_submitted"
    API_CLIENT_PICKED_UP = "admin.api_client_picked_up"
    """The new credential of an approved API client was shown, once, to the maker."""
    CHANGE_STALE = "change.stale"
    """Approval refused: what the request was based on changed meanwhile."""
    AUDIT_VERIFIED = "audit.verified"
    CROP_VIEWED = "review.crop_viewed"
    """A field crop was shown to the holder of a review task (content view)."""
    VALUES_VIEWED = "review.values_viewed"
    """An adjudicator was shown the two keyed values of a field (content view)."""
    FIELD_KEYED = "review.field_keyed"
    FIELD_ADJUDICATED = "review.field_adjudicated"
    FIELD_CORRECTED = "review.field_corrected"
    """An operator replaced their own key within the undo window."""
    DOCUMENT_VIEWED = "review.document_viewed"
    """A document's fields were shown (masked by class) in document mode (content view)."""
    VALUE_REVEALED = "review.value_revealed"
    """A masked value was shown in full on request (content view)."""
    DOCUMENT_FLAGGED = "review.document_flagged"
    """Sent to the supervisor exception queue (wrong crop, required field marked)."""
    EXCEPTION_DECIDED = "supervision.exception_decided"
    """A supervisor re-keyed, accepted or rejected a document in an exception queue."""
    TASK_RELEASED = "supervision.task_released"
    PRIORITY_CHANGED = "supervision.priority_changed"
    PAGE_VIEWED = "supervision.page_viewed"
    """A whole page image was shown to a supervisor (content view)."""
    PAGE_CLASSIFIED = "supervision.page_classified"
    PAGE_ALIGNED = "supervision.page_aligned"
    DOCUMENT_RETRIED = "supervision.document_retried"
    EXPORT_DELIVERED = "export.delivered"
    """A document left for a destination; the receipt holds the payload's SHA-256 (ADR 0032)."""
    EXPORT_DELIVERY_FAILED = "export.delivery_failed"
    """A delivery attempt failed, with a constant reason code."""
    DOCUMENT_DOWNLOADED = "export.document_downloaded"
    """A supervisor downloaded one finished form with its values; the reason is the format
    (content view, ADR 0049)."""
    WEBHOOK_SECRET_PICKED_UP = "admin.webhook_secret_picked_up"  # noqa: S105 - an event name
    """A webhook destination's new signing secret was shown, once, to the maker."""


class ActorKind(StrEnum):
    USER = "user"
    API_CLIENT = "api_client"
    SYSTEM = "system"
    ANONYMOUS = "anonymous"


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


@dataclass(frozen=True, slots=True)
class AuditEvent:
    type: AuditType
    actor_kind: ActorKind
    outcome: Outcome = Outcome.SUCCESS
    actor: EntityId | str | None = None
    """A typed ID for users and clients; a component name for the system."""
    targets: Mapping[str, EntityId] = field(default_factory=dict)
    reason: str | None = None
    """A constant reason code (e.g. ``mfa_missing``), never free text."""


_client_ip: ContextVar[str | None] = ContextVar("ocricr_client_ip", default=None)


@contextmanager
def client_scope(address: str | None) -> Iterator[None]:
    """Set by the API per request: the client address recorded with audit events (never logged)."""
    valid = None
    if address is not None:
        try:
            valid = str(ip_address(address))
        except ValueError:
            valid = None
    token = _client_ip.set(valid)
    try:
        yield
    finally:
        _client_ip.reset(token)


def canonical(row: Mapping[str, Any]) -> bytes:
    """The bytes an event's hash covers. Never change it without a new ``CANONICAL_VERSION``."""
    at = row["at"]
    if not isinstance(at, datetime) or at.tzinfo is None:
        raise TypeError("audit times are timezone-aware datetimes")
    data = {
        "v": CANONICAL_VERSION,
        "tenant": str(row["tenant_id"]),
        "seq": row["seq"],
        "at": at.astimezone(UTC).isoformat(timespec="microseconds"),
        "type": row["event_type"],
        "actor_kind": row["actor_kind"],
        "actor": row["actor"],
        "targets": row["targets"],
        "outcome": row["outcome"],
        "reason": row["reason"],
        "request_id": row["request_id"],
        "client_ip": row["client_ip"],
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def chain(previous: bytes, row: Mapping[str, Any]) -> bytes:
    return hashlib.sha256(previous + canonical(row)).digest()


class AuditLog:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def append(self, conn: Connection, event: AuditEvent) -> int:
        """Append within the caller's tenant transaction; returns the sequence number."""
        tenant = require_tenant()
        conn.execute(
            pg_insert(core_audit_chain_heads)
            .values(tenant_id=tenant, seq=0, hash=GENESIS, updated_at=self.clock.now())
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )
        head = conn.execute(
            select(core_audit_chain_heads.c.seq, core_audit_chain_heads.c.hash)
            .where(core_audit_chain_heads.c.tenant_id == tenant)
            .with_for_update()
        ).one()
        now = self.clock.now()
        row: dict[str, object] = {
            "tenant_id": tenant,
            "seq": head.seq + 1,
            "at": now,
            "event_type": event.type.value,
            "actor_kind": event.actor_kind.value,
            "actor": None if event.actor is None else str(event.actor),
            "targets": {k: str(v) for k, v in sorted(event.targets.items())},
            "outcome": event.outcome.value,
            "reason": event.reason,
            "request_id": current_request_id(),
            "client_ip": _client_ip.get(),
        }
        digest = chain(head.hash, row)
        conn.execute(core_audit_events.insert().values(**row, hash=digest))
        conn.execute(
            update(core_audit_chain_heads)
            .where(core_audit_chain_heads.c.tenant_id == tenant)
            .values(seq=head.seq + 1, hash=digest, updated_at=now)
        )
        appended: int = head.seq + 1
        return appended

    def record(self, engine: Engine, tenant: TenantId, event: AuditEvent) -> int:
        """Append in a transaction of its own (when there is no action to share one with)."""
        with tenant_scope(tenant), tenant_transaction(engine) as conn:
            seq: int = self.append(conn, event)
        return seq


@dataclass(frozen=True, slots=True)
class Verification:
    tenant: TenantId
    events: int
    head_seq: int
    head_hash: str
    ok: bool
    problem: str | None = None
    """``hash_mismatch``, ``sequence_gap``, ``head_mismatch`` or ``anchor_mismatch``."""
    at_seq: int | None = None


def verify(
    engine: Engine, tenant: TenantId, anchors: Mapping[int, str] | None = None, batch: int = 5_000
) -> Verification:
    """Recompute the tenant's chain and compare it with its head and with ``anchors``
    (sequence number -> hex hash, from the log stream)."""
    anchors = dict(anchors or {})
    previous, expected_seq = GENESIS, 1
    with tenant_scope(tenant), tenant_transaction(engine) as conn:
        head = conn.execute(
            select(core_audit_chain_heads.c.seq, core_audit_chain_heads.c.hash).where(
                core_audit_chain_heads.c.tenant_id == tenant
            )
        ).one_or_none()
        result = conn.execution_options(yield_per=batch).execute(
            select(core_audit_events).order_by(core_audit_events.c.seq)
        )
        for row in result.mappings():
            if row["seq"] != expected_seq:
                return _failed(tenant, expected_seq - 1, previous, "sequence_gap", expected_seq)
            digest = chain(previous, dict(row))
            if not hmac.compare_digest(digest, row["hash"]):
                return _failed(tenant, expected_seq - 1, previous, "hash_mismatch", row["seq"])
            anchored = anchors.pop(row["seq"], None)
            if anchored is not None and anchored != digest.hex():
                return _failed(tenant, row["seq"], digest, "anchor_mismatch", row["seq"])
            previous, expected_seq = digest, expected_seq + 1
    count = expected_seq - 1
    head_seq, head_hash = (0, GENESIS) if head is None else (head.seq, head.hash)
    if head_seq != count or not hmac.compare_digest(head_hash, previous):
        return _failed(tenant, count, previous, "head_mismatch", count)
    if anchors:  # anchored events that no longer exist: the chain was truncated
        return _failed(tenant, count, previous, "anchor_mismatch", min(anchors))
    return Verification(tenant, count, count, previous.hex(), True)


def _failed(tenant: TenantId, seq: int, digest: bytes, problem: str, at: int) -> Verification:
    return Verification(tenant, seq, seq, digest.hex(), False, problem, at)


def anchor_all(engine: Engine) -> int:
    """Write every tenant's chain head to the log stream; returns how many were anchored."""
    with system_transaction(engine) as conn:
        tenants = list(conn.execute(select(core_tenants.c.id)).scalars())
    anchored = 0
    for tenant in tenants:
        with tenant_scope(tenant), tenant_transaction(engine) as conn:
            head = conn.execute(
                select(core_audit_chain_heads.c.seq, core_audit_chain_heads.c.hash).where(
                    core_audit_chain_heads.c.tenant_id == tenant
                )
            ).one_or_none()
        if head is None:
            continue
        log.info("audit.anchor", tenant=tenant, seq=Count(head.seq), hash=Digest(head.hash.hex()))
        anchored += 1
    return anchored
