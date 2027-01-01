"""Queries on the ``games`` domain's own tables.

``game_events`` is append-only (architecture 6.1). The public functions that touch it are exactly:

- :func:`append` inserts a row;
- :func:`read_since` and :func:`get_by_event_id` read rows;
- :func:`reassign_player` and :func:`delete_playgroup_data`, the two audited exceptions
  (S-2.3.4, S-2.6.3). They are interface stubs until those stories define the audit table.

**Status of the audited operations:** :func:`reassign_player` and :func:`delete_playgroup_data`
are stubs that raise ``NotImplementedError`` until S-2.3.4 and S-2.6.3. They are not exposed
through ``games.services`` yet, and no audit table exists (the decision on its owner and shape is
pending), so neither can write its audit row today.

``tests/architecture/test_game_events_append_only.py`` enforces that list and that no other
module issues UPDATE or DELETE against ``game_events``. The rest of this module touches the
``games`` table (:func:`lock_game`, :func:`get_game`, :func:`add_game`, :func:`save_snapshot`,
:func:`sync_state_columns`, :func:`find_open_by_code`, :func:`finished_games`,
:func:`history_games`,
:func:`finished_game_ids`) and
``game_seats`` (:func:`add_seat`, :func:`remove_seat`, :func:`seats_of`).

Lock order (about *explicit* row locks; the implicit ``FOR KEY SHARE`` of foreign key checks does
not conflict with ``FOR NO KEY UPDATE``): a transaction locks the game row (``lock_game``) after
any other explicit lock it needs (for example the playgroups' ``lock_active_memberships``), and
takes no other explicit row lock while it holds the game row. The append path locks nothing else,
so it cannot deadlock with them.

The ``app.game_events_audited_mutation`` setting that lets the audited operations past the
database trigger guards against accidents, not against an attacker: any connection can set it.
The audited operations must set it with ``set_config(..., 'on', true)`` (``is_local``, transaction
scope), so it can never stay on in a pooled connection.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, NoReturn
from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.ids import uuid7
from app.games.models import OPEN_STATUSES, Game, GameEvent, GameSeat


def add_game(session: AsyncSession, game: Game) -> None:
    """Add a new game to the session (S-6.2.1 creates games; the caller flushes)."""
    session.add(game)


def add_seat(session: AsyncSession, seat: GameSeat) -> None:
    """Add a taken seat to the session; the caller flushes."""
    session.add(seat)


async def remove_seat(session: AsyncSession, game_id: UUID, seat: int) -> None:
    """Delete the row of a seat that was left."""
    await session.execute(
        delete(GameSeat).where(GameSeat.game_id == game_id, GameSeat.seat == seat)
    )


async def seats_of(session: AsyncSession, game_ids: Sequence[UUID]) -> list[GameSeat]:
    """The seat rows of these games, by game and seat, in one query."""
    result = await session.execute(
        select(GameSeat)
        .where(GameSeat.game_id.in_(game_ids))
        .order_by(GameSeat.game_id, GameSeat.seat)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars())


async def finished_games(
    session: AsyncSession,
    playgroup_id: UUID,
    *,
    player_id: UUID | None = None,
    ended_from: datetime | None = None,
    ended_before: datetime | None = None,
) -> list[Game]:
    """The playgroup's ``finished`` games, oldest first; abandoned and open ones never match."""
    statement = (
        select(Game)
        .where(Game.playgroup_id == playgroup_id, Game.status == "finished")
        .order_by(Game.ended_at, Game.id)
        .execution_options(populate_existing=True)
    )
    if player_id is not None:
        statement = statement.where(
            Game.id.in_(select(GameSeat.game_id).where(GameSeat.player_id == player_id))
        )
    if ended_from is not None:
        statement = statement.where(Game.ended_at >= ended_from)
    if ended_before is not None:
        statement = statement.where(Game.ended_at < ended_before)
    return list((await session.execute(statement)).scalars())


def history_games(
    playgroup_id: UUID,
    *,
    player_id: UUID | None = None,
    deck_id: UUID | None = None,
    commander: str | None = None,
    ended_from: datetime | None = None,
    ended_before: datetime | None = None,
) -> Select[Game]:
    """A select of the playgroup's ``finished`` games with their seats loaded (S-7.3.1).

    Each seat filter is independent: a game matches when some seat satisfies it. Ordering and
    paging are applied by the caller; every selected row has a non-null ``ended_at``.
    """
    statement = (
        select(Game)
        .options(joinedload(Game.seats))
        .where(
            Game.playgroup_id == playgroup_id,
            Game.status == "finished",
            Game.ended_at.is_not(None),
        )
    )
    if player_id is not None:
        statement = statement.where(
            Game.id.in_(select(GameSeat.game_id).where(GameSeat.player_id == player_id))
        )
    if deck_id is not None:
        statement = statement.where(
            Game.id.in_(select(GameSeat.game_id).where(GameSeat.deck_id == deck_id))
        )
    if commander is not None:
        statement = statement.where(
            Game.id.in_(
                select(GameSeat.game_id).where(
                    GameSeat.commanders.contains([{"card_id": commander}])
                )
            )
        )
    if ended_from is not None:
        statement = statement.where(Game.ended_at >= ended_from)
    if ended_before is not None:
        statement = statement.where(Game.ended_at < ended_before)
    return statement


