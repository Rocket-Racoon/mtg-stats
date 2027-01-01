"""Queries on the ``stats`` domain's own tables."""

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.stats.models import GameSeatFact

WinRateGroup = Literal["player", "deck", "commander"]


def win_rate_groups(
    group_by: WinRateGroup,
    playgroup_ids: Collection[UUID],
    *,
    ended_from: datetime | None = None,
    ended_before: datetime | None = None,
) -> Select[Any]:
    """``(key, games, wins, draws)`` per player, deck or commander of these playgroups.

    Facts without the grouped value (a name-only seat, no deck, unknown commander) are left out.
    Each seat counts once, so a commander played by two seats of one game counts two games.
    ``ended_from`` is inclusive and ``ended_before`` exclusive.
    """
    column: Any
    known: Any
    if group_by == "player":
        column, known = GameSeatFact.player_id, GameSeatFact.player_id.is_not(None)
    elif group_by == "deck":
        column, known = GameSeatFact.deck_id, GameSeatFact.deck_id.is_not(None)
    else:
        column, known = GameSeatFact.commander_key, GameSeatFact.commander_key != ""
    statement = (
        select(
            column.label("key"),
            func.count().label("games"),
            func.count().filter(GameSeatFact.won).label("wins"),
            func.count().filter(GameSeatFact.drew).label("draws"),
        )
        .where(GameSeatFact.playgroup_id.in_(playgroup_ids), known)
        .group_by(column)
    )
    if ended_from is not None:
        statement = statement.where(GameSeatFact.ended_at >= ended_from)
    if ended_before is not None:
        statement = statement.where(GameSeatFact.ended_at < ended_before)
    return statement


async def count_win_rate_groups(
    session: AsyncSession, statement: Select[Any]
) -> list[tuple[Any, int, int, int]]:
    """Run a :func:`win_rate_groups` select."""
    return [(r.key, r.games, r.wins, r.draws) for r in await session.execute(statement)]


async def lock_game_facts(session: AsyncSession, game_id: UUID) -> None:
    """Serialise the writers of one game's facts until the transaction ends.

    There may be no row yet to lock, so this is a transaction-level advisory lock.
    """
    key = func.hashtextextended(f"stats.game_facts:{game_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


async def delete_game_facts(session: AsyncSession, game_id: UUID) -> None:
    """Delete every fact of the game."""
    await session.execute(delete(GameSeatFact).where(GameSeatFact.game_id == game_id))


def add_facts(session: AsyncSession, facts: Sequence[GameSeatFact]) -> None:
    """Add new facts to the session; the caller flushes."""
    session.add_all(facts)


async def game_ids_with_facts(
    session: AsyncSession, *, after: UUID | None, limit: int
) -> list[UUID]:
    """Up to ``limit`` distinct game ids that have facts, ascending, past ``after``."""
    statement = select(GameSeatFact.game_id).distinct().order_by(GameSeatFact.game_id)
    if after is not None:
        statement = statement.where(GameSeatFact.game_id > after)
    return list((await session.execute(statement.limit(limit))).scalars())
