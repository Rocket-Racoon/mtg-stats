"""Confirmed results (S-6.7.4): written with ``game_ended``, read through DTOs.

Other domains read results only through :func:`get_game_result` and :func:`list_results`.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError
from app.core.jobs import enqueue_after_commit
from app.decks import services as deck_services
from app.games import repository
from app.games.core import GameState, Settings
from app.games.core.contract import TrustMode
from app.games.models import Game, GameSeat
from app.games.services.events import StoredEvent, read_events_since
from app.games.services.guest_access import GameActor
from app.games.services.summary import SeatResult, duration_seconds, timeline
from app.playgroups import services as playgroup_services

REFRESH_STATS_JOB = "stats.refresh_game_stats"
RECOMPUTE_LEAGUES_JOB = "leagues.recompute_for_game"


class GameNotFinishedError(ConflictError):
    """The game has no saved results."""

    code = "game_not_finished"
    default_message = "This game has no saved results."


@dataclass(frozen=True)
class ResultCommander:
    """A commander as it was played."""

    card_id: str | None
    name: str


@dataclass(frozen=True)
class SeatResultInfo:
    """One seat's saved result; guests and non-members are seats like any other."""

    seat: int
    player_id: UUID | None
    name: str
    non_member: bool
    placement: int
    result: SeatResult
    seat_position: int
    elimination_reason: str
    eliminated_by_seat: int | None
    eliminated_round: int | None
    deck_version_id: UUID | None
    commanders: tuple[ResultCommander, ...]


@dataclass(frozen=True)
class GameResult:
    """A finished game's saved results. Empty strings mean "none"."""

    game_id: UUID
    playgroup_id: UUID
    started_at: datetime | None
    ended_at: datetime
    round_count: int
    duration_seconds: int
    no_winner: bool
    win_condition: str
    win_condition_note: str
    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    trust_mode: TrustMode
    seats: tuple[SeatResultInfo, ...]


@dataclass(frozen=True)
class ResultFilters:
    """Narrow :func:`list_results`; ``ended_from`` is inclusive, ``ended_before`` exclusive."""

    player_id: UUID | None = None
    ended_from: datetime | None = None
    ended_before: datetime | None = None


def _uuid_or_none(value: str | None) -> UUID | None:
    try:
        return None if value is None else UUID(value)
    except ValueError:  # the reducer takes any string
        return None


def _positions(state: GameState) -> dict[int, int]:
    """Each seat's turn position: 1 for the first player, then along the final order (D9)."""
    order = state.order
    start = order.index(state.first_seat) if state.first_seat in order else 0
    return {seat: (index - start) % len(order) + 1 for index, seat in enumerate(order)}


async def save_results(
    session: AsyncSession, game_id: UUID, state: GameState, event: StoredEvent
) -> None:
    """Write the results of an accepted ``game_ended`` in the caller's transaction.

    ``state`` is the state after ``event``; its payload has the placements the reducer validated.
    Never commits. The stats and league jobs are enqueued after the commit.
    """
    game = await repository.get_game(session, game_id)
    if game is None:  # the caller has just appended to it
        raise NotFoundError("Game not found.")
    events = await read_events_since(session, game_id, 0)
    ranking: dict[int, dict[str, Any]] = {
        entry["seat"]: entry for entry in event.payload["summary"]["seats"]
    }
    positions = _positions(state)
    rows = {row.seat: row for row in await repository.seats_of(session, [game_id])}
    version_ids = [v for s in state.seats if (v := _uuid_or_none(s.deck_version_id)) is not None]
    deck_ids = await deck_services.deck_ids_for_versions(session, version_ids)
    for seat in state.seats:
        row = rows.get(seat.seat)
        if row is None:
            row = GameSeat(game_id=game_id, seat=seat.seat, player_id=_uuid_or_none(seat.player_id))
            repository.add_seat(session, row)
        row.placement = ranking[seat.seat]["placement"]
        row.result = ranking[seat.seat]["result"]
        row.seat_position = positions[seat.seat]
        row.elimination_reason = seat.elimination_reason or ""
        row.eliminated_by_seat = seat.eliminated_by
        row.eliminated_round = seat.eliminated_round
        row.deck_version_id = _uuid_or_none(seat.deck_version_id)
        row.deck_id = None if row.deck_version_id is None else deck_ids.get(row.deck_version_id)
        row.commanders = [c.model_dump(mode="json") for c in seat.commanders]
    game.ended_at = datetime.fromisoformat(event.ts)
    game.round_count = state.round
    game.duration_seconds = duration_seconds(state.started_at, timeline(state, events).ending_since)
    game.no_winner = state.no_winner
    game.win_condition = state.win_condition or ""
    game.win_condition_note = "" if state.no_winner else state.win_condition_note
    await session.flush()
    for job in (REFRESH_STATS_JOB, RECOMPUTE_LEAGUES_JOB):
        enqueue_after_commit(session, job, game_id=str(game_id))


