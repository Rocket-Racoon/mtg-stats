"""Who may join a game's WebSocket room, and what they are told (S-6.3.2).

The generic protocol (handshake, heartbeat, expiry, presence) is ``app.core.websocket``. This
module is its authenticator for games:

1. the token is a user access token or a guest token (``authenticate_game_token``), else 4401; a
   guest token for another game is 4403;
2. the game exists, else 4404;
3. the caller is the host (``host``) or sits at a seat (``player``), else 4403.

The host is whoever created the game: the actor of ``game_created``, the first event of the log.
Playgroup membership alone does not admit anyone. The ``spectator`` role of the protocol is
granted by the watch flow of S-6.8.1, which does not exist yet.

Roles and seats are as of ``auth``. A handler that acts on a message must check them again.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import WebSocket

from app.core import websocket as rooms
from app.core.auth import InvalidTokenError, decode_guest_token, decode_token
from app.core.errors import NotFoundError, PermissionDeniedError
from app.core.logging import log_context
from app.games.core import WireParseError, loads_wire
from app.games.schemas import PresenceEntry, RoomRole, Welcome
from app.games.services.events import get_snapshot, read_events_since
from app.games.services.guest_access import (
    GameActor,
    authenticate_game_token,
    guest_access_deadline,
)


def _check_token_without_game(token: str) -> None:
    """For a path that is no game id: still answer a bad token with 4401, not 4404."""
    try:
        try:
            decode_token(token, expected_type="access")
        except InvalidTokenError:
            decode_guest_token(token)
    except InvalidTokenError:
        raise rooms.SocketRejectedError(rooms.CLOSE_UNAUTHENTICATED) from None


async def _host_player_id(sessions: rooms.SessionOpener, game_id: UUID) -> str | None:
    async with sessions() as session:
        first = await read_events_since(session, game_id, 0, limit=1)
    if not first or first[0].type != "game_created":
        return None
    player_id = first[0].actor.get("player_id")
    return player_id if isinstance(player_id, str) else None


async def _join(
    sessions: rooms.SessionOpener, game_id: UUID, token: str
) -> tuple[GameActor, Welcome]:
    try:
        async with sessions() as session:
            actor = await authenticate_game_token(session, game_id, token)
            state, last_seq = await get_snapshot(session, game_id)
    except InvalidTokenError:
        raise rooms.SocketRejectedError(rooms.CLOSE_UNAUTHENTICATED) from None
    except PermissionDeniedError:
        raise rooms.SocketRejectedError(rooms.CLOSE_FORBIDDEN) from None
    except NotFoundError:
        raise rooms.SocketRejectedError(rooms.CLOSE_NOT_FOUND) from None

    player_id = None if actor.player_id is None else str(actor.player_id)
    seat = next(
        (s.seat for s in state.seats if player_id is not None and s.player_id == player_id), None
    )
    role: RoomRole
    is_host = actor.kind == "user" and player_id == await _host_player_id(sessions, game_id)
    if player_id is not None and is_host:
        role = "host"
    elif seat is not None:
        role = "player"
    else:
        raise rooms.SocketRejectedError(rooms.CLOSE_FORBIDDEN)
    return actor, Welcome(role=role, seat=seat, state=state.to_json_value(), last_seq=last_seq)


def _guest_expiry(
    sessions: rooms.SessionOpener, actor: GameActor
) -> Callable[[], Awaitable[datetime]]:
    async def current() -> datetime:
        try:
            async with sessions() as session:
                deadline = await guest_access_deadline(session, actor.game_id)
        except NotFoundError:
            return datetime.now(UTC)  # the game is gone: expire, and the next ``auth`` says why
        return actor.expires_at if deadline is None else min(actor.expires_at, deadline)

    return current


def _authenticator(sessions: rooms.SessionOpener, game_id: str) -> rooms.Authenticator:
    async def authenticate(token: str) -> rooms.Authenticated:
        try:
            parsed = UUID(game_id)
        except ValueError:
            _check_token_without_game(token)
            raise rooms.SocketRejectedError(rooms.CLOSE_NOT_FOUND) from None
        actor, welcome = await _join(sessions, parsed, token)
        refresh = _guest_expiry(sessions, actor) if actor.kind == "guest" else None
        presence = PresenceEntry(
            player_id=str(actor.player_id), role=welcome.role, seat=welcome.seat
        )
        return rooms.Authenticated(
            subject=(actor.kind, actor.user_id or actor.player_id),
            expires_at=actor.expires_at if refresh is None else await refresh(),
            welcome=welcome.model_dump(),
            presence=presence.model_dump(),
            refresh_expiry=refresh,
        )

    return authenticate


def _parse(text: str) -> object:
    """The contract's wire reader, with its error as the ``ValueError`` the socket expects."""
    try:
        return loads_wire(text)
    except WireParseError as exc:
        raise ValueError(str(exc)) from exc


async def serve_game_room(
    websocket: WebSocket,
    game_id: str,
    *,
    sessions: rooms.SessionOpener,
    timing: rooms.SocketTiming,
) -> None:
    """Run one client's connection to the room of ``game_id`` until it ends."""
    try:
        room = f"game:{UUID(game_id)}"
    except ValueError:
        room = "game:invalid"  # never joined: authentication fails first
    with log_context(game_id=game_id[:64]):
        await rooms.serve(
            websocket,
            room=room,
            authenticate=_authenticator(sessions, game_id),
            timing=timing,
            parse=_parse,
        )
