"""ORM models of the ``games`` domain: ``Game``, ``GameSeat`` and ``GameEvent``.

S-6.3.1 created the ``games`` table for the event-log append path; S-6.2.1 added the status, the
settings, the host, the short code and ``GameSeat``; S-6.7.4 added the result columns. The
status and settings columns mirror ``games.state`` and are written together with it; ``state``
(and behind it the log) is the truth.

``game_events`` is append-only (CONTRACT.md, architecture section 6.1). Only the repository's
``append`` inserts rows; the two audited operations (``games.reassign_player``,
``games.delete_playgroup_data``) are the only code that may ever change or delete them. A database
trigger (migration ``games_event_log``) rejects UPDATE and DELETE unless the transaction opted in
with :data:`AUDITED_MUTATION_SETTING`.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, IdMixin, TimestampMixin, UtcDateTime

# A guard against accidents, not a security boundary: any connection can set it. The audited
# operations must set it with ``is_local = true`` (transaction scope), so it can never stay on in
# a pooled connection.
AUDITED_MUTATION_SETTING = "app.game_events_audited_mutation"
"""Transaction-local setting (``set_config(..., true)``) that lets the audited operations pass."""

SHORT_CODE_LENGTH = 6
OPEN_STATUSES = ("lobby", "active", "ending")
"""Statuses in which a game's short code is reserved."""

_STATUS_LIST = "'lobby', 'active', 'ending', 'finished', 'abandoned'"
_OPEN_LIST = ", ".join(f"'{status}'" for status in OPEN_STATUSES)


class Game(IdMixin, TimestampMixin, Base):
    """A game: the lock target of the append path and the holder of the state snapshot.

    ``state`` is the reducer's output after the event at ``last_seq`` (CONTRACT.md section 3);
    both are written in the same transaction as the event row. The snapshot is always derivable
    from the log, so a damaged one can be rebuilt (S-6.3.8).
    """

    __tablename__ = "games"
    __table_args__ = (
        CheckConstraint("last_seq >= 0", name="last_seq_nonnegative"),
        CheckConstraint("jsonb_typeof(state) = 'object'", name="state_is_object"),
        # Playgroup deletion finds its games by this column; it also covers the foreign key.
        Index("ix_games_playgroup_id", "playgroup_id"),
        CheckConstraint(f"status IN ({_STATUS_LIST})", name="status_valid"),
        CheckConstraint("trust_mode IN ('casual', 'strict')", name="trust_mode_valid"),
        CheckConstraint("starting_life BETWEEN 1 AND 999", name="starting_life_range"),
        CheckConstraint(
            "commander_damage_threshold BETWEEN 1 AND 99", name="commander_damage_threshold_range"
        ),
        CheckConstraint("poison_threshold BETWEEN 1 AND 99", name="poison_threshold_range"),
        # A short code is unique among the games that can still be joined.
        Index(
            "uq_games_short_code_open",
            "short_code",
            unique=True,
            postgresql_where=text(f"short_code <> '' AND status IN ({_OPEN_LIST})"),
        ),
        # The keyset order of the history list (S-7.3.1), newest first.
        Index(
            "ix_games_history",
            "playgroup_id",
            "ended_at",
            "id",
            postgresql_where=text("status = 'finished'"),
        ),
    )

    # The reference is downward (games sits above playgroups, architecture 4.2). It has no
    # ``ondelete``: deleting a playgroup removes its games first, through
    # ``games.delete_playgroup_data`` (S-2.6.3), which is audited.
    playgroup_id: Mapped[UUID] = mapped_column(ForeignKey("playgroups.id"))
    state: Mapped[dict[str, Any]] = mapped_column(JSONB)
    last_seq: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    status: Mapped[str] = mapped_column(String(16), default="lobby", server_default="lobby")
    starting_life: Mapped[int] = mapped_column(SmallInteger, default=40, server_default="40")
    commander_damage_threshold: Mapped[int] = mapped_column(
        SmallInteger, default=21, server_default="21"
    )
    poison_threshold: Mapped[int] = mapped_column(SmallInteger, default=10, server_default="10")
    trust_mode: Mapped[str] = mapped_column(String(8), default="casual", server_default="casual")
    # Null only for rows that predate game creation (S-6.2.1); ``create_game`` always sets it.
    host_player_id: Mapped[UUID | None] = mapped_column(ForeignKey("players.id"), default=None)
    short_code: Mapped[str] = mapped_column(
        String(SHORT_CODE_LENGTH), default="", server_default=""
    )
    # Results (S-6.7.4): written once, in the transaction of ``game_ended``; empty until then.
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    round_count: Mapped[int | None] = mapped_column(Integer, default=None)
    """The game's turn count (D4); individual turns stay in the event log."""
    duration_seconds: Mapped[int | None] = mapped_column(Integer, default=None)
    no_winner: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    win_condition: Mapped[str] = mapped_column(String(20), default="", server_default="")
    win_condition_note: Mapped[str] = mapped_column(Text, default="", server_default="")

    # Read-only: seats are written through their own rows. ``raise`` forces eager loading.
    seats: Mapped[list["GameSeat"]] = relationship(
        order_by="GameSeat.seat", lazy="raise", viewonly=True
    )


