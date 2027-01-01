"""Who may submit which event (S-6.3.3, decision D1). Pure: no I/O.

The reducer decides whether an event is *legal*; this module decides whether the caller may send it.
It fails closed: a registered type that no rule below allows is ``forbidden``.

- In-game events: in a ``casual`` game any seated player may submit them for any seat. In a
  ``strict`` game only for their own seat, or as their source.
- ``turn_passed``: the active seat's player, or the host.
- :data:`HOST_ONLY_EVENTS`: the host.
- The host may also submit every in-game event.
- ``seat_left``: the host for any seat, a seated player for their own (S-6.2.2).
- ``event_reverted``: the host and seated players, then :func:`revert_refusal` (S-6.6.2), which
  needs the log.
- Nobody may submit the rest yet: ``game_created`` is written by game creation and
  ``seat_joined`` by the join endpoint; the deck events need the checks of F-6.2.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal
from uuid import UUID

from app.games.core import EVENT_TYPES, GameState
from app.games.core.contract import UNDO_WINDOW_GAME, UNDO_WINDOW_OWN, ReducerErrorCode
from app.games.core.reverts import revert_error
from app.games.socket_schemas import RoomRole

Refusal = Literal["forbidden", "game_closed"]

IN_GAME_EVENTS = frozenset(
    {
        "life_changed",
        "commander_damage",
        "drain",
        "group_drain",
        "poison_changed",
        "counter_changed",
        "commander_cast",
        "monarch_set",
        "initiative_set",
        "player_conceded",
    }
)
HOST_ONLY_EVENTS = frozenset(
    {
        "settings_changed",
        "seat_moved",
        "control_mode_changed",
        "game_started",
        "game_end_requested",
        "game_ended",
        "game_abandoned",
        "game_resumed",
        "player_eliminated",
        "player_revived",
        "value_set",
    }
)
CLOSED_PHASES = frozenset({"finished", "abandoned"})
# Joining and leaving write ``game_seats`` rows outside the reducer, which a revert would not undo.
_SEAT_ROW_EVENTS = frozenset({"seat_joined", "seat_left"})

# In ``strict`` mode, the payload keys naming a seat that makes the event the sender's own: the
# seat it changes, or its source. A drain changes both of its seats, so only its source may send it.
_OWN_SEAT_KEYS: Mapping[str, tuple[str, ...]] = {
    "life_changed": ("seat", "source_seat"),
    "poison_changed": ("seat", "source_seat"),
    "commander_damage": ("target_seat", "source_seat"),
    "drain": ("source_seat",),
    "group_drain": ("source_seat",),
    "counter_changed": ("seat",),
    "commander_cast": ("seat",),
    "monarch_set": ("seat",),
    "initiative_set": ("seat",),
    "player_conceded": ("seat",),
}


def role_of(
    state: GameState, host_player_id: UUID | None, player_id: UUID | None, *, is_user: bool
) -> tuple[RoomRole, int | None]:
    """The caller's role and seat in the game. A guest token never makes a host."""
    if player_id is None:
        return "spectator", None
    seat = next((s.seat for s in state.seats if s.player_id == str(player_id)), None)
    if is_user and player_id == host_player_id:
        return "host", seat
    return ("spectator" if seat is None else "player"), seat


def refusal(
    state: GameState, role: RoomRole, seat: int | None, submission: Mapping[str, Any]
) -> Refusal | None:
    """The code refusing ``submission`` (a raw envelope) from this caller, or ``None``.

    A type that is not registered passes: the reducer rejects it with its own code.
    """
    if role == "spectator":
        return "forbidden"
    event_type = submission.get("type")
    # ``game_resumed`` is how a closed game opens again (CONTRACT.md 4.2).
    if state.phase in CLOSED_PHASES and event_type != "game_resumed":
        return "game_closed"
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        return None
    if role == "host":
        others = {"turn_passed", "seat_left", "event_reverted"}
        allowed = event_type in IN_GAME_EVENTS | HOST_ONLY_EVENTS | others
        return None if allowed else "forbidden"
    if submission.get("on_behalf_of_seat") is not None:  # acting for a seat is the host's (S-6.8.2)
        return "forbidden"
    return None if _player_may(state, seat, event_type, submission) else "forbidden"


def _player_may(
    state: GameState, seat: int | None, event_type: str, submission: Mapping[str, Any]
) -> bool:
    """Whether a seated player who is not the host may send this registered event."""
    if seat is None:
        return False
    if event_type == "event_reverted":  # which event: revert_refusal
        return True
    if event_type == "turn_passed":
        return seat == state.active_seat
    if event_type != "seat_left" and event_type not in IN_GAME_EVENTS:
        return False
    if event_type != "seat_left" and state.settings.trust_mode == "casual":
        return True
    payload = submission.get("payload")
    if not isinstance(payload, Mapping):
        return False
    keys = _OWN_SEAT_KEYS.get(event_type, ("seat",))  # ``seat_left``: only their own seat
    return any(type(v) is int and v == seat for v in map(payload.get, keys))


def revert_refusal(
    state: GameState,
    role: RoomRole,
    player_id: UUID | None,
    submission: Mapping[str, Any],
    log: Sequence[Mapping[str, Any]],
) -> Literal["forbidden", "undo_window_expired"] | ReducerErrorCode | None:
    """The code refusing this ``event_reverted`` from a caller :func:`refusal` let through.

    ``log`` is the whole log as stored envelopes, in ``seq`` order. A revert of a revert (a redo)
    is judged as one of the original event: same owner, same place in the window. The windows count
    every event that is not an ``event_reverted``, reverted ones included. Only the host reverts
    another player's event; they may use the game's window or their own (decision R38).
    A target the log does not hold is left to the reducer.
    """
    events = {event["seq"]: event for event in log}
    payload = submission.get("payload")
    if not isinstance(payload, Mapping):
        return None
    target = payload.get("target_seq")
    if type(target) is not int or target not in events:
        return None
    original = events[target]
    while original["type"] == "event_reverted":
        original = events[original["payload"]["target_seq"]]

    mine = str(player_id)
    if role != "host" and original["actor"]["player_id"] != mine:
        return "forbidden"
    # What can never be reverted keeps its own code, however old it is.
    types = {seq: event["type"] for seq, event in events.items()}
    error = revert_error(state, payload, len(log) + 1, types)
    if error is not None:
        return error
    if original["type"] in _SEAT_ROW_EVENTS:  # ``seat_moved`` only reorders: no row changes
        return "not_revertible"

    counted = [event for event in events.values() if event["type"] != "event_reverted"]
    own = [event["seq"] for event in counted if event["actor"]["player_id"] == mine]
    window = own[-UNDO_WINDOW_OWN:]
    if role == "host":  # also a player (decision R38): either window will do
        window += [event["seq"] for event in counted[-UNDO_WINDOW_GAME:]]
    return None if original["seq"] in window else "undo_window_expired"
