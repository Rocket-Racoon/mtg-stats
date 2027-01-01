"""Guest game tokens and the ``get_game_actor`` dependency (S-2.3.2).

A guest at the table gets a game-scoped token (``type=guest``) from :func:`issue_guest_token`. The
token expires at the hard cap (``GUEST_TOKEN_MAX_DAYS``, 7 days). Before that it is valid until
``GUEST_TOKEN_GRACE_HOURS`` (24 h) after the game ends or is abandoned. The end is not known when
the token is issued, so :func:`guest_access_deadline` derives it from the game on every use:

- the game is *closed* when the stored state's phase is ``finished`` or ``abandoned``;
- the closing time is the server time of the newest ``game_ended`` or ``game_abandoned`` event;
- a resumed game is no longer closed, so it has no deadline and the token works again.

``games`` keeps no end column; the log and the state snapshot already hold everything needed.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

import app.identity.services as identity_services
from app.core.auth import (
    InvalidTokenError,
    IssuedToken,
    bearer_token,
    decode_guest_token,
    decode_token,
)
from app.core.auth import (
    issue_guest_token as sign_guest_token,
)
from app.core.config import Settings, get_settings
from app.core.db import SessionDep
from app.core.errors import NotFoundError, PermissionDeniedError
from app.games import repository

CLOSED_PHASES = ("finished", "abandoned")
CLOSING_EVENT_TYPES = ("game_ended", "game_abandoned")


@dataclass(frozen=True)
class GameActor:
    """Who is calling a game endpoint: a signed-in user or a guest with a game token.

    ``player_id`` is None only for a user without a player record.
    """

    kind: Literal["user", "guest"]
    player_id: UUID | None
    user_id: UUID | None
    game_id: UUID
    token_id: str
    expires_at: datetime
    """When the token itself expires (a guest token can stop earlier, see the deadline)."""


async def issue_guest_token(
    session: AsyncSession,
    *,
    player_id: UUID,
    game_id: UUID,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> IssuedToken:
    """Issue a game-scoped token for a guest seated in ``game_id``.

    Raises:
        NotFoundError: there is no game ``game_id``.
        PermissionDeniedError: the player is not seated in the game, or is not a guest.
    """
    game = await repository.get_game(session, game_id)
    if game is None:
        raise NotFoundError("Game not found.")
    seats = game.state.get("seats", [])
    if not any(seat.get("player_id") == str(player_id) for seat in seats):
        raise PermissionDeniedError("The player is not seated in this game.")
    player = await identity_services.get_player(session, player_id)
    if player is None or not player.is_guest:
        raise PermissionDeniedError("Only a guest player gets a guest token.")
    return sign_guest_token(player_id, game_id, now=now, settings=settings)


async def guest_access_deadline(
    session: AsyncSession, game_id: UUID, *, settings: Settings | None = None
) -> datetime | None:
    """When guest tokens stop working for the game; None while the game is not closed.

    Raises:
        NotFoundError: there is no game ``game_id``.
    """
    settings = settings or get_settings()
    game = await repository.get_game(session, game_id)
    if game is None:
        raise NotFoundError("Game not found.")
    if game.state.get("phase") not in CLOSED_PHASES:
        return None
    closing = await repository.read_since(session, game_id, 0, types=CLOSING_EVENT_TYPES)
    # A closed snapshot with no closing event cannot happen through append_event; fall back to
    # the last write so the token still lapses.
    closed_at = closing[-1].ts if closing else game.updated_at
    return closed_at + timedelta(hours=settings.guest_token_grace_hours)


async def authenticate_game_token(session: AsyncSession, game_id: UUID, token: str) -> GameActor:
    """Who a user token or a guest token for ``game_id`` belongs to.

    It only authenticates: it does not check that a user takes part in the game, or (for a user)
    that the game exists.

    Raises:
        InvalidTokenError: the token is invalid or expired, or the game's guest window has closed.
        PermissionDeniedError: a guest token issued for a different game.
    """
    try:
        user = decode_token(token, expected_type="access")
    except InvalidTokenError:
        pass
    else:
        player = await identity_services.get_player_for_user(session, user.sub)
        return GameActor(
            kind="user",
            player_id=player.id if player else None,
            user_id=user.sub,
            game_id=game_id,
            token_id=user.jti,
            expires_at=user.exp,
        )
    claims = decode_guest_token(token)
    if claims.game_id != game_id:
        raise PermissionDeniedError("This token is for another game.")
    try:
        deadline = await guest_access_deadline(session, game_id)
    except NotFoundError:
        raise InvalidTokenError from None
    if deadline is not None and datetime.now(UTC) >= deadline:
        raise InvalidTokenError
    return GameActor(
        kind="guest",
        player_id=claims.player_id,
        user_id=None,
        game_id=game_id,
        token_id=claims.jti,
        expires_at=claims.exp,
    )


async def get_game_actor(
    game_id: UUID, token: Annotated[str, Depends(bearer_token)], session: SessionDep
) -> GameActor:
    """FastAPI dependency for game player actions, see :func:`authenticate_game_token`.

    The route needs a ``game_id`` path parameter. A guest token for another game is a 403; an
    expired one, or one for a game closed more than 24 hours ago, is a 401.

    Raises:
        InvalidTokenError: the token is invalid or expired, or the game's guest window has closed.
        PermissionDeniedError: a guest token issued for a different game.
    """
    return await authenticate_game_token(session, game_id, token)


GameActorDep = Annotated[GameActor, Depends(get_game_actor)]
