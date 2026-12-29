"""Short document numbers, for the Forms list (ADR 0047).

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from ocricr.core.db import tenant_isolation_sql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pipeline_document_numbers",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("last", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", name=op.f("pk_pipeline_document_numbers")),
        comment="The last document number given out per tenant (ADR 0047).",
    )
    op.add_column("pipeline_documents", sa.Column("number", sa.BigInteger(), nullable=True))
    # Number the documents that exist, oldest first, for every tenant: the owner is exempt from
    # row security only while it is not forced.
    op.execute("ALTER TABLE pipeline_documents NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "UPDATE pipeline_documents d SET number = n.number FROM ("
        "SELECT id, row_number() OVER (PARTITION BY tenant_id ORDER BY created_at, id) AS number"
        " FROM pipeline_documents) n WHERE n.id = d.id"
    )
    op.execute(
        "INSERT INTO pipeline_document_numbers (tenant_id, last)"
        " SELECT tenant_id, max(number) FROM pipeline_documents GROUP BY tenant_id"
    )
    op.execute("ALTER TABLE pipeline_documents FORCE ROW LEVEL SECURITY")
    op.alter_column("pipeline_documents", "number", nullable=False)
    op.create_unique_constraint(
        op.f("uq_pipeline_documents_tenant_id"),
        "pipeline_documents",
        ["tenant_id", "number"],
    )
    for statement in tenant_isolation_sql("pipeline_document_numbers"):
        op.execute(statement)
    op.execute("GRANT SELECT, INSERT, UPDATE ON pipeline_document_numbers TO ocricr_app")


def downgrade() -> None:
    op.drop_constraint(
        op.f("uq_pipeline_documents_tenant_id"), "pipeline_documents", type_="unique"
    )
    op.drop_column("pipeline_documents", "number")
    op.drop_table("pipeline_document_numbers")