async def finished_game_ids(session: AsyncSession, *, after: UUID | None, limit: int) -> list[UUID]:
    """Up to ``limit`` ids of ``finished`` games, ascending, past ``after``."""
    statement = select(Game.id).where(Game.status == "finished").order_by(Game.id)
    if after is not None:
        statement = statement.where(Game.id > after)
    return list((await session.execute(statement.limit(limit))).scalars())


async def find_open_by_code(session: AsyncSession, short_code: str) -> Game | None:
    """The joinable or running game with this code (at most one), read without a lock."""
    result = await session.execute(
        select(Game)
        .where(Game.short_code == short_code, Game.status.in_(OPEN_STATUSES))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


def sync_state_columns(
    game: Game,
    *,
    status: str,
    starting_life: int,
    commander_damage_threshold: int,
    poison_threshold: int,
    trust_mode: str,
) -> None:
    """Mirror the snapshot's phase and settings into their columns; the flush writes changes."""
    game.status = status
    game.starting_life = starting_life
    game.commander_damage_threshold = commander_damage_threshold
    game.poison_threshold = poison_threshold
    game.trust_mode = trust_mode


async def get_game(session: AsyncSession, game_id: UUID) -> Game | None:
    """The committed game row, read without locking it, or ``None``.

    ``populate_existing`` refreshes an instance already in the session, so unflushed changes to
    it are overwritten.
    """
    result = await session.execute(
        select(Game).where(Game.id == game_id).execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def lock_game(session: AsyncSession, game_id: UUID) -> Game | None:
    """The game row locked with ``SELECT ... FOR NO KEY UPDATE``, or ``None``.

    The task wording says ``FOR UPDATE``; this is the deliberate weaker form. Appends change only
    non-key columns, and ``FOR UPDATE`` would also conflict with the ``FOR KEY SHARE`` that every
    insert into a table referencing ``games`` (seats, results, spectators) takes. ``FOR NO KEY
    UPDATE`` still conflicts with itself, so it serialises every append to the game and
    ``last_seq + 1`` is race-free. ``populate_existing`` refreshes an instance already in the
    session, so ``state`` and ``last_seq`` are the committed ones, not a stale copy read before the
    lock wait.
    """
    result = await session.execute(
        select(Game)
        .where(Game.id == game_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


def save_snapshot(game: Game, *, state: dict[str, Any], last_seq: int, now: datetime) -> None:
    """Set the snapshot columns of a locked game; the session's flush writes them."""
    game.state = state
    game.last_seq = last_seq
    game.updated_at = now


async def get_by_event_id(session: AsyncSession, game_id: UUID, event_id: UUID) -> GameEvent | None:
    """The stored event of ``game_id`` with this client ``event_id``, or ``None``."""
    result = await session.execute(
        select(GameEvent).where(GameEvent.game_id == game_id, GameEvent.event_id == event_id)
    )
    return result.scalar_one_or_none()


async def read_since(
    session: AsyncSession,
    game_id: UUID,
    seq: int,
    limit: int | None = None,
    *,
    types: tuple[str, ...] | None = None,
) -> list[GameEvent]:
    """Events of ``game_id`` with ``seq`` greater than the given one, in ascending ``seq``.

    ``types``, when given, keeps only events of those types.
    """
    if limit is not None and limit < 0:
        raise ValueError("limit must not be negative")
    statement = (
        select(GameEvent)
        .where(GameEvent.game_id == game_id, GameEvent.seq > seq)
        .order_by(GameEvent.seq)
    )
    if types is not None:
        statement = statement.where(GameEvent.type.in_(types))
    if limit is not None:
        statement = statement.limit(limit)
    return list((await session.execute(statement)).scalars())


async def append(
    session: AsyncSession,
    *,
    game_id: UUID,
    seq: int,
    event_id: UUID,
    type: str,
    payload: dict[str, Any],
    actor: dict[str, Any],
    on_behalf_of_seat: int | None,
    ts: datetime,
    v: int,
) -> GameEvent:
    """Insert one event row and flush it. The only function that creates ``game_events`` rows."""
    event = GameEvent(
        id=uuid7(),
        game_id=game_id,
        seq=seq,
        event_id=event_id,
        type=type,
        payload=payload,
        actor=actor,
        on_behalf_of_seat=on_behalf_of_seat,
        ts=ts,
        v=v,
    )
    session.add(event)
    await session.flush()
    return event


async def reassign_player(
    session: AsyncSession, *, from_player_id: UUID, to_player_id: UUID, performed_by: UUID
) -> NoReturn:
    """Audited exception 1 (S-2.3.4): point a guest's events and seats at the merged player.

    Not implemented: it needs the audit table and the seat table, which S-2.3.4 and S-6.2.1
    define. The real operation must run ``set_config(AUDITED_MUTATION_SETTING, 'on', true)`` in
    its transaction (the database trigger rejects the UPDATE otherwise) and write its audit row
    in that same transaction.
    """
    raise NotImplementedError("games.reassign_player arrives with S-2.3.4")


async def delete_playgroup_data(
    session: AsyncSession, *, playgroup_id: UUID, performed_by: UUID
) -> NoReturn:
    """Audited exception 2 (S-2.6.3): delete a playgroup's games and their events.

    Not implemented: it needs the audit table, which S-2.6.3 defines. Like
    :func:`reassign_player`, the real operation opts in to the trigger guard with
    ``set_config(AUDITED_MUTATION_SETTING, 'on', true)`` and audits in the same transaction.
    """
    raise NotImplementedError("games.delete_playgroup_data arrives with S-2.6.3")
