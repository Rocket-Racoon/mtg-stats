"""HTTP layer of the ``games`` domain. Thin: parse, call a service, respond.

``router`` is the REST API under ``/api/v1``. ``socket_router`` is the WebSocket game room
(S-6.3.2), mounted at ``/ws/games/{game_id}`` outside ``/api/v1`` (architecture section 1); its
messages are described in ``app.games.socket_schemas``.
"""

import unicodedata
from datetime import date
from typing import Annotated
from uuid import UUID
from zoneinfo import available_timezones

from fastapi import APIRouter, Body, Depends, Query, Request, WebSocket
from pydantic import AfterValidator

from app.core.auth import CurrentUserDep, optional_bearer_token
from app.core.db import SessionDep
from app.core.paging import PageParams
from app.core.rate_limit import client_ip
from app.core.websocket import SocketSessionsDep, SocketTimingDep
from app.games import services
from app.games.schemas import (
    GameCreate,
    GameHistoryItem,
    GameHistoryPage,
    GameJoin,
    GameJoinOut,
    GameOut,
    GameResultOut,
    GameSeatOut,
    GameSummaryOut,
)
from app.playgroups import services as playgroup_services

router = APIRouter(prefix="/playgroups", tags=["games"])
join_router = APIRouter(prefix="/games", tags=["games"])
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


@join_router.post("/join", summary="Join a game by short code")
async def join_game(
    body: GameJoin,
    request: Request,
    token: Annotated[str | None, Depends(optional_bearer_token)],
    session: SessionDep,
) -> GameJoinOut:
    """Take the next free seat of the game with this code.

    With a user access token the caller is seated under their own account (member of the
    playgroup or not). Without a token, `display_name` creates a guest player and the response
    carries its game-scoped `guest_token`. Sending that token again returns the same seat.

    Errors: 404 `invalid_code`; 409 `spectate_only` (`details.reason` is `table_full` or
    `game_started`) or `player_name_taken`; 422 `display_name_required` or a bad name; 429
    `rate_limited` after 10 failed codes from one IP in a minute, or 20 new guests in an hour.
    """
    joined = await services.join_by_code(
        session,
        code=body.code,
        client_ip=client_ip(request),
        token=token,
        display_name=body.display_name,
    )
    return GameJoinOut.model_validate(joined, from_attributes=True)


HISTORY_DEFAULT_LIMIT = 25
HISTORY_MAX_LIMIT = 100
_FIRST_DATE, _LAST_DATE = date(1970, 1, 1), date(9998, 12, 31)


def _time_zone(name: str) -> str:
    if name not in available_timezones():
        raise ValueError("unknown time zone")
    return name


def _no_control_characters(value: str | None) -> str | None:
    # Postgres JSONB cannot hold NUL, so it must never reach the query.
    if value is not None and any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise ValueError("control characters are not allowed")
    return value


@join_router.get("/history", summary="The playgroup's past games, newest first")
async def game_history(
    *,
    playgroup_id: UUID,
    user: CurrentUserDep,
    session: SessionDep,
    cursor: Annotated[str | None, Query(description="Opaque cursor from `next_cursor`.")] = None,
    limit: Annotated[int, Query(ge=1, le=HISTORY_MAX_LIMIT)] = HISTORY_DEFAULT_LIMIT,
    player_id: UUID | None = None,
    deck_id: UUID | None = None,
    commander: Annotated[
        str | None,
        AfterValidator(_no_control_characters),
        Query(min_length=1, max_length=64, description="A commander's `card_id`."),
    ] = None,
    date_from: Annotated[date | None, Query(ge=_FIRST_DATE, le=_LAST_DATE)] = None,
    date_to: Annotated[date | None, Query(ge=_FIRST_DATE, le=_LAST_DATE)] = None,
    tz: Annotated[
        str,
        AfterValidator(_time_zone),
        Query(description="IANA time zone of `date`, `date_from` and `date_to`."),
    ] = "UTC",
) -> GameHistoryPage:
    """Finished games only; abandoned and running games never appear. Active members only.

    The filters are combined, and each of `player_id`, `deck_id` and `commander` matches a game
    in which any seat satisfies it. `date_from` and `date_to` are both inclusive.

    Errors: 403 `forbidden` (not an active member, or no such playgroup); 422 `invalid_cursor`
    or `validation_error`.
    """
    games, next_cursor = await services.list_history(
        session,
        user_id=user.id,
        playgroup_id=playgroup_id,
        filters=services.HistoryFilters(
            player_id=player_id,
            deck_id=deck_id,
            commander=commander,
            date_from=date_from,
            date_to=date_to,
        ),
        time_zone=tz,
        params=PageParams(cursor=cursor, limit=limit),
    )
    return GameHistoryPage(
        items=[GameHistoryItem.model_validate(game) for game in games], next_cursor=next_cursor
    )


@join_router.get("/{game_id}/summary", summary="The auto-filled results to review")
async def game_summary(
    game_id: UUID, actor: services.GameActorDep, session: SessionDep
) -> GameSummaryOut:
    """The proposed results of a game in `ending`, for the host and seated players (guests too).

    Errors: 404 `not_found` (no such game, or the caller takes no part in it); 409
    `game_not_ending`.
    """
    return GameSummaryOut.model_validate(await services.get_summary(session, actor))


@join_router.get("/{game_id}/result", summary="The saved results of a finished game")
async def game_result(
    game_id: UUID, actor: services.GameActorDep, session: SessionDep
) -> GameResultOut:
    """The saved results, for the players, the host and active members of the playgroup.

    Errors: 404 `not_found` (no such game, or the caller may not see it); 409
    `game_not_finished`.
    """
    return GameResultOut.model_validate(await services.read_result(session, actor))


@socket_router.websocket("/ws/games/{game_id}")
async def game_room(
    websocket: WebSocket, game_id: str, sessions: SocketSessionsDep, timing: SocketTimingDep
) -> None:
    """Join a game's live room; the first message must be ``auth``."""
    await services.serve_game_room(websocket, game_id, sessions=sessions, timing=timing)
