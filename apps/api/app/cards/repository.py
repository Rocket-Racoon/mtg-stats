"""Queries on the ``cards`` domain's own tables."""

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cards.models import Card, CardSyncRun, Printing


def fold_name(value: Any) -> ColumnElement[str]:
    """SQL expression folding ``value`` like ``cards.search_name`` (see ``SEARCH_NAME_SQL``)."""
    lowered = func.lower(func.public.immutable_unaccent(value))
    no_apostrophes = func.regexp_replace(lowered, "['\u2019]", "", "g")
    return func.btrim(func.regexp_replace(no_apostrophes, "[^[:alnum:]]+", " ", "g"))


async def get_card(session: AsyncSession, oracle_id: UUID) -> Card | None:
    """Return the card with this oracle id, or None."""
    return await session.get(Card, oracle_id)


async def get_printing(session: AsyncSession, printing_id: UUID) -> Printing | None:
    """Return the printing with this Scryfall id, or None."""
    return await session.get(Printing, printing_id)


def printings_of(oracle_id: UUID) -> Select[Printing]:
    """A select of one card's printings, newest first (ties broken by id for stable order)."""
    return (
        select(Printing)
        .where(Printing.oracle_id == oracle_id)
        .order_by(Printing.released_at.desc().nulls_last(), Printing.id)
    )


async def color_identities(
    session: AsyncSession, oracle_ids: Collection[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """``oracle id -> color identity`` for the cards that exist."""
    stmt = select(Card.oracle_id, Card.color_identity).where(Card.oracle_id.in_(oracle_ids))
    return {row.oracle_id: tuple(row.color_identity) for row in await session.execute(stmt)}


async def card_names(session: AsyncSession, oracle_ids: Collection[UUID]) -> dict[UUID, str]:
    """``oracle id -> name`` for the cards that exist."""
    stmt = select(Card.oracle_id, Card.name).where(Card.oracle_id.in_(oracle_ids))
    return {row.oracle_id: row.name for row in await session.execute(stmt)}


async def cards_by_names(session: AsyncSession, names: Collection[str]) -> list[Card]:
    """Cards whose folded name equals the folded form of any of ``names``.

    An empty folded name (all punctuation, like the card ``_____``) never matches.
    """
    if not names:
        return []
    folded = [fold_name(name) for name in names]
    stmt = (
        select(Card).where(Card.search_name != "", Card.search_name.in_(folded)).order_by(Card.name)
    )
    return list((await session.execute(stmt)).scalars())


async def last_successful_bulk_updated_at(session: AsyncSession, file_kind: str) -> datetime | None:
    """``bulk_updated_at`` of the most recent ``success`` run of this file kind, or None."""
    result = await session.execute(
        select(CardSyncRun.bulk_updated_at)
        .where(CardSyncRun.file_kind == file_kind, CardSyncRun.status == "success")
        .order_by(CardSyncRun.finished_at.desc(), CardSyncRun.id.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


def add_sync_run(session: AsyncSession, run: CardSyncRun) -> CardSyncRun:
    """Stage a new sync run row in ``session`` (the caller flushes and commits)."""
    session.add(run)
    return run


async def get_sync_run(session: AsyncSession, run_id: UUID) -> CardSyncRun | None:
    """Return the sync run with this id, or None."""
    return await session.get(CardSyncRun, run_id)


async def set_run_changes(
    session: AsyncSession,
    run_id: UUID,
    *,
    commander_legality_changed: Collection[UUID],
    game_changer_changed: Collection[UUID],
) -> None:
    """Store on the run which cards changed legality or Game Changer flag (never commits)."""
    run = await session.get_one(CardSyncRun, run_id)
    run.commander_legality_changed = list(commander_legality_changed)
    run.game_changer_changed = list(game_changer_changed)


async def legality_changes_from(session: AsyncSession, started_at: datetime) -> list[UUID]:
    """Commander legality changes of the successful oracle runs started at or after a time."""
    changed = func.unnest(CardSyncRun.commander_legality_changed).label("oracle_id")
    rows = (
        select(changed)
        .where(
            CardSyncRun.file_kind == "oracle_cards",
            CardSyncRun.status == "success",
            CardSyncRun.started_at >= started_at,
        )
        .subquery()
    )
    stmt = select(rows.c.oracle_id).distinct().order_by(rows.c.oracle_id)
    return list((await session.execute(stmt)).scalars())


async def game_changer_oracle_ids(session: AsyncSession) -> set[UUID]:
    """Oracle ids of the cards flagged as Game Changers."""
    stmt = select(Card.oracle_id).where(Card.game_changer)
    return set((await session.execute(stmt)).scalars())


async def runs_with_flag(session: AsyncSession, flag: str) -> list[CardSyncRun]:
    """Successful runs whose ``counts`` has ``flag`` set to true, oldest first."""
    stmt = (
        select(CardSyncRun)
        .where(CardSyncRun.status == "success", CardSyncRun.counts[flag].as_boolean())
        .order_by(CardSyncRun.started_at, CardSyncRun.id)
    )
    return list((await session.execute(stmt)).scalars())