class GameSeat(IdMixin, Base):
    """A taken seat of a game. ``player_id`` is null for a seat with a name only (S-6.8.4)."""

    __tablename__ = "game_seats"
    __table_args__ = (
        UniqueConstraint("game_id", "seat"),
        UniqueConstraint("game_id", "player_id"),
        CheckConstraint("seat BETWEEN 1 AND 8", name="seat_range"),
        Index("ix_game_seats_player_id", "player_id"),
        Index("ix_game_seats_deck_id", "deck_id"),
    )

    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id"))
    seat: Mapped[int] = mapped_column(SmallInteger)
    player_id: Mapped[UUID | None] = mapped_column(ForeignKey("players.id"), default=None)
    # A signed-in user who joined by code without being a member of the playgroup (S-6.2.2);
    # S-6.7.7 offers to invite them after the game.
    non_member: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Results (S-6.7.4), empty until the game is ``finished``.
    placement: Mapped[int | None] = mapped_column(SmallInteger, default=None)
    result: Mapped[str] = mapped_column(String(4), default="", server_default="")
    seat_position: Mapped[int | None] = mapped_column(SmallInteger, default=None)
    """Turn position from the first player, 1-based, in the final seat order (D9)."""
    elimination_reason: Mapped[str] = mapped_column(String(20), default="", server_default="")
    eliminated_by_seat: Mapped[int | None] = mapped_column(SmallInteger, default=None)
    eliminated_round: Mapped[int | None] = mapped_column(Integer, default=None)
    # No foreign key: it is the id the log carries, which the reducer does not check.
    deck_version_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), default=None)
    # The deck of that version, resolved when the results are saved, so that a history filter on
    # a deck needs no query on the ``decks`` tables. Null when the version is unknown.
    deck_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), default=None)
    commanders: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )


class GameEvent(IdMixin, Base):
    """One event of a game's log, as the server accepted it (CONTRACT.md section 2).

    ``event_id`` is the client's UUID v4 (idempotency key), not the primary key. ``seq``, ``ts``
    and ``actor`` are set by the server. ``actor`` is the contract's object
    ``{"kind", "player_id"}``, stored as JSONB so the log keeps the envelope's shape.
    """

    __tablename__ = "game_events"
    __table_args__ = (
        # Each also serves lookups by its leading column ``game_id`` (and the foreign key). The
        # naming convention gives them ``uq_game_events_game_id_seq`` and ``..._game_id_event_id``.
        UniqueConstraint("game_id", "seq"),
        UniqueConstraint("game_id", "event_id"),
        CheckConstraint("seq >= 1", name="seq_positive"),
        CheckConstraint("v >= 1", name="v_positive"),
        CheckConstraint(
            "on_behalf_of_seat IS NULL OR on_behalf_of_seat BETWEEN 1 AND 8",
            name="on_behalf_of_seat_range",
        ),
        CheckConstraint("jsonb_typeof(payload) = 'object'", name="payload_is_object"),
        CheckConstraint("jsonb_typeof(actor) = 'object'", name="actor_is_object"),
    )

    game_id: Mapped[UUID] = mapped_column(ForeignKey("games.id"))
    seq: Mapped[int] = mapped_column(BigInteger)
    event_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True))
    type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    actor: Mapped[dict[str, Any]] = mapped_column(JSONB)
    on_behalf_of_seat: Mapped[int | None] = mapped_column(SmallInteger, default=None)
    ts: Mapped[datetime] = mapped_column(UtcDateTime)
    v: Mapped[int] = mapped_column(SmallInteger)
