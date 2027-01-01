"""ORM models of the ``stats`` domain: the per-seat fact table (S-7.1.1).

Facts are derived data, rebuilt from the saved results at any time (delete-and-insert per game),
so only ``game_id`` is a foreign key: it removes a deleted game's facts with the game. The other
ids are copies of what the result recorded.
"""

from datetime import datetime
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
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, UtcDateTime


class GameSeatFact(IdMixin, Base):
    """One seat of one finished game, with everything the statistics group and filter by."""

    __tablename__ = "game_seat_facts"
    __table_args__ = (
        # Also serves lookups by its leading column ``game_id``.
        UniqueConstraint("game_id", "seat"),
        CheckConstraint("result IN ('win', 'loss', 'draw')", name="result_valid"),
        Index("ix_game_seat_facts_playgroup_id_ended_at", "playgroup_id", "ended_at"),
        Index("ix_game_seat_facts_player_id", "player_id"),
        Index("ix_game_seat_facts_deck_id", "deck_id"),
        Index("ix_game_seat_facts_commander_key", "commander_key"),
    )

    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id", ondelete="CASCADE"))
    seat: Mapped[int] = mapped_column(SmallInteger)
    playgroup_id: Mapped[UUID]
    # Null for a seat with a name only (S-6.8.4).
    player_id: Mapped[UUID | None]
    is_guest: Mapped[bool] = mapped_column(Boolean)
    deck_id: Mapped[UUID | None]
    deck_version_id: Mapped[UUID | None]
    commander_key: Mapped[str] = mapped_column(Text, default="", server_default="")
    """The commanders' card ids (or names), sorted and joined with ``+``; ``""`` if unknown."""
    color_identity: Mapped[str] = mapped_column(String(5), default="", server_default="")
    """WUBRG order, ``C`` for colorless, ``""`` if unknown."""
    seat_position: Mapped[int] = mapped_column(SmallInteger)
    pod_size: Mapped[int] = mapped_column(SmallInteger)
    placement: Mapped[int] = mapped_column(SmallInteger)
    result: Mapped[str] = mapped_column(String(4))
    won: Mapped[bool] = mapped_column(Boolean)
    drew: Mapped[bool] = mapped_column(Boolean)
    no_winner: Mapped[bool] = mapped_column(Boolean)
    round_count: Mapped[int] = mapped_column(Integer)
    duration_seconds: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    ended_at: Mapped[datetime] = mapped_column(UtcDateTime)
    starting_life: Mapped[int] = mapped_column(SmallInteger)
    commander_damage_threshold: Mapped[int] = mapped_column(SmallInteger)
    poison_threshold: Mapped[int] = mapped_column(SmallInteger)
