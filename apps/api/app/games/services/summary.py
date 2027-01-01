"""The auto-filled game summary (S-6.7.2): what the host reviews before saving the results.

Everything comes from the game's state and its log. Reverted and voided events are ignored,
because the state already excludes them and the walk over the log skips them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, NotFoundError
from app.games import repository
from app.games.core import (
    ApplyError,
    GameState,
    Seat,
    Settings,
    apply,
    drawing_seats,
    initial_state,
)
from app.games.core.contract import EliminationReason, WinCondition
from app.games.services.events import StoredEvent, get_snapshot, read_events_since
from app.games.services.guest_access import GameActor
from app.games.services.permissions import role_of

SeatResult = Literal["win", "loss", "draw"]


class GameNotEndingError(ConflictError):
    """There is a summary to review only while the game is ``ending``."""

    code = "game_not_ending"
    default_message = "This game is not waiting for its results to be confirmed."


@dataclass(frozen=True)
class SummarySeat:
    """One seat of the summary."""

    seat: int
    player_id: str | None
    name: str
    placement: int
    result: SeatResult
    elimination_reason: EliminationReason | None
    eliminated_by: int | None
    eliminated_round: int | None


@dataclass(frozen=True)
class GameSummary:
    """The proposed results; ``game_ended`` takes the same fields, as the host confirms them."""

    no_winner: bool
    winner_seat: int | None
    win_condition: WinCondition | None
    win_condition_note: str
    round_count: int
    turn_count: int
    duration_seconds: int
    settings: Settings
    seats: tuple[SummarySeat, ...]


@dataclass(frozen=True)
class Timeline:
    """When the effective log (without reverted and voided events) reached the ``ending`` phase."""

    ending_since: str | None
    """``ts`` of the event that started the latest ``ending`` stretch."""


def timeline(state: GameState, events: Sequence[StoredEvent]) -> Timeline:
    """Walk the log that produced ``state`` and find the start of its ``ending`` phase."""
    skipped = {*state.reverted, *state.voided}
    current = initial_state(state.game_id)
    since: str | None = None
    for event in events:
        if event.seq in skipped or event.type == "event_reverted":
            current = current.model_copy(update={"last_seq": event.seq})
            continue
        result = apply(current, event.to_wire())
        if isinstance(result, ApplyError):  # a damaged log
            raise RuntimeError(f"game {state.game_id}: the stored log cannot be replayed")
        current = result.state
        if current.phase in ("lobby", "active"):
            since = None
        elif current.phase == "ending" and since is None:
            since = event.ts
    return Timeline(ending_since=since)


def duration_seconds(started_at: str | None, ending_since: str | None) -> int:
    """Whole seconds from ``game_started`` to the start of ``ending``."""
    if started_at is None or ending_since is None:
        return 0
    delta = datetime.fromisoformat(ending_since) - datetime.fromisoformat(started_at)
    return max(0, int(delta.total_seconds()))


def _placements(state: GameState) -> dict[int, int]:
    """Competition ranking: the winner or drawing seats 1st, then reverse elimination order."""
    first = set(drawing_seats(state))
    if not state.no_winner and state.winner_seat is not None:
        first = {state.winner_seat}

    def rank(seat: Seat) -> float:
        if seat.seat in first:
            return float("inf")
        # A seat still standing outlasted every eliminated one; those all share a place.
        if seat.eliminated_at_seq is None:
            return float(state.last_seq + 1)
        return float(seat.eliminated_at_seq)

    ranks = {seat.seat: rank(seat) for seat in state.seats}
    return {seat: 1 + sum(other > mine for other in ranks.values()) for seat, mine in ranks.items()}


def _win_condition(state: GameState, events: Sequence[StoredEvent]) -> WinCondition | None:
    """The proposed D5 code: the host's request, else what the last elimination was."""
    if state.no_winner:
        return None
    if state.win_condition is not None:
        return state.win_condition
    out = [s for s in state.seats if s.eliminated_at_seq is not None]
    if not out:
        return None
    last_seq = max(cast(int, s.eliminated_at_seq) for s in out)
    last = next(s for s in out if s.eliminated_at_seq == last_seq)
    match last.elimination_reason:
        case "commander_damage":
            return "commander_damage"
        case "poison":
            return "poison"
        case "life":
            drained = any(e.seq == last_seq and e.type in ("drain", "group_drain") for e in events)
            return "life_drain" if drained else "combat_damage"
        case "declared":
            return last.elimination_cause or "last_standing"
        case _:  # "Concession" only when every opponent conceded
            opponents = [s for s in state.seats if s.seat != state.winner_seat]
            conceded = all(s.elimination_reason == "concession" for s in opponents)
            return "concession" if conceded else "last_standing"


def summarize(state: GameState, events: Sequence[StoredEvent]) -> GameSummary:
    """The summary of an ``ending`` game from its state and whole log. Pure."""
    placements = _placements(state)
    seats = tuple(
        SummarySeat(
            seat=s.seat,
            player_id=s.player_id,
            name=s.name,
            placement=placements[s.seat],
            result=("loss" if placements[s.seat] != 1 else "draw" if state.no_winner else "win"),
            elimination_reason=s.elimination_reason,
            eliminated_by=s.eliminated_by,
            eliminated_round=s.eliminated_round,
        )
        for s in state.seats
    )
    condition = _win_condition(state, events)
    return GameSummary(
        no_winner=state.no_winner,
        winner_seat=None if state.no_winner else state.winner_seat,
        win_condition=condition,
        win_condition_note="" if condition is None else state.win_condition_note,
        round_count=state.round,
        turn_count=state.turn,
        duration_seconds=duration_seconds(state.started_at, timeline(state, events).ending_since),
        settings=state.settings,
        seats=seats,
    )


async def build_summary(session: AsyncSession, game_id: UUID) -> GameSummary:
    """The summary of the game, without locking it.

    Raises:
        NotFoundError: there is no game ``game_id``.
        GameNotEndingError: the game is not in ``ending``.
    """
    state, last_seq = await get_snapshot(session, game_id)
    if state.phase != "ending":
        raise GameNotEndingError
    events = await read_events_since(session, game_id, 0, last_seq)
    return summarize(state, events)


async def get_summary(session: AsyncSession, actor: GameActor) -> GameSummary:
    """The summary for the host or a seated player of the actor's game; anyone else gets a 404.

    Raises:
        NotFoundError: there is no such game, or the caller takes no part in it.
        GameNotEndingError: the game is not in ``ending``.
    """
    game = await repository.get_game(session, actor.game_id)
    if game is None:
        raise NotFoundError("Game not found.")
    state, _ = await get_snapshot(session, actor.game_id)
    role, _seat = role_of(state, game.host_player_id, actor.player_id, is_user=actor.kind == "user")
    if role == "spectator":
        raise NotFoundError("Game not found.")
    return await build_summary(session, actor.game_id)
