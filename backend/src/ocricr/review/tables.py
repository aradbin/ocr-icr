"""Tables owned by ``ocricr.review`` (ADR 0020 conventions; Phase 1 plan §7; ADR 0030).

Keyed values are personal data: every value column is sealed with ``ValueCipher`` (ADR 0021),
bound to its row and column.
"""

from __future__ import annotations

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Identity,
    Index,
    Integer,
    LargeBinary,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    text,
)

from ocricr.core.db import TypedId, metadata
from ocricr.core.ids import DocumentId, TaskId, TenantId, UserId

_FIELD_STATES = "'needs_review', 'reviewed', 'double_reviewed', 'final'"

review_documents = Table(
    "review_documents",
    metadata,
    Column("document_id", TypedId(DocumentId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("form_id", String(64), nullable=False),
    Column("form_version", String(32), nullable=False),
    Column("status", String(16), nullable=False),
    Column("reason", String(64)),
    Column("warnings", ARRAY(String(64)), nullable=False, server_default="{}"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("status IN ('in_review', 'exception', 'done', 'rejected')", name="status"),
    CheckConstraint("(status IN ('exception', 'rejected')) = (reason IS NOT NULL)", name="reason"),
    Index("ix_review_documents_status", "tenant_id", "status", "updated_at"),
    comment=(
        "A document under review: in_review, done, or in the supervisor exception queue with a "
        "reason; failed cross-field rules as warnings (ADR 0030)."
    ),
)

review_fields = Table(
    "review_fields",
    metadata,
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("field_name", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("keys_needed", SmallInteger, nullable=False),
    Column("qa_sample", Boolean, nullable=False),
    Column("round", SmallInteger, nullable=False, server_default="1"),  # re-keyed: 2, 3, ...
    Column("final_written", LargeBinary),
    Column("final_normalized", LargeBinary),
    Column("final_mark", String(16)),
    Column("proposal", String(16)),  # was the machine's reading right? null: it read no value
    Column("produced_by", String(64)),
    Column("warnings", ARRAY(String(64)), nullable=False, server_default="{}"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("document_id", "field_name"),
    CheckConstraint(f"state IN ({_FIELD_STATES})", name="state"),
    CheckConstraint("keys_needed IN (1, 2)", name="keys_needed"),
    CheckConstraint("final_mark IN ('illegible', 'empty')", name="final_mark"),
    CheckConstraint("proposal IN ('right', 'wrong')", name="proposal"),
    CheckConstraint(
        "(state = 'final') = (produced_by IS NOT NULL)"
        " AND (state <> 'final' OR (final_mark IS NULL) = (final_written IS NOT NULL))",
        name="final",
    ),
    comment="Each field's review state and final value (sealed), with who produced it (ADR 0030).",
)

review_tasks = Table(
    "review_tasks",
    metadata,
    Column("id", TypedId(TaskId), primary_key=True),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("field_name", String(64), nullable=False),
    Column("field_type", String(16), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("slot", SmallInteger, nullable=False),
    Column("round", SmallInteger, nullable=False, server_default="1"),
    Column("state", String(16), nullable=False),
    Column("priority", SmallInteger, nullable=False, server_default="0"),
    Column("holder", TypedId(UserId)),
    Column("leased_at", DateTime(timezone=True)),
    Column("served_at", DateTime(timezone=True)),  # crop first shown to the holder
    Column("lease_expires_at", DateTime(timezone=True)),
    Column("skipped_by", ARRAY(Uuid()), nullable=False, server_default="{}"),
    Column("done_by", TypedId(UserId)),
    Column("done_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("document_id", "field_name", "round", "kind", "slot"),
    CheckConstraint("kind IN ('key', 'adjudicate')", name="kind"),
    CheckConstraint("(kind = 'key') = (slot IN (1, 2))", name="slot"),
    CheckConstraint("state IN ('open', 'leased', 'done', 'cancelled')", name="state"),
    CheckConstraint(
        "(state = 'leased') = (holder IS NOT NULL AND lease_expires_at IS NOT NULL)",
        name="lease",
    ),
    CheckConstraint(
        "(state = 'done') = (done_by IS NOT NULL AND done_at IS NOT NULL)", name="done"
    ),
    Index(
        "ix_review_tasks_claimable",
        "tenant_id",
        "kind",
        text("priority DESC"),
        "created_at",
        "document_id",
        "slot",
        postgresql_where=text("state IN ('open', 'leased')"),
    ),
    Index("ix_review_tasks_holder", "holder", postgresql_where=text("state = 'leased'")),
    Index("ix_review_tasks_document", "document_id"),
    comment=(
        "Review work: one key task per blind slot, and an adjudication task on a mismatch; "
        "leased to one person at a time (ADR 0030)."
    ),
)

review_actions = Table(
    "review_actions",
    metadata,
    Column("id", BigInteger, Identity(always=True), nullable=False),
    Column("tenant_id", TypedId(TenantId), nullable=False),
    Column("task_id", TypedId(TaskId), nullable=False),
    Column("document_id", TypedId(DocumentId), nullable=False),
    Column("field_name", String(64), nullable=False),
    Column("actor", TypedId(UserId), nullable=False),
    Column("action", String(16), nullable=False),
    Column("written", LargeBinary),
    Column("normalized", LargeBinary),
    Column("mark", String(16)),
    Column("warnings_confirmed", ARRAY(String(64)), nullable=False, server_default="{}"),
    Column("duration_ms", Integer),
    Column("proposal", String(16)),  # what the person did with the reading; null: none shown
    Column("served_at", DateTime(timezone=True)),
    Column("at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("id", "at"),
    CheckConstraint(
        "action IN ('key', 'mark', 'adjudicate', 'skip', 'wrong_crop', 'correct')", name="action"
    ),
    CheckConstraint("mark IN ('illegible', 'empty')", name="mark"),
    CheckConstraint("duration_ms >= 0", name="duration"),
    CheckConstraint("proposal IN ('confirmed', 'corrected')", name="proposal"),
    Index("ix_review_actions_task", "task_id", "id"),
    Index("ix_review_actions_actor", "tenant_id", "actor", "at"),
    postgresql_partition_by="RANGE (at)",
    comment=(
        "Every review action, append-only and partitioned by month: who, what, the value "
        "(sealed), the warnings confirmed, handling time (ADR 0030)."
    ),
)
