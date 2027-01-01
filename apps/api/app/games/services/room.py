"""Who may join a game's WebSocket room, and what they are told (S-6.3.2).

The generic protocol (handshake, heartbeat, expiry, presence) is ``app.core.websocket``. This
module is its authenticator for games:

1. the token is a user access token or a guest token (``authenticate_game_token``), else 4401; a
   guest token for another game is 4403;
2. the game exists, else 4404;
3. the caller is the host (``host``) or sits at a seat (``player``), else 4403.

The host is ``games.host_player_id``, set when the game is created (S-6.2.1) and also the actor of
``game_created``.
Playgroup membership alone does not admit anyone. The ``spectator`` role of the protocol is
granted by the watch flow of S-6.8.1, which does not exist yet.

The role and seat are checked again on every heartbeat (4403 once the caller is neither host nor
seated) and, under the game lock, for every submitted event (S-6.3.3, ``submit``).
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import WebSocket

from app.core import websocket as rooms
from app.core.auth import InvalidTokenError, decode_guest_token, decode_token
from app.core.errors import NotFoundError, PermissionDeniedError
from app.core.logging import log_context
from app.games import repository
from app.games.core import GameState, WireParseError, loads_wire
from app.games.services.events import get_snapshot, read_events_since
from app.games.services.guest_access import (
    GameActor,
    authenticate_game_token,
    guest_access_deadline,
)
from app.games.services.permissions import role_of
from app.games.services.submit import event_message, submit_handler
from app.games.socket_schemas import PresenceEntry, Welcome

CATCH_UP_LIMIT = 500
"""Events replayed after a join; further behind than this, the client needs a new snapshot."""


def _check_token_without_game(token: str) -> None:
    """For a path that is no game id: still answer a bad token with 4401, not 4404."""
    try:
        try:
            decode_token(token, expected_type="access")
        except InvalidTokenError:
            decode_guest_token(token)
    except InvalidTokenError:
        raise rooms.SocketRejectedError(rooms.CLOSE_UNAUTHENTICATED) from None


async def _join(
    sessions: rooms.SessionOpener, game_id: UUID, token: str
) -> tuple[GameActor, Welcome]:
    try:
        async with sessions() as session:
            actor = await authenticate_game_token(session, game_id, token)
            state, last_seq = await get_snapshot(session, game_id)
            game = await repository.get_game(session, game_id)
    except InvalidTokenError:
        raise rooms.SocketRejectedError(rooms.CLOSE_UNAUTHENTICATED) from None
    except PermissionDeniedError:
        raise rooms.SocketRejectedError(rooms.CLOSE_FORBIDDEN) from None
    except NotFoundError:
        raise rooms.SocketRejectedError(rooms.CLOSE_NOT_FOUND) from None

    # ``get_snapshot`` found the game, so the row is there.
    entry = _presence(actor, state, None if game is None else game.host_player_id)
    return actor, Welcome(
        role=entry.role, seat=entry.seat, state=state.to_json_value(), last_seq=last_seq
    )


def _presence(actor: GameActor, state: GameState, host_player_id: UUID | None) -> PresenceEntry:
    """The caller's entry in the room, or 4403 when they are neither host nor seated."""
    role, seat = role_of(state, host_player_id, actor.player_id, is_user=actor.kind == "user")
    if role == "spectator":  # the watch flow of S-6.8.1 does not exist yet
        raise rooms.SocketRejectedError(rooms.CLOSE_FORBIDDEN)
    return PresenceEntry(player_id=str(actor.player_id), role=role, seat=seat)


def _current_presence(
    sessions: rooms.SessionOpener, actor: GameActor
) -> Callable[[], Awaitable[dict[str, Any]]]:
    async def current() -> dict[str, Any]:
        try:
            async with sessions() as session:
                state, _ = await get_snapshot(session, actor.game_id)
                game = await repository.get_game(session, actor.game_id)
        except NotFoundError:
            raise rooms.SocketRejectedError(rooms.CLOSE_NOT_FOUND) from None
        host = None if game is None else game.host_player_id
        return _presence(actor, state, host).model_dump()

    return current


def _catch_up(
    sessions: rooms.SessionOpener, game_id: UUID, last_seq: int
) -> Callable[[], Awaitable[list[dict[str, Any]]]]:
    async def missed() -> list[dict[str, Any]]:
        async with sessions() as session:
            events = await read_events_since(session, game_id, last_seq, CATCH_UP_LIMIT)
        return [event_message(event) for event in events]

    return missed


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
            refresh_presence=_current_presence(sessions, actor),
            catch_up=_catch_up(sessions, parsed, welcome.last_seq),
            context=actor,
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
    handlers: dict[str, rooms.MessageHandler] = {}
    try:
        parsed = UUID(game_id)
    except ValueError:
        room = "game:invalid"  # never joined: authentication fails first
    else:
        room = f"game:{parsed}"
        handlers["submit"] = submit_handler(sessions, parsed, room=room, hub=rooms.hub)
    with log_context(game_id=game_id[:64]):
        await rooms.serve(
            websocket,
            room=room,
            authenticate=_authenticator(sessions, game_id),
            timing=timing,
            parse=_parse,
            handlers=handlers,
        )
