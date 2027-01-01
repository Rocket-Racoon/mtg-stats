"""ORM models of the ``decks`` domain: ``Deck``, ``DeckVersion`` and ``DeckCard`` (S-4.4.1).

A ``Deck`` is the mutable shell (owner, name, source, archive state). Every saved card list is an
immutable ``DeckVersion`` numbered 1, 2, 3...; a change creates the next version, never edits one
(the service layer enforces it). ``DeckCard`` rows belong to one version and reference a card by
``oracle_id`` plus an optional exact printing (the printing the owner's assigned copy has,
architecture 4.3 "deck save"). Games, brackets and collection copy assignments point at decks and
versions by id.

``decks.current_version_id`` and ``deck_versions.deck_id`` reference each other, so the pointer's
foreign key is created with ``use_alter`` (after both tables exist).
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, UtcDateTime, _utcnow


class DeckSource(StrEnum):
    """Where a deck came from."""

    TEXT = "text"
    MOXFIELD = "moxfield"
    ARCHIDEKT = "archidekt"


class DeckBoard(StrEnum):
    """The board a deck card sits on (stored as these strings)."""

    COMMANDER = "commander"
    MAIN = "main"
    SIDE = "side"
    MAYBE = "maybe"
    COMPANION = "companion"


def _in_list(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Deck(IdMixin, TimestampMixin, Base):
    """A deck: owner, name, source and a pointer to its current version."""

    __tablename__ = "decks"
    __table_args__ = (
        CheckConstraint(_in_list("source", DeckSource), name="source_valid"),
        Index("ix_decks_owner_id", "owner_id"),
    )

    # The owning user (``users.id``); account deletion (S-2.6.2) decides what happens to decks.
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(255), default="", server_default="")
    source: Mapped[str] = mapped_column(String(16), default=DeckSource.TEXT.value)
    source_url: Mapped[str] = mapped_column(Text, default="", server_default="")
    # Null only until the first version is saved. ``use_alter``: the tables reference each other.
    current_version_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "deck_versions.id",
            use_alter=True,
            name="fk_decks_current_version_id_deck_versions",
            ondelete="SET NULL",
        ),
        default=None,
    )
    archived_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)


class DeckVersion(IdMixin, Base):
    """One immutable saved card list of a deck; ``number`` counts up from 1 per deck."""

    __tablename__ = "deck_versions"
    __table_args__ = (
        UniqueConstraint("deck_id", "number"),
        CheckConstraint("number >= 1", name="number_positive"),
    )

    deck_id: Mapped[UUID] = mapped_column(ForeignKey("decks.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    # Set by ``games`` when a game starts with this version (S-4.4.2); a used deck is archived,
    # never deleted.
    used_in_game: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_utcnow)

    cards: Mapped[list["DeckCard"]] = relationship(
        back_populates="version",
        order_by="DeckCard.id",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class DeckCard(IdMixin, Base):
    """A card line of one version: card by ``oracle_id``, optional printing, quantity, board."""

    __tablename__ = "deck_cards"
    __table_args__ = (
        CheckConstraint("quantity >= 1", name="quantity_positive"),
        CheckConstraint(_in_list("board", DeckBoard), name="board_valid"),
        Index("ix_deck_cards_version_id_board", "version_id", "board"),
        Index("ix_deck_cards_oracle_id", "oracle_id"),
    )

    version_id: Mapped[UUID] = mapped_column(ForeignKey("deck_versions.id", ondelete="CASCADE"))
    oracle_id: Mapped[UUID] = mapped_column(ForeignKey("cards.oracle_id"))
    printing_id: Mapped[UUID | None] = mapped_column(ForeignKey("printings.id"), default=None)
    quantity: Mapped[int] = mapped_column(SmallInteger, default=1)
    board: Mapped[str] = mapped_column(String(16), default=DeckBoard.MAIN.value)
    category: Mapped[str] = mapped_column(String(64), default="", server_default="")

    version: Mapped[DeckVersion] = relationship(back_populates="cards")
