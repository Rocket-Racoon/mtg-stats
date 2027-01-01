"""Join a game by its short code (S-6.2.2).

A signed-in user is seated under their own player; someone without an account gets a guest
player of the game's playgroup and a game-scoped token (S-2.3.2). Taking a seat appends
``seat_joined``, writes the ``game_seats`` row in the same transaction, and publishes the event to
the room after commit. Nothing here commits.

**New guests** are limited per address too, counting every attempt that reaches guest creation.

**Failed attempts** are codes that open no game. Each request is counted before the lookup (so
concurrent guesses cannot slip past the limit) and the count is given back once the code is found.

**Lock order:** the playgroup row (guest creation) before the game row.
"""

from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import ClassVar, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import rate_limit
from app.core import websocket as rooms
from app.core.config import get_settings
from app.core.db import after_commit
from app.core.errors import ConflictError, DomainError, NotFoundError, RateLimitedError
from app.games import repository
from app.games.core import SCHEMA_VERSION, Actor
from app.games.core.contract import MAX_SEATS
from app.games.models import OPEN_STATUSES, SHORT_CODE_LENGTH, Game, GameSeat
from app.games.services.create import SHORT_CODE_ALPHABET, GameStatus
from app.games.services.events import Rejected, append_event
from app.games.services.guest_access import GameActor, authenticate_game_token, issue_guest_token
from app.games.services.submit import event_message
from app.identity import services as identity_services
from app.playgroups import services as playgroup_services


class InvalidJoinCodeError(NotFoundError):
    """No game in the lobby or in progress has this code."""

    code = "invalid_code"
    default_message = "Code not valid"


class SpectateOnlyError(ConflictError):
    """There is no seat for the caller; they may watch instead (S-6.8.1).

    ``details`` is ``{"game_id", "reason"}`` with reason ``table_full`` or ``game_started``.
    """

    code = "spectate_only"
    default_message = "There is no free seat in this game. You can watch it instead."


class DisplayNameRequiredError(DomainError):
    """Someone without an account must give a name."""

    code = "display_name_required"
    status_code = 422
    default_message = "Enter a display name to join as a guest."
    default_headers: ClassVar[dict[str, str] | None] = None


@dataclass(frozen=True)
class Joined:
    """The caller's seat. ``guest_token`` is set only when a new guest was created."""

    game_id: UUID
    player_id: UUID
    seat: int
    status: GameStatus
    last_seq: int
    already_seated: bool
    guest_token: str | None = None
    guest_token_expires_at: datetime | None = None


async def _find_by_code(session: AsyncSession, code: str, client_ip: str) -> Game:
    settings = get_settings()
    counter = rate_limit.key("join", "failed", "ip", client_ip)
    outcome = await rate_limit.acquire(
        [(counter, settings.join_max_failed_per_ip)],
        window_seconds=settings.join_failed_window_seconds,
    )
    if isinstance(outcome, rate_limit.Blocked):
        raise RateLimitedError(retry_after=outcome.retry_after)
    normalized = code.strip().upper()
    # Anything else is no code at all, and may hold what the database rejects (U+0000).
    well_formed = len(normalized) == SHORT_CODE_LENGTH and set(normalized) <= set(
        SHORT_CODE_ALPHABET
    )
    game = await repository.find_open_by_code(session, normalized) if well_formed else None
    if game is None:
        raise InvalidJoinCodeError
    if outcome.counted:
        await rate_limit.give_back([counter])
    return game


def _seat_of(game: Game, player_id: UUID) -> int | None:
    return next(
        (s["seat"] for s in game.state["seats"] if s["player_id"] == str(player_id)),
        None,
    )


def _free_seat(game: Game) -> int:
    """The lowest free seat of a game the caller has no seat in.

    Raises:
        InvalidJoinCodeError: the game closed since the code was looked up.
        SpectateOnlyError: the game has started, or the table is full.
    """
    phase = game.state["phase"]
    if phase not in OPEN_STATUSES:
        raise InvalidJoinCodeError
    taken = {s["seat"] for s in game.state["seats"]}
    free = next((n for n in range(1, MAX_SEATS + 1) if n not in taken), None)
    if phase != "lobby" or free is None:
        reason: Literal["table_full", "game_started"] = (
            "game_started" if phase != "lobby" else "table_full"
        )
        raise SpectateOnlyError(details={"game_id": str(game.id), "reason": reason})
    return free


