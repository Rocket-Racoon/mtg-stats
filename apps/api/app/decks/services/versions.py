"""Creating decks and saving immutable versions (S-4.4.1).

Functions join the caller's session: they flush but never commit. A saved version is never edited;
every change of the card list is a new version with the next number. ``workflows/deck_save.py``
(architecture 4.3) will call :func:`save_version` after the collection domain has chosen the
printings; those arrive in each :class:`CardInput` ``printing_id``.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError, NotFoundError
from app.decks import repository
from app.decks.models import Deck, DeckBoard, DeckCard, DeckSource, DeckVersion


class VersionImmutableError(DomainError):
    """A saved deck version cannot be changed; save a new version instead."""

    code = "deck_version_immutable"
    status_code = 409
    default_message = "A saved deck version cannot be changed; save a new version."


@dataclass(frozen=True, slots=True)
class CardInput:
    """One card line to store: a card by ``oracle_id``, an optional printing, a board."""

    oracle_id: UUID
    quantity: int = 1
    board: DeckBoard = DeckBoard.MAIN
    printing_id: UUID | None = None
    category: str = ""


async def create_deck(
    session: AsyncSession,
    *,
    owner_id: UUID,
    name: str,
    source: DeckSource = DeckSource.TEXT,
    source_url: str = "",
) -> Deck:
    """Create a deck with no version yet (``current_version_id`` is null) and flush it."""
    deck = Deck(owner_id=owner_id, name=name, source=source.value, source_url=source_url)
    repository.add(session, deck)
    await session.flush()
    return deck


async def save_version(
    session: AsyncSession, *, deck_id: UUID, cards: Sequence[CardInput]
) -> DeckVersion:
    """Save ``cards`` as the deck's next version and make it the current one.

    Locks the deck row so two concurrent saves get different numbers. Raises ``NotFoundError``
    for an unknown deck and ``ValueError`` for a quantity below 1.
    """
    if any(card.quantity < 1 for card in cards):
        raise ValueError("quantity must be at least 1")
    deck = await repository.get_deck(session, deck_id, for_update=True)
    if deck is None:
        raise NotFoundError("Deck not found.")
    number = await repository.latest_version_number(session, deck_id) + 1
    version = DeckVersion(deck_id=deck_id, number=number)
    version.cards = [
        DeckCard(
            oracle_id=card.oracle_id,
            printing_id=card.printing_id,
            quantity=card.quantity,
            board=card.board.value,
            category=card.category,
        )
        for card in cards
    ]
    repository.add(session, version)
    await session.flush()
    deck.current_version_id = version.id
    await session.flush()
    return version


async def mark_version_used(session: AsyncSession, version_id: UUID) -> None:
    """Flag a version as used in a game, so its deck is archived rather than deleted (S-4.4.2).

    ``games`` calls this when a game starts. An unknown id is ignored. Never commits.
    """
    await repository.set_versions_used(session, [version_id])


async def replace_version_cards(
    session: AsyncSession, *, version_id: UUID, cards: Sequence[CardInput]
) -> DeckVersion:
    """Refuse to change a saved version's cards: always raises ``VersionImmutableError``.

    An unknown version is a ``NotFoundError``. Callers wanting a change use :func:`save_version`.
    """
    if await repository.get_version(session, version_id) is None:
        raise NotFoundError("Deck version not found.")
    raise VersionImmutableError(details={"version_id": str(version_id)})


async def deck_ids_for_versions(
    session: AsyncSession, version_ids: Collection[UUID]
) -> dict[UUID, UUID]:
    """The deck id of each known version (one query; none for an empty input)."""
    if not version_ids:
        return {}
    return await repository.deck_ids_of_versions(session, version_ids)


async def deck_names(session: AsyncSession, deck_ids: Collection[UUID]) -> dict[UUID, str]:
    """The name of each known deck, archived ones included (one query; none for empty input)."""
    if not deck_ids:
        return {}
    return await repository.deck_names(session, deck_ids)
