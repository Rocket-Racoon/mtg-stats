"""games history list

Revision ID: dfd125721bf2
Revises: fde5d2e27c89
Create Date: 2027-01-01 11:22:40.671479+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Autogenerate renders custom column types such as UtcDateTime as app.core.db.UtcDateTime().
import app.core.db

revision: str = "dfd125721bf2"
down_revision: str | None = "fde5d2e27c89"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("game_seats", sa.Column("deck_id", sa.UUID(), nullable=True))
    # Seats of games already finished get the deck of the version they played.
    op.execute(
        "UPDATE game_seats SET deck_id = deck_versions.deck_id FROM deck_versions "
        "WHERE deck_versions.id = game_seats.deck_version_id"
    )
    op.create_index("ix_game_seats_deck_id", "game_seats", ["deck_id"], unique=False)
    op.create_index(
        "ix_games_history",
        "games",
        ["playgroup_id", "ended_at", "id"],
        unique=False,
        postgresql_where=sa.text("status = 'finished'"),
    )


def downgrade() -> None:
    # The backfilled column goes with its data, which is derivable from deck_version_id.
    op.drop_index(
        "ix_games_history", table_name="games", postgresql_where=sa.text("status = 'finished'")
    )
    op.drop_index("ix_game_seats_deck_id", table_name="game_seats")
    op.drop_column("game_seats", "deck_id")