def _to_result(game: Game, rows: Sequence[GameSeat]) -> GameResult:
    names = {s["seat"]: s["name"] for s in game.state.get("seats", [])}
    settings = Settings.model_validate(game.state["settings"])
    started_at = game.state.get("started_at")
    return GameResult(
        game_id=game.id,
        playgroup_id=game.playgroup_id,
        started_at=None if started_at is None else datetime.fromisoformat(started_at),
        ended_at=cast(datetime, game.ended_at),
        round_count=cast(int, game.round_count),
        duration_seconds=cast(int, game.duration_seconds),
        no_winner=game.no_winner,
        win_condition=game.win_condition,
        win_condition_note=game.win_condition_note,
        starting_life=settings.starting_life,
        commander_damage_threshold=settings.commander_damage_threshold,
        poison_threshold=settings.poison_threshold,
        trust_mode=settings.trust_mode,
        seats=tuple(
            SeatResultInfo(
                seat=row.seat,
                player_id=row.player_id,
                name=names.get(row.seat, ""),
                non_member=row.non_member,
                placement=cast(int, row.placement),
                result=cast(SeatResult, row.result),
                seat_position=cast(int, row.seat_position),
                elimination_reason=row.elimination_reason,
                eliminated_by_seat=row.eliminated_by_seat,
                eliminated_round=row.eliminated_round,
                deck_version_id=row.deck_version_id,
                commanders=tuple(ResultCommander(**c) for c in row.commanders),
            )
            for row in rows
        ),
    )


async def _with_seats(session: AsyncSession, games: Sequence[Game]) -> list[GameResult]:
    rows: dict[UUID, list[GameSeat]] = {game.id: [] for game in games}
    for row in await repository.seats_of(session, list(rows)):
        rows[row.game_id].append(row)
    return [_to_result(game, rows[game.id]) for game in games]


def _has_results(game: Game) -> bool:
    return game.status == "finished" and game.ended_at is not None


async def get_game_result(session: AsyncSession, game_id: UUID) -> GameResult | None:
    """The saved results of the game, or ``None`` when there is none (unknown or unfinished)."""
    game = await repository.get_game(session, game_id)
    if game is None or not _has_results(game):
        return None
    return (await _with_seats(session, [game]))[0]


async def list_results(
    session: AsyncSession, playgroup_id: UUID, filters: ResultFilters | None = None
) -> list[GameResult]:
    """The playgroup's finished games, oldest first, with their seats (two queries)."""
    filters = filters or ResultFilters()
    games = await repository.finished_games(
        session,
        playgroup_id,
        player_id=filters.player_id,
        ended_from=filters.ended_from,
        ended_before=filters.ended_before,
    )
    return await _with_seats(session, [game for game in games if _has_results(game)])


async def finished_game_ids(
    session: AsyncSession, *, after: UUID | None = None, limit: int
) -> list[UUID]:
    """Ids of finished games of every playgroup, ascending, past ``after`` (keyset)."""
    return await repository.finished_game_ids(session, after=after, limit=limit)


async def read_result(session: AsyncSession, actor: GameActor) -> GameResult:
    """The results for someone who played or hosted the game, or an active playgroup member.

    Raises:
        NotFoundError: there is no such game, or the caller may not see it.
        GameNotFinishedError: the game has no saved results.
    """
    game = await repository.get_game(session, actor.game_id)
    if game is None:
        raise NotFoundError("Game not found.")
    took_part = actor.player_id is not None and (
        (actor.kind == "user" and actor.player_id == game.host_player_id)
        or any(s.get("player_id") == str(actor.player_id) for s in game.state.get("seats", []))
    )
    if not took_part:
        member = actor.user_id is not None and await playgroup_services.get_membership(
            session, playgroup_id=game.playgroup_id, user_id=actor.user_id
        )
        if not member:
            raise NotFoundError("Game not found.")
    result = await get_game_result(session, actor.game_id)
    if result is None:
        raise GameNotFinishedError
    return result
