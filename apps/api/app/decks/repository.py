"""Queries on the ``decks`` domain's own tables."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import Select, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.decks.models import Deck, DeckCard, DeckVersion


def add(session: AsyncSession, *instances: Deck | DeckVersion | DeckCard) -> None:
    """Add models to the session."""
    session.add_all(instances)


def decks_for_owner(owner_id: UUID, *, include_archived: bool = False) -> Select[Deck]:
    """A select of the owner's decks (ordering and paging are applied by the caller)."""
    stmt = select(Deck).where(Deck.owner_id == owner_id)
    if not include_archived:
        stmt = stmt.where(Deck.archived_at.is_(None))
    return stmt


def version_with_cards(deck_id: UUID, number: int) -> Select[DeckVersion]:
    """A select of one version of a deck with its card lines loaded (no lazy load later)."""
    return (
        select(DeckVersion)
        .where(DeckVersion.deck_id == deck_id, DeckVersion.number == number)
        .options(selectinload(DeckVersion.cards))
    )


def version_by_id_with_cards(version_id: UUID) -> Select[DeckVersion]:
    """A select of one version by id with its card lines loaded."""
    return (
        select(DeckVersion)
        .where(DeckVersion.id == version_id)
        .options(selectinload(DeckVersion.cards))
    )


async def get_deck(
    session: AsyncSession, deck_id: UUID, *, for_update: bool = False
) -> Deck | None:
    """Return the deck, or None; optionally locked with ``SELECT ... FOR UPDATE``."""
    stmt = select(Deck).where(Deck.id == deck_id)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def latest_version_number(session: AsyncSession, deck_id: UUID) -> int:
    """Return the highest version number of the deck, 0 when it has none."""
    stmt = select(DeckVersion.number).where(DeckVersion.deck_id == deck_id)
    stmt = stmt.order_by(DeckVersion.number.desc()).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none() or 0


async def get_version(session: AsyncSession, version_id: UUID) -> DeckVersion | None:
    """Return the version row without its cards, or None."""
    return await session.get(DeckVersion, version_id)


async def set_versions_used(session: AsyncSession, version_ids: Collection[UUID]) -> None:
    """Flag these versions as used in a game; unknown ids change nothing."""
    await session.execute(
        update(DeckVersion).where(DeckVersion.id.in_(version_ids)).values(used_in_game=True)
    )


async def deck_ids_of_versions(
    session: AsyncSession, version_ids: Collection[UUID]
) -> dict[UUID, UUID]:
    """The deck id of each of these versions, by version id; unknown ids are absent."""
    result = await session.execute(
        select(DeckVersion.id, DeckVersion.deck_id).where(DeckVersion.id.in_(set(version_ids)))
    )
    return {row.id: row.deck_id for row in result.all()}


async def deck_names(session: AsyncSession, deck_ids: Collection[UUID]) -> dict[UUID, str]:
    """The name of each of these decks, by deck id; unknown ids are absent."""
    result = await session.execute(select(Deck.id, Deck.name).where(Deck.id.in_(set(deck_ids))))
    return {row.id: row.name for row in result.all()}
