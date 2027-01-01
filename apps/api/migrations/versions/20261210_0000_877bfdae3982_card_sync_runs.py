"""card_sync_runs

Revision ID: 877bfdae3982
Revises: a6cc5c5856cb
Create Date: 2026-11-22 00:04:53.475259+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# Autogenerate renders custom column types such as UtcDateTime as app.core.db.UtcDateTime().
import app.core.db

revision: str = "877bfdae3982"
down_revision: str | None = "a6cc5c5856cb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "card_sync_runs",
        sa.Column("file_kind", sa.String(length=32), nullable=False),
        sa.Column("bulk_updated_at", app.core.db.UtcDateTime(timezone=True), nullable=True),
        sa.Column("started_at", app.core.db.UtcDateTime(timezone=True), nullable=False),
        sa.Column("finished_at", app.core.db.UtcDateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "counts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), server_default="", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "file_kind IN ('oracle_cards', 'default_cards')",
            name=op.f("ck_card_sync_runs_file_kind_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('running', 'success', 'unchanged', 'failed')",
            name=op.f("ck_card_sync_runs_status_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_card_sync_runs")),
    )
    op.create_index(
        "ix_card_sync_runs_file_kind_status_finished_at",
        "card_sync_runs",
        ["file_kind", "status", "finished_at"],
        unique=False,
    )
    op.create_index("ix_card_sync_runs_started_at", "card_sync_runs", ["started_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_card_sync_runs_started_at", table_name="card_sync_runs")
    op.drop_index("ix_card_sync_runs_file_kind_status_finished_at", table_name="card_sync_runs")
    op.drop_table("card_sync_runs")
