"""decks, deck_versions and deck_cards (S-4.4.1)

Deck, immutable DeckVersion and DeckCard tables. The two-way reference between ``decks`` and
``deck_versions`` is closed with an ALTER after both tables exist.

Revision ID: 52073ac56674
Revises: b4894c9a4cf2
Create Date: 2026-12-10 06:57:26.058272+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Autogenerate renders custom column types such as UtcDateTime as app.core.db.UtcDateTime().
import app.core.db

revision: str = "52073ac56674"
down_revision: str | None = "b4894c9a4cf2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "decks",
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=255), server_default="", nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("source_url", sa.Text(), server_default="", nullable=False),
        sa.Column("current_version_id", sa.UUID(), nullable=True),
        sa.Column("archived_at", app.core.db.UtcDateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", app.core.db.UtcDateTime(timezone=True), nullable=False),
        sa.Column("updated_at", app.core.db.UtcDateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source IN ('text', 'moxfield', 'archidekt')", name=op.f("ck_decks_source_valid")
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], name=op.f("fk_decks_owner_id_users")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_decks")),
    )
    op.create_index("ix_decks_owner_id", "decks", ["owner_id"], unique=False)
    op.create_table(
        "deck_versions",
        sa.Column("deck_id", sa.UUID(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("used_in_game", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", app.core.db.UtcDateTime(timezone=True), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint("number >= 1", name=op.f("ck_deck_versions_number_positive")),
        sa.ForeignKeyConstraint(
            ["deck_id"],
            ["decks.id"],
            name=op.f("fk_deck_versions_deck_id_decks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deck_versions")),
        sa.UniqueConstraint("deck_id", "number", name=op.f("uq_deck_versions_deck_id_number")),
    )
    op.create_table(
        "deck_cards",
        sa.Column("version_id", sa.UUID(), nullable=False),
        sa.Column("oracle_id", sa.UUID(), nullable=False),
        sa.Column("printing_id", sa.UUID(), nullable=True),
        sa.Column("quantity", sa.SmallInteger(), nullable=False),
        sa.Column("board", sa.String(length=16), nullable=False),
        sa.Column("category", sa.String(length=64), server_default="", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "board IN ('commander', 'main', 'side', 'maybe', 'companion')",
            name=op.f("ck_deck_cards_board_valid"),
        ),
        sa.CheckConstraint("quantity >= 1", name=op.f("ck_deck_cards_quantity_positive")),
        sa.ForeignKeyConstraint(
            ["oracle_id"], ["cards.oracle_id"], name=op.f("fk_deck_cards_oracle_id_cards")
        ),
        sa.ForeignKeyConstraint(
            ["printing_id"], ["printings.id"], name=op.f("fk_deck_cards_printing_id_printings")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["deck_versions.id"],
            name=op.f("fk_deck_cards_version_id_deck_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deck_cards")),
    )
    # decks and deck_versions reference each other: the pointer's key is added last.
    op.create_foreign_key(
        "fk_decks_current_version_id_deck_versions",
        "decks",
        "deck_versions",
        ["current_version_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_deck_cards_oracle_id", "deck_cards", ["oracle_id"], unique=False)
    op.create_index(
        "ix_deck_cards_version_id_board", "deck_cards", ["version_id", "board"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_deck_cards_version_id_board", table_name="deck_cards")
    op.drop_index("ix_deck_cards_oracle_id", table_name="deck_cards")
    op.drop_table("deck_cards")
    op.drop_constraint("fk_decks_current_version_id_deck_versions", "decks", type_="foreignkey")
    op.drop_table("deck_versions")
    op.drop_index("ix_decks_owner_id", table_name="decks")
    op.drop_table("decks")