async def _take_seat(
    session: AsyncSession, game_id: UUID, player_id: UUID, name: str, *, non_member: bool
) -> Joined:
    """Seat the player under the game lock, or return the seat they already have."""
    game = await repository.lock_game(session, game_id)
    if game is None:
        raise InvalidJoinCodeError
    current = _seat_of(game, player_id)
    if current is not None:
        return _joined(game, player_id, current, already_seated=True)
    seat = _free_seat(game)
    result = await append_event(
        session,
        game_id,
        {
            "event_id": str(uuid4()),
            "game_id": str(game_id),
            "type": "seat_joined",
            "payload": {"seat": seat, "player_id": str(player_id), "name": name},
            "on_behalf_of_seat": None,
            "v": SCHEMA_VERSION,
        },
        actor=Actor(kind="player", player_id=str(player_id)),
    )
    if isinstance(result, Rejected):  # checked under the lock, so this is a server bug
        raise RuntimeError(f"seat_joined rejected in game {game_id}: {result.code}")
    repository.add_seat(
        session,
        GameSeat(game_id=game_id, seat=seat, player_id=player_id, non_member=non_member),
    )
    await session.flush()
    after_commit(
        session, partial(rooms.hub.publish, f"game:{game_id}", event_message(result.event))
    )
    return _joined(game, player_id, seat, already_seated=False)


def _joined(game: Game, player_id: UUID, seat: int, *, already_seated: bool) -> Joined:
    return Joined(
        game_id=game.id,
        player_id=player_id,
        seat=seat,
        status=cast(GameStatus, game.state["phase"]),
        last_seq=game.last_seq,
        already_seated=already_seated,
    )


async def _join_as_player(session: AsyncSession, game: Game, actor: GameActor) -> Joined:
    player_id = actor.player_id
    player = None if player_id is None else await identity_services.get_player(session, player_id)
    if player is None:
        raise NotFoundError
    non_member = False
    if actor.user_id is not None:
        membership = await playgroup_services.get_membership(
            session, playgroup_id=game.playgroup_id, user_id=actor.user_id
        )
        non_member = membership is None
    return await _take_seat(session, game.id, player.id, player.display_name, non_member=non_member)


async def _limit_new_guests(client_ip: str) -> None:
    """Count one attempt to create a guest; leaving and rejoining cannot create them endlessly."""
    settings = get_settings()
    outcome = await rate_limit.acquire(
        [(rate_limit.key("join", "guest", "ip", client_ip), settings.join_max_guests_per_ip)],
        window_seconds=settings.join_guest_window_seconds,
    )
    if isinstance(outcome, rate_limit.Blocked):
        raise RateLimitedError(retry_after=outcome.retry_after)


async def _join_as_new_guest(
    session: AsyncSession, game: Game, display_name: str, client_ip: str
) -> Joined:
    _free_seat(game)  # refuse before creating a player; checked again under the lock
    await _limit_new_guests(client_ip)
    guest = await playgroup_services.add_guest_by_code(
        session,
        game.playgroup_id,
        display_name=display_name,
        created_by_id=game.host_player_id,
    )
    joined = await _take_seat(
        session, game.id, guest.player_id, guest.display_name, non_member=False
    )
    token = await issue_guest_token(session, player_id=guest.player_id, game_id=game.id)
    return Joined(
        game_id=joined.game_id,
        player_id=joined.player_id,
        seat=joined.seat,
        status=joined.status,
        last_seq=joined.last_seq,
        already_seated=False,
        guest_token=token.token,
        guest_token_expires_at=token.expires_at,
    )


async def join_by_code(
    session: AsyncSession,
    *,
    code: str,
    client_ip: str,
    token: str | None = None,
    display_name: str | None = None,
) -> Joined:
    """Seat the caller in the open game with ``code``. Flushes; the caller commits.

    ``token`` is a user access token, or the guest token of an earlier join of this game (the
    same guest gets the same seat, and no new token). Without one, ``display_name`` creates a
    guest. Joining again returns the seat already taken, also once the game has started.

    Raises:
        RateLimitedError: too many failed codes, or new guests, from this address (429).
        InvalidJoinCodeError: no lobby or running game has the code (404 ``invalid_code``).
        InvalidTokenError: the token is invalid or expired (401).
        PermissionDeniedError: a guest token of another game (403).
        DisplayNameRequiredError: no token and no name (422).
        InvalidDisplayNameError: the guest name breaks the display-name rules (422).
        PlayerNameTakenError: a member or guest of the playgroup has the name (409).
        SpectateOnlyError: the table is full or the game has started (409).
    """
    game = await _find_by_code(session, code, client_ip)
    if token is not None:
        actor = await authenticate_game_token(session, game.id, token)
        return await _join_as_player(session, game, actor)
    if display_name is None:
        raise DisplayNameRequiredError
    return await _join_as_new_guest(session, game, display_name, client_ip)
