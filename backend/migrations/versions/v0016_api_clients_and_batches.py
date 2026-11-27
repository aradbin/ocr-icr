"""API clients for machine ingestion; batch status (Phase 1 step 13a, ADR 0038).

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PENDING = "'decoded', 'checked', 'preprocessed', 'identified', 'needs_classification'"
_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "admin_api_clients",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("secret_hash", sa.LargeBinary(32), nullable=False),
        sa.Column("issued_by_change", sa.Uuid(), nullable=False),
        sa.Column("sealed_token", sa.LargeBinary(), nullable=True),
        sa.Column("token_retrievable_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('active', 'revoked')", name=op.f("ck_admin_api_clients_status")
        ),
        sa.CheckConstraint(
            "(status = 'revoked') = (revoked_at IS NOT NULL)",
            name=op.f("ck_admin_api_clients_revoked"),
        ),
        sa.CheckConstraint(
            "(sealed_token IS NULL) = (token_retrievable_until IS NULL)",
            name=op.f("ck_admin_api_clients_pickup"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_api_clients")),
        sa.UniqueConstraint("secret_hash", name=op.f("uq_admin_api_clients_secret_hash")),
        comment=(
            "Machine clients for ingestion (ADR 0038): a SHA-256 of the token secret only; the "
            "token is sealed until its one pickup by the maker of the approved request."
        ),
    )
    op.execute("ALTER TABLE admin_api_clients ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_api_clients FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON admin_api_clients "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    op.execute("GRANT SELECT, INSERT ON admin_api_clients TO ocricr_app")
    op.execute(
        "GRANT UPDATE (status, secret_hash, issued_by_change, sealed_token, "
        "token_retrievable_until, rotated_at, revoked_at, last_used_at) "
        "ON admin_api_clients TO ocricr_app"
    )

    op.add_column(
        "ingestion_batches",
        sa.Column("status", sa.String(16), server_default="submitted", nullable=False),
    )
    op.add_column("ingestion_batches", sa.Column("form_hint", sa.String(64), nullable=True))
    op.add_column(
        "ingestion_batches", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_ingestion_batches_status"), "ingestion_batches", "status IN ('open', 'submitted')"
    )
    op.execute("GRANT UPDATE (status, submitted_at) ON ingestion_batches TO ocricr_app")
    # The pending-pages quota counts these on every upload (ADR 0038).
    op.create_index(
        op.f("ix_pipeline_pages_pending"),
        "pipeline_pages",
        ["tenant_id"],
        postgresql_where=sa.text(f"status IN ({_PENDING})"),
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_pipeline_pages_pending"), table_name="pipeline_pages")
    op.execute("REVOKE UPDATE (status, submitted_at) ON ingestion_batches FROM ocricr_app")
    op.drop_constraint(op.f("ck_ingestion_batches_status"), "ingestion_batches", type_="check")
    for column in ("submitted_at", "form_hint", "status"):
        op.drop_column("ingestion_batches", column)
    op.drop_table("admin_api_clients")
