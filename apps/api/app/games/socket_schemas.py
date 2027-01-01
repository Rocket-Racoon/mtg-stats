"""Shapes of the WebSocket ``welcome`` message and presence entries (S-6.3.2).

Apart from ``schemas.py``, which imports from ``games.services``; the room service imports these,
so one module would be an import cycle. The other socket messages are generic and described in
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
