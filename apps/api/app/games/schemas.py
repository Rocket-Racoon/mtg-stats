"""API shapes of the ``games`` domain: the WebSocket ``welcome`` message (S-6.3.2).

The contract models (state, event envelope) live in ``app.games.core.contract`` because the pure
reducer depends on them. The other socket messages are generic and described in
``app.core.websocket``.
"""

from typing import Any, Literal

from pydantic import BaseModel

RoomRole = Literal["host", "player", "spectator"]


class PresenceEntry(BaseModel):
    """One participant connected to the room."""

    player_id: str
    role: RoomRole
    seat: int | None


class Welcome(BaseModel):
    """Payload of ``welcome``: who the caller is here and the game as of ``last_seq``."""

    role: RoomRole
    seat: int | None
    state: dict[str, Any]
    last_seq: int
