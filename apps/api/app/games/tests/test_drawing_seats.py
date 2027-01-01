"""``drawing_seats`` (CONTRACT.md 4.5.2, 4.9)."""

from app.games.core import ApplyOk, GameState, apply, drawing_seats, initial_state
from app.games.core.elimination import Elimination, eliminate

GAME_ID = "018f0000-0000-7000-8000-000000000001"


def _table(*, no_winner: bool, out: dict[int, int]) -> GameState:
    """A four-seat table with ``out`` mapping a seat to the seq that eliminated it."""
    state = initial_state(GAME_ID)
    for seat in (1, 2, 3, 4):
        result = apply(
            state,
            {
                "event_id": f"00000000-0000-4000-8000-{seat:012x}",
                "game_id": GAME_ID,
                "type": "seat_joined",
                "payload": {"seat": seat, "player_id": None, "name": ""},
                "actor": {"kind": "system", "player_id": None},
                "on_behalf_of_seat": None,
                "v": 1,
            },
        )
        assert isinstance(result, ApplyOk)
        state = result.state
    for seat, seq in out.items():
        state = eliminate(state, seq, [Elimination(seat, "concession", None, None)])
    return state.model_copy(update={"no_winner": no_winner})


def test_no_drawing_seats_without_a_draw() -> None:
    assert drawing_seats(_table(no_winner=False, out={1: 10})) == []


def test_the_standing_seats_draw() -> None:
    assert drawing_seats(_table(no_winner=True, out={4: 10})) == [1, 2, 3]


def test_the_last_eliminated_draw_when_nobody_stands() -> None:
    assert drawing_seats(_table(no_winner=True, out={1: 10, 2: 11, 3: 12, 4: 12})) == [3, 4]
