"""HTTP layer of the ``games`` domain. Thin: parse, call a service, respond.

``router`` is the REST API under ``/api/v1``. ``socket_router`` is the WebSocket game room
(S-6.3.2), mounted at ``/ws/games/{game_id}`` outside ``/api/v1`` (architecture section 1); its
messages are described in ``app.games.socket_schemas``.
"""

from typing import Annotated

from fastapi import APIRouter, Body, WebSocket

from app.core.db import SessionDep
from app.core.websocket import SocketSessionsDep, SocketTimingDep
from app.games import services
from app.games.schemas import GameCreate, GameOut, GameSeatOut
from app.playgroups import services as playgroup_services

router = APIRouter(prefix="/playgroups", tags=["games"])
socket_router = APIRouter()


@router.post("/{playgroup_id}/games", summary="Create a game", status_code=201)
async def create_game(
    playgroup_id: str,
    access: playgroup_services.MemberDep,
    session: SessionDep,
    body: Annotated[GameCreate | None, Body()] = None,
) -> GameOut:
    """Create a game in the lobby; the caller is its host. Any active member may.

    The body is optional. `starting_life` is 1-999 and both thresholds 1-99 (defaults: the
    playgroup's, 40 / 21 / 10), `trust_mode` is `casual` (default) or `strict`, and `take_seat`
    (default true) seats the host in seat 1. A value out of range is 422 `validation_error`,
    naming the field. A non-member, a former member or an unknown playgroup gets 404.
    """
    body = body or GameCreate()
    game = await services.create_game(
        session,
        access,
        starting_life=body.starting_life,
        commander_damage_threshold=body.commander_damage_threshold,
        poison_threshold=body.poison_threshold,
        trust_mode=body.trust_mode,
        take_seat=body.take_seat,
    )
    return GameOut(
        id=game.id,
        playgroup_id=game.playgroup_id,
        status=game.status,
        short_code=game.short_code,
        host_player_id=game.host_player_id,
        starting_life=game.starting_life,
        commander_damage_threshold=game.commander_damage_threshold,
        poison_threshold=game.poison_threshold,
        trust_mode=game.trust_mode,
        seats=[GameSeatOut(seat=s.seat, player_id=s.player_id, name=s.name) for s in game.seats],
        last_seq=game.last_seq,
        created_at=game.created_at,
    )


@socket_router.websocket("/ws/games/{game_id}")
async def game_room(
    websocket: WebSocket, game_id: str, sessions: SocketSessionsDep, timing: SocketTimingDep
) -> None:
    """Join a game's live room; the first message must be ``auth``."""
    await services.serve_game_room(websocket, game_id, sessions=sessions, timing=timing)
