"""The playgroup's game history (S-7.3.1): finished games, newest first, keyset paged.

A request runs four queries whatever the page size: the games with their seats, the players (with
the caller's own), their memberships of the playgroup and the deck names.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import PermissionDeniedError
from app.core.paging import PageParams, Sort, SortKey, paginate
from app.decks import services as deck_services
from app.games import repository
from app.games.core import Settings
from app.games.models import Game, GameSeat
from app.games.services.results import ResultCommander
from app.games.services.summary import SeatResult
from app.identity import services as identity_services
from app.playgroups import services as playgroup_services

HistoryCommander = ResultCommander

# ``history_games`` selects no row with a null ``ended_at``.
_NEWEST_FIRST = Sort(
    (
        SortKey(Game.ended_at, descending=True, null_excluded=True),
        SortKey(Game.id, descending=True),
    )
)


@dataclass(frozen=True)
class HistoryFilters:
    """Narrow :func:`list_history`; both dates are inclusive, in the request's time zone."""

    player_id: UUID | None = None
    deck_id: UUID | None = None
    commander: str | None = None
    date_from: date | None = None
    date_to: date | None = None


@dataclass(frozen=True)
class HistoryPlayer:
    """Who sat in a seat, with the current name."""

    player_id: UUID | None
    display_name: str
    is_guest: bool
    is_former_member: bool


@dataclass(frozen=True)
class HistoryDeck:
    """The deck version a seat played."""

    deck_id: UUID
    version_id: UUID
    name: str


@dataclass(frozen=True)
class HistorySeat:
    """One seat of a past game."""

    seat: int
    player: HistoryPlayer
    deck: HistoryDeck | None
    commanders: tuple[HistoryCommander, ...]
    placement: int
    result: SeatResult


@dataclass(frozen=True)
class HistoryGame:
    """One finished game of the history list."""

    game_id: UUID
    ended_at: datetime
    date: date
    duration_seconds: int
    rounds: int
    pod_size: int
    no_winner: bool
    win_condition: str
    win_condition_note: str | None
    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    amended: bool
    seats: tuple[HistorySeat, ...]


def _start_of(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)


async def list_history(
    session: AsyncSession,
    *,
    user_id: UUID,
    playgroup_id: UUID,
    filters: HistoryFilters,
    time_zone: str,
    params: PageParams,
) -> tuple[list[HistoryGame], str | None]:
    """One page of the playgroup's finished games and the cursor of the next one.

    ``time_zone`` is an IANA name: it decides each game's ``date`` and the day boundaries of the
    date filters.

    Raises:
        PermissionDeniedError: the user is not an active member (an unknown playgroup included).
        InvalidCursorError: the cursor is malformed.
    """
    zone = ZoneInfo(time_zone)
    statement = repository.history_games(
        playgroup_id,
        player_id=filters.player_id,
        deck_id=filters.deck_id,
        commander=filters.commander,
        ended_from=None if filters.date_from is None else _start_of(filters.date_from, zone),
        ended_before=None
        if filters.date_to is None
        else _start_of(filters.date_to + timedelta(days=1), zone),
    )
    # Read before the access check (which needs the seated players' ids to stay within the query
    # budget); nothing is returned unless the check passes.
    games, next_cursor = await paginate(session, statement, _NEWEST_FIRST, params)
    rows = [row for game in games for row in game.seats]
    own_id, players = await identity_services.get_players_and_own(
        session, {row.player_id for row in rows if row.player_id is not None}, user_id
    )
    if own_id is None:
        raise PermissionDeniedError
    standing = await playgroup_services.membership_standing(
        session, playgroup_id=playgroup_id, player_ids=players.keys()
    )
    if own_id not in standing.active:
        raise PermissionDeniedError
    deck_names = await deck_services.deck_names(
        session, {row.deck_id for row in rows if row.deck_id is not None}
    )

    def seat_of(row: GameSeat, snapshot_name: str) -> HistorySeat:
        player = None if row.player_id is None else players.get(row.player_id)
        deck = None
        if row.deck_id is not None and row.deck_version_id is not None:
            name = deck_names.get(row.deck_id)
            if name is not None:
                deck = HistoryDeck(row.deck_id, row.deck_version_id, name)
        return HistorySeat(
            seat=row.seat,
            player=HistoryPlayer(
                player_id=row.player_id,
                display_name=snapshot_name if player is None else player.display_name,
                is_guest=player is not None and player.is_guest,
                is_former_member=row.player_id in standing.former,
            ),
            deck=deck,
            commanders=tuple(HistoryCommander(**c) for c in row.commanders),
            placement=cast(int, row.placement),
            result=cast(SeatResult, row.result),
        )

    def game_of(game: Game) -> HistoryGame:
        names = {s["seat"]: s["name"] for s in game.state.get("seats", [])}
        settings = Settings.model_validate(game.state["settings"])
        ended_at = cast(datetime, game.ended_at)
        return HistoryGame(
            game_id=game.id,
            ended_at=ended_at,
            date=ended_at.astimezone(zone).date(),
            duration_seconds=cast(int, game.duration_seconds),
            rounds=cast(int, game.round_count),
            pod_size=len(game.seats),
            no_winner=game.no_winner,
            win_condition=game.win_condition,
            win_condition_note=None if game.no_winner else game.win_condition_note,
            starting_life=settings.starting_life,
            commander_damage_threshold=settings.commander_damage_threshold,
            poison_threshold=settings.poison_threshold,
            amended=False,  # results cannot be amended until S-6.7.6
            seats=tuple(seat_of(row, names.get(row.seat, "")) for row in game.seats),
        )

    return [game_of(game) for game in games], next_cursor
