"""Form Definition registry (Phase 1 step 12b, ADR 0029 addendum).

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONDITION = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"

_GUARD = """
CREATE FUNCTION admin_form_definitions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'published Form Definitions are kept' USING ERRCODE = 'P0001';
        END IF;
        RETURN OLD;
    END IF;
    IF NEW.definition_yaml IS DISTINCT FROM OLD.definition_yaml
       OR NEW.definition_sha256 IS DISTINCT FROM OLD.definition_sha256
       OR NEW.templates IS DISTINCT FROM OLD.templates
       OR NEW.form_id IS DISTINCT FROM OLD.form_id
       OR NEW.version IS DISTINCT FROM OLD.version
       OR NEW.tenant_id IS DISTINCT FROM OLD.tenant_id THEN
        RAISE EXCEPTION 'Form Definition content is immutable' USING ERRCODE = 'P0001';
    END IF;
    IF NOT ((OLD.status = 'draft' AND NEW.status = 'published')
            OR (OLD.status = 'published' AND NEW.status = 'retired')) THEN
        RAISE EXCEPTION 'Form Definition status can only move forward' USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    op.create_table(
        "admin_form_definitions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("form_id", sa.String(64), nullable=False),
        sa.Column("version", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("definition_yaml", sa.Text(), nullable=False),
        sa.Column("definition_sha256", sa.String(64), nullable=False),
        sa.Column("templates", postgresql.JSONB(), nullable=False),
        sa.Column("submitted_by", sa.Uuid(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'retired')",
            name=op.f("ck_admin_form_definitions_status"),
        ),
        sa.CheckConstraint(
            "(status = 'draft') = (published_at IS NULL) "
            "AND (status = 'retired') = (retired_at IS NOT NULL)",
            name=op.f("ck_admin_form_definitions_dates"),
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "form_id", "version", name=op.f("pk_admin_form_definitions")
        ),
        comment=(
            "Form Definitions per tenant (plan 5.8): YAML, its SHA-256 and the template objects. "
            "Content is immutable; status moves draft -> published -> retired through change "
            "requests (ADR 0029)."
        ),
    )
    op.execute(_GUARD)
    op.execute(
        "CREATE TRIGGER admin_form_definitions_guard BEFORE UPDATE OR DELETE "
        "ON admin_form_definitions FOR EACH ROW EXECUTE FUNCTION admin_form_definitions_guard()"
    )
    op.execute("ALTER TABLE admin_form_definitions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE admin_form_definitions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON admin_form_definitions "
        f"USING ({_CONDITION}) WITH CHECK ({_CONDITION})"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON admin_form_definitions TO ocricr_app")
    op.execute(
        "GRANT UPDATE (status, published_at, retired_at) ON admin_form_definitions TO ocricr_app"
    )


def downgrade() -> None:
    op.drop_table("admin_form_definitions")
    op.execute("DROP FUNCTION admin_form_definitions_guard()")
