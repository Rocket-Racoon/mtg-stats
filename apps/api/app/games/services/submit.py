"""The ``submit`` message of the game room (S-6.3.3): check, append, acknowledge, publish."""

from collections.abc import Mapping, Sequence
from functools import partial
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import websocket as rooms
from app.core.db import after_commit
from app.decks import services as deck_services
from app.games import repository
from app.games.core import EVENT_TYPES, SCHEMA_VERSION, Actor, GameState
from app.games.core.canonical import has_lone_surrogate
from app.games.core.handlers import HANDLERS
from app.games.services.events import (
    RejectCode,
    Rejected,
    StoredEvent,
    append_event,
)
from app.games.services.guest_access import GameActor
from app.games.services.permissions import refusal, revert_refusal, role_of
from app.games.services.results import save_results
from app.games.socket_schemas import Ack, Event, Reject

_MAX_ECHOED_ID = 64


def event_message(event: StoredEvent) -> dict[str, Any]:
    """The ``event`` message for one stored event."""
    return Event(event=event.to_wire()).model_dump()


def _not_implemented(event_type: object) -> bool:
    """A registered type whose reducer is still a no-op (decision R22).

    Its payload would be stored unvalidated, and its future handler could reject the log on
    rebuild. A type is accepted as soon as it has a handler.
    """
    return isinstance(event_type, str) and event_type in EVENT_TYPES and event_type not in HANDLERS


async def _mark_decks_used(session: AsyncSession, state: GameState) -> None:
    """Flag the deck version of every seat of a game that has just started (S-6.2.6)."""
    for seat in state.seats:
        if seat.deck_version_id is None:
            continue
        try:
            version_id = UUID(seat.deck_version_id)
        except ValueError:  # the reducer takes any string; only a UUID can name a version
            continue
        await deck_services.mark_version_used(session, version_id)


def _echoed_id(submission: Any) -> str | None:
    """The client's ``event_id`` if it can safely be sent back."""
    value = submission.get("event_id") if isinstance(submission, Mapping) else None
    if isinstance(value, str) and len(value) <= _MAX_ECHOED_ID and not has_lone_surrogate(value):
        return value
    return None


async def _submit(
    sessions: rooms.SessionOpener,
    game_id: UUID,
    actor: GameActor,
    submission: Any,
    *,
    room: str,
    hub: rooms.Hub,
) -> dict[str, Any]:
    """Append ``submission`` for ``actor`` and return the ``ack`` or ``reject`` for them.

    The permission check runs against the state read under the game lock. A new event is published
    to the room only after its transaction committed; a resent one is not published again.
    """
    if not isinstance(submission, dict):
        return Reject(event_id=None, code="invalid_event").model_dump()
    # The client sends ``event_id``, ``type``, ``payload`` and optionally ``on_behalf_of_seat``;
    # the room knows the game and the server the schema version. A value it does send is checked.
    submission = {
        "game_id": str(game_id),
        "on_behalf_of_seat": None,
        "v": SCHEMA_VERSION,
        **submission,
    }

    host: UUID | None = None  # read by ``authorize``, which runs before ``authorize_revert``

    def authorize(
        state: GameState, host_player_id: UUID | None, event: Mapping[str, Any]
    ) -> RejectCode | None:
        nonlocal host
        host = host_player_id
        role, seat = role_of(state, host_player_id, actor.player_id, is_user=actor.kind == "user")
        refused = refusal(state, role, seat, event)
        if refused is None and _not_implemented(event.get("type")):
            return "forbidden"
        return refused

    def authorize_revert(
        state: GameState, event: Mapping[str, Any], log: Sequence[Mapping[str, Any]]
    ) -> RejectCode | None:
        role, _ = role_of(state, host, actor.player_id, is_user=actor.kind == "user")
        return revert_refusal(state, role, actor.player_id, event, log)

    async with sessions() as session:
        result = await append_event(
            session,
            game_id,
            submission,
            actor=Actor(kind="player", player_id=str(actor.player_id)),
            authorize=authorize,
            authorize_revert=authorize_revert,
        )
        if isinstance(result, Rejected):
            await session.rollback()  # release the game lock
            return Reject(event_id=_echoed_id(submission), code=result.code).model_dump()
        if not result.duplicate:
            if result.event.type == "seat_left":  # the seat rows mirror the log
                await repository.remove_seat(session, game_id, result.event.payload["seat"])
            elif result.event.type == "game_started":
                await _mark_decks_used(session, result.state)
            elif result.event.type == "game_ended":
                await save_results(session, game_id, result.state, result.event)
            after_commit(session, partial(hub.publish, room, event_message(result.event)))
        await session.commit()
    voided = result.voided if result.event.type == "event_reverted" else None
    ack = Ack(event_id=result.event.event_id, seq=result.event.seq, voided=voided)
    return ack.model_dump(exclude_none=True)


def submit_handler(
    sessions: rooms.SessionOpener, game_id: UUID, *, room: str, hub: rooms.Hub
) -> rooms.MessageHandler:
    """The room's handler for ``submit`` messages of ``game_id``."""

    async def handle(identity: rooms.Authenticated, message: dict[str, Any]) -> dict[str, Any]:
        return await _submit(
            sessions, game_id, identity.context, message.get("event"), room=room, hub=hub
        )

    return handle
