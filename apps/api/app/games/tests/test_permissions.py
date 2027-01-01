"""Table-driven tests of the submit permission policy: trust mode x role x event type x seat."""

from typing import Any
from uuid import uuid4

import pytest

from app.games.core import EVENT_TYPES, GameState, initial_state
from app.games.services.permissions import HOST_ONLY_EVENTS, IN_GAME_EVENTS, refusal, role_of
from app.games.socket_schemas import RoomRole

MODES = ("casual", "strict")
MY_SEAT, OTHER = 2, 3

# Payloads of each in-game event that are the sender's own (seat 2) and not.
OWN: dict[str, list[dict[str, Any]]] = {
    "life_changed": [{"seat": 2}, {"seat": 3, "source_seat": 2}],
    "poison_changed": [{"seat": 2}, {"seat": 3, "source_seat": 2}],
    "commander_damage": [
        {"source_seat": 2, "target_seat": 3},
        {"source_seat": 3, "target_seat": 2},
    ],
    "drain": [{"source_seat": 2, "target_seat": 3}],
    "group_drain": [{"source_seat": 2}],
    "counter_changed": [{"seat": 2}],
    "commander_cast": [{"seat": 2}],
    "monarch_set": [{"seat": 2}],
    "initiative_set": [{"seat": 2}],
    "player_conceded": [{"seat": 2}],
}
NOT_OWN: dict[str, list[dict[str, Any]]] = {
    "life_changed": [{"seat": 3}, {"seat": 3, "source_seat": 4}],
    "poison_changed": [{"seat": 3}],
    "commander_damage": [{"source_seat": 3, "target_seat": 4}],
    "drain": [{"source_seat": 3, "target_seat": 2}],
    "group_drain": [{"source_seat": 3}],
    "counter_changed": [{"seat": 3}, {"seat": "2"}, {"seat": 2.0}],
    "commander_cast": [{"seat": 3}],
    "monarch_set": [{"seat": 3}],
    "initiative_set": [{"seat": 3}],
    "player_conceded": [{"seat": 3}],
}


def state(mode: str, *, phase: str = "active", active_seat: int = 1) -> GameState:
    base = initial_state("g", {"trust_mode": mode})
    return base.model_copy(update={"phase": phase, "active_seat": active_seat})


def event(type_: str, payload: Any = None, behalf: int | None = None) -> dict[str, Any]:
    return {"type": type_, "payload": payload or {}, "on_behalf_of_seat": behalf}


def test_the_tables_cover_every_in_game_event() -> None:
    assert set(OWN) == set(NOT_OWN) == IN_GAME_EVENTS
    assert set(EVENT_TYPES) >= IN_GAME_EVENTS | HOST_ONLY_EVENTS


@pytest.mark.parametrize("type_", sorted(IN_GAME_EVENTS))
def test_in_game_events_by_mode(type_: str) -> None:
    for payload in OWN[type_]:
        for mode in MODES:
            assert refusal(state(mode), "player", MY_SEAT, event(type_, payload)) is None
    for payload in NOT_OWN[type_]:
        assert refusal(state("casual"), "player", MY_SEAT, event(type_, payload)) is None
        assert refusal(state("strict"), "player", MY_SEAT, event(type_, payload)) == "forbidden"
        assert refusal(state("strict"), "host", None, event(type_, payload)) is None


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("type_", sorted(HOST_ONLY_EVENTS))
def test_host_only_events(mode: str, type_: str) -> None:
    assert refusal(state(mode), "host", None, event(type_)) is None
    assert refusal(state(mode), "player", MY_SEAT, event(type_, {"seat": 2})) == "forbidden"


@pytest.mark.parametrize("mode", MODES)
def test_turn_passes_for_the_active_player_and_the_host_only(mode: str) -> None:
    mine = state(mode, active_seat=MY_SEAT)
    assert refusal(mine, "player", MY_SEAT, event("turn_passed")) is None
    assert refusal(mine, "player", OTHER, event("turn_passed")) == "forbidden"
    assert refusal(mine, "host", None, event("turn_passed")) is None


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("type_", EVENT_TYPES)
def test_spectators_submit_nothing(mode: str, type_: str) -> None:
    assert refusal(state(mode), "spectator", None, event(type_)) == "forbidden"


@pytest.mark.parametrize("role", ["host", "player"])
@pytest.mark.parametrize(
    "type_",
    sorted(
        set(EVENT_TYPES)
        - IN_GAME_EVENTS
        - HOST_ONLY_EVENTS
        - {"turn_passed", "seat_left", "event_reverted"}
    ),
)
def test_types_no_rule_allows_are_forbidden(role: RoomRole, type_: str) -> None:
    assert refusal(state("casual"), role, MY_SEAT, event(type_)) == "forbidden"


@pytest.mark.parametrize("phase", ["finished", "abandoned"])
def test_closed_games_only_take_a_resume_from_the_host(phase: str) -> None:
    closed = state("casual", phase=phase)
    assert refusal(closed, "host", None, event("life_changed")) == "game_closed"
    assert refusal(closed, "host", None, event("game_resumed")) is None
    assert refusal(closed, "player", MY_SEAT, event("game_resumed")) == "forbidden"


def test_only_the_host_acts_on_behalf_of_a_seat() -> None:
    sent = event("life_changed", {"seat": 2}, behalf=3)
    assert refusal(state("casual"), "player", MY_SEAT, sent) == "forbidden"
    assert refusal(state("casual"), "host", None, sent) is None


def test_unknown_types_and_bad_payloads() -> None:
    assert refusal(state("casual"), "player", MY_SEAT, event("nonsense")) is None
    assert refusal(state("casual"), "player", MY_SEAT, {"type": ["x"]}) is None
    bad = {"type": "life_changed", "payload": None}
    assert refusal(state("strict"), "player", MY_SEAT, bad) == "forbidden"


def test_a_guest_is_never_the_host() -> None:
    player = uuid4()
    assert role_of(state("casual"), player, player, is_user=True) == ("host", None)
    assert role_of(state("casual"), player, player, is_user=False) == ("spectator", None)
    assert role_of(state("casual"), player, None, is_user=True) == ("spectator", None)


@pytest.mark.parametrize("mode", MODES)
def test_a_seat_is_left_by_its_player_or_removed_by_the_host(mode: str) -> None:
    lobby = state(mode, phase="lobby")
    own = event("seat_left", {"seat": MY_SEAT})
    other = event("seat_left", {"seat": OTHER})
    assert refusal(lobby, "player", MY_SEAT, own) is None
    assert refusal(lobby, "player", MY_SEAT, other) == "forbidden"
    assert refusal(lobby, "host", None, other) is None
    assert refusal(lobby, "spectator", None, own) == "forbidden"
