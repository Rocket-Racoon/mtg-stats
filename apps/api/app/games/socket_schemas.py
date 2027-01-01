"""Shapes of the game room's WebSocket messages and presence entries (S-6.3.2, S-6.3.3, S-6.3.6).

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


class Submit(BaseModel):
    """Client to server: ``submit``. The envelope is nested, it has its own ``type``."""

    type: Literal["submit"] = "submit"
    event: dict[str, Any]
    """``event_id``, ``type``, ``payload`` and optionally ``on_behalf_of_seat``.

    The server supplies the rest of the CONTRACT.md section 2 envelope (``game_id`` and ``v`` when
    absent, and always ``seq``, ``ts`` and ``actor``).
    """


class Sync(BaseModel):
    """Client to server: ``sync``, the events after ``since``.

    Answered with ``event`` messages, or with ``welcome`` as the snapshot (``services.room``).
    """

    type: Literal["sync"] = "sync"
    since: int
    """The last ``seq`` the client holds."""


class Ack(BaseModel):
    """To the sender: the event is stored at ``seq`` (the original one for a resent id)."""

    type: Literal["ack"] = "ack"
    event_id: str
    seq: int
    voided: list[int] | None = None
    """Only in the ack of an ``event_reverted``: the seqs the revert made invalid (S-6.6.1)."""


class Reject(BaseModel):
    """To the sender: nothing was stored. ``event_id`` is null when none could be read."""

    type: Literal["reject"] = "reject"
    event_id: str | None
    code: str


class Event(BaseModel):
    """To the whole room, the sender included: one stored envelope."""

    type: Literal["event"] = "event"
    event: dict[str, Any]
