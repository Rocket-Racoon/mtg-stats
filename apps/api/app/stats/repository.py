"""Queries on the ``stats`` domain's own tables."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.stats.models import GameSeatFact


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
