"""Create a game in a playgroup (S-6.2.1).

The game row, its ``game_created`` event (seq 1), the host's ``seat_joined`` event and seat row are
written in the caller's transaction, so the log and the snapshot start together. Nothing here
commits.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import uuid7
from app.games import repository
from app.games.core import SCHEMA_VERSION, Actor, initial_state
from app.games.core.contract import TrustMode
from app.games.models import SHORT_CODE_LENGTH, Game, GameSeat
from app.games.services.events import Rejected, append_event
from app.identity import services as identity_services
from app.playgroups import services as playgroup_services

# No look-alikes: no 0, O, 1, I or L (S-6.2.2).
SHORT_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
SHORT_CODE_CONSTRAINT = "uq_games_short_code_open"
_CODE_ATTEMPTS = 5

GameStatus = Literal["lobby", "active", "ending", "finished", "abandoned"]


@dataclass(frozen=True)
class SeatInfo:
    """A taken seat."""

    seat: int
    player_id: UUID
    name: str


@dataclass(frozen=True)
class GameInfo:
    """A game as its creator sees it."""

    id: UUID
    playgroup_id: UUID
    status: GameStatus
    short_code: str
    host_player_id: UUID
    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    trust_mode: TrustMode
    seats: tuple[SeatInfo, ...]
    last_seq: int
    created_at: datetime


def generate_short_code() -> str:
    """A random join code of :data:`SHORT_CODE_LENGTH` characters."""
    return "".join(secrets.choice(SHORT_CODE_ALPHABET) for _ in range(SHORT_CODE_LENGTH))


async def _insert_game(session: AsyncSession, playgroup_id: UUID, host_player_id: UUID) -> Game:
    """Insert the empty game row, drawing a new code when an open game already has it."""
    for attempt in range(1, _CODE_ATTEMPTS + 1):
        game_id = uuid7()
        game = Game(
            id=game_id,
            playgroup_id=playgroup_id,
            host_player_id=host_player_id,
            short_code=generate_short_code(),
            state=initial_state(str(game_id)).to_json_value(),
            last_seq=0,
        )
        try:
            async with session.begin_nested():
                repository.add_game(session, game)
                await session.flush()
        except IntegrityError as exc:
            name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if name != SHORT_CODE_CONSTRAINT or attempt == _CODE_ATTEMPTS:
                raise
            continue
        return game
    raise AssertionError("unreachable")  # pragma: no cover


async def _append(
    session: AsyncSession, game_id: UUID, actor: Actor, type_: str, payload: dict[str, Any]
) -> None:
    submission = {
        "event_id": str(uuid4()),
        "game_id": str(game_id),
        "type": type_,
        "payload": payload,
        "on_behalf_of_seat": None,
        "v": SCHEMA_VERSION,
    }
    result = await append_event(session, game_id, submission, actor=actor)
    if isinstance(result, Rejected):  # the input was validated, so this is a server bug
        raise RuntimeError(f"{type_} rejected while creating game {game_id}: {result.code}")


async def create_game(
    session: AsyncSession,
    access: playgroup_services.MembershipInfo,
    *,
    starting_life: int | None = None,
    commander_damage_threshold: int | None = None,
    poison_threshold: int | None = None,
    trust_mode: TrustMode = "casual",
    take_seat: bool = True,
) -> GameInfo:
    """Create a game in the lobby, hosted by the caller. Flushes; the caller commits.

    ``access`` is the caller's active membership (``require_member``), which is the permission
    check. A setting left ``None`` takes the playgroup's default (``game_defaults``). With
    ``take_seat`` the host sits in seat 1; otherwise they only control the game. Ranges are
    checked by the request schema and again by the reducer.
    """
    defaults = await playgroup_services.game_defaults(session, access.playgroup_id)
    settings: dict[str, Any] = {
        "starting_life": defaults.starting_life if starting_life is None else starting_life,
        "commander_damage_threshold": (
            defaults.commander_damage_threshold
            if commander_damage_threshold is None
            else commander_damage_threshold
        ),
        "poison_threshold": (
            defaults.poison_threshold if poison_threshold is None else poison_threshold
        ),
        "trust_mode": trust_mode,
    }
    host_id = access.player_id
    game = await _insert_game(session, access.playgroup_id, host_id)
    actor = Actor(kind="player", player_id=str(host_id))
    await _append(session, game.id, actor, "game_created", {"settings": settings})

    seats: tuple[SeatInfo, ...] = ()
    if take_seat:
        player = await identity_services.get_player(session, host_id)
        if player is None:  # a membership always has a player
            raise RuntimeError(f"player {host_id} of a membership does not exist")
        await _append(
            session,
            game.id,
            actor,
            "seat_joined",
            {"seat": 1, "player_id": str(host_id), "name": player.display_name},
        )
        repository.add_seat(session, GameSeat(game_id=game.id, seat=1, player_id=host_id))
        await session.flush()
        seats = (SeatInfo(seat=1, player_id=host_id, name=player.display_name),)

    return GameInfo(
        id=game.id,
        playgroup_id=game.playgroup_id,
        status=cast(GameStatus, game.status),
        short_code=game.short_code,
        host_player_id=host_id,
        starting_life=game.starting_life,
        commander_damage_threshold=game.commander_damage_threshold,
        poison_threshold=game.poison_threshold,
        trust_mode=cast(TrustMode, game.trust_mode),
        seats=seats,
        last_seq=game.last_seq,
        created_at=game.created_at,
    )
