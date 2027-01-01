"""Building the per-seat facts from the saved results (S-7.1.1).

A game's facts are always replaced as a whole (delete-and-insert in one transaction), so the
incremental job, a retry and the full rebuild all give the same rows.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cards import services as card_services
from app.core.db import get_sessionmaker
from app.core.jobs import RetryableJobError
from app.decks import services as deck_services
from app.games import services as game_services
from app.identity import services as identity_services
from app.stats import repository
from app.stats.models import GameSeatFact

logger = logging.getLogger(__name__)

REBUILD_BATCH_SIZE = 500
"""Game ids read at a time by :func:`rebuild_stats`."""
_COLORS = "WUBRG"
_NAME_KEY_LENGTH = 100  # keeps the indexed key small; the reducer does not limit names


def _uuid_or_none(value: str | None) -> UUID | None:
    try:
        return None if value is None else UUID(value)
    except ValueError:  # the log takes any string
        return None


def commander_key(commanders: Sequence[game_services.ResultCommander]) -> str:
    """One key per commander or pair, whatever order the partners were entered in."""
    parts: list[str] = []
    for commander in commanders:
        card_id = _uuid_or_none(commander.card_id)
        name = commander.name.strip().casefold()[:_NAME_KEY_LENGTH]
        if card_id is not None:
            parts.append(str(card_id))
        elif name:
            parts.append(f"name:{name}")
    return "+".join(sorted(parts))


def color_identity(
    commanders: Sequence[game_services.ResultCommander],
    identities: dict[UUID, tuple[str, ...]],
) -> str:
    """The union of the commanders' identities; ``""`` when any of them is not a known card."""
    entered = [c for c in commanders if c.card_id is not None or c.name.strip()]
    union: set[str] = set()
    for commander in entered:
        card_id = _uuid_or_none(commander.card_id)
        if card_id is None or card_id not in identities:
            return ""  # a partial union would be a wrong identity
        union.update(identities[card_id])
    if not entered:
        return ""
    return "".join(color for color in _COLORS if color in union) or "C"


async def _build(session: AsyncSession, result: game_services.GameResult) -> list[GameSeatFact]:
    players = await identity_services.get_players(
        session, [s.player_id for s in result.seats if s.player_id is not None]
    )
    decks = await deck_services.deck_ids_for_versions(
        session, [s.deck_version_id for s in result.seats if s.deck_version_id is not None]
    )
    card_ids = {
        card_id
        for seat in result.seats
        for c in seat.commanders
        if (card_id := _uuid_or_none(c.card_id)) is not None
    }
    identities = await card_services.get_color_identities(session, card_ids)
    facts = []
    for seat in result.seats:
        player = None if seat.player_id is None else players.get(seat.player_id)
        facts.append(
            GameSeatFact(
                game_id=result.game_id,
                seat=seat.seat,
                playgroup_id=result.playgroup_id,
                player_id=seat.player_id,
                is_guest=player is not None and player.is_guest,
                deck_id=None if seat.deck_version_id is None else decks.get(seat.deck_version_id),
                deck_version_id=seat.deck_version_id,
                commander_key=commander_key(seat.commanders),
                color_identity=color_identity(seat.commanders, identities),
                seat_position=seat.seat_position,
                pod_size=len(result.seats),
                placement=seat.placement,
                result=seat.result,
                won=seat.result == "win",
                drew=seat.result == "draw",
                no_winner=result.no_winner,
                round_count=result.round_count,
                duration_seconds=result.duration_seconds,
                started_at=result.started_at,
                ended_at=result.ended_at,
                starting_life=result.starting_life,
                commander_damage_threshold=result.commander_damage_threshold,
                poison_threshold=result.poison_threshold,
            )
        )
    return facts


async def refresh_game_facts(session: AsyncSession, game_id: UUID) -> int:
    """Replace the game's facts in the caller's transaction and return how many it now has.

    A game without saved results (unknown, in progress or abandoned) ends up with none. Never
    commits.
    """
    # Lock first, read second: a concurrent refresh cannot then write back an older result.
    await repository.lock_game_facts(session, game_id)
    result = await game_services.get_game_result(session, game_id)
    await repository.delete_game_facts(session, game_id)
    if result is None:
        return 0
    facts = await _build(session, result)
    repository.add_facts(session, facts)
    await session.flush()
    return len(facts)


async def refresh_game_stats_job(ctx: dict[str, Any], game_id: str) -> int:
    """The ``stats.refresh_game_stats`` job: refresh one game's facts and commit."""
    try:
        async with get_sessionmaker()() as session:
            count = await refresh_game_facts(session, UUID(game_id))
            await session.commit()
    except (OperationalError, InterfaceError) as exc:  # unreachable, restarting or disconnected
        raise RetryableJobError("database unavailable") from exc
    return count


@dataclass(frozen=True)
class RebuildReport:
    """What :func:`rebuild_stats` did."""

    games: int
    rows: int
    failed: tuple[UUID, ...]


async def rebuild_stats(
    factory: async_sessionmaker[Any] | Callable[[], Any] | None = None,
    *,
    batch_size: int = REBUILD_BATCH_SIZE,
) -> RebuildReport:
    """Recompute every game's facts, one transaction per game.

    Covers every finished game, then any other game that still has facts (they are removed). A
    game that fails is logged and reported; the rest are still rebuilt.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    open_session = factory or get_sessionmaker()
    seen: set[UUID] = set()
    failed: list[UUID] = []
    rows = 0
    sources: tuple[Callable[..., Awaitable[list[UUID]]], ...] = (
        game_services.finished_game_ids,
        repository.game_ids_with_facts,
    )
    for source in sources:
        after: UUID | None = None
        while True:
            async with open_session() as session:
                batch = await source(session, after=after, limit=batch_size)
            if not batch:
                break
            after = batch[-1]
            for game_id in (g for g in batch if g not in seen):
                seen.add(game_id)
                try:
                    async with open_session() as session:
                        count = await refresh_game_facts(session, game_id)
                        await session.commit()
                    rows += count
                except Exception as exc:
                    # No str(exc): a database error would echo the row values.
                    logger.error(
                        "stats.rebuild_failed game_id=%s type=%s", game_id, type(exc).__name__
                    )
                    failed.append(game_id)
    return RebuildReport(games=len(seen), rows=rows, failed=tuple(failed))
