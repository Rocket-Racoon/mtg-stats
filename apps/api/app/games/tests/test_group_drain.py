"""Unit tests of ``group_drain`` (S-6.1.7, CONTRACT.md 4.8), twin of ``group-drain.test.ts``.

Written from the contract and the five acceptance criteria. The shared vectors
(``accept-group-drain-*``, ``reject-group-drain-*``) are the primary proof for what events can
build; this file adds what a vector cannot: the ``ending`` and the closed phases, a life that is not
an integer on the source alone, the all-or-nothing rule, the hand-off rows of 4.8, the fold without
the event (criterion 5) and a brute-force oracle written from the contract's words. The oracle runs
the same generator and seed as the TypeScript test, so both languages check the same cases. The
acceptance tests of the story are written separately, from its criteria.
"""

from __future__ import annotations

import math
import re
from typing import Any

import pytest

from app.games.core import REDUCER_ERROR_CODES, ApplyError, GameState, apply, canonical_json
from app.games.core.contract import Seat
from app.games.tests.lobby_helpers import accept, active_game, make_event, reject_code
from app.games.tests.repo_files import contract_text

MAX = 2**53 - 1


def _game(count: int = 4) -> GameState:
    return active_game(list(range(1, count + 1)), 1, 1)


def _gd(source: Any, amount: Any, gain: Any) -> dict[str, Any]:
    return make_event("group_drain", {"source_seat": source, "amount": amount, "gain": gain})


def _lc(seat: int, delta: int) -> dict[str, Any]:
    return make_event("life_changed", {"seat": seat, "delta": delta})


def _concede(seat: int) -> dict[str, Any]:
    return make_event("player_conceded", {"seat": seat})


def _monarch(seat: int) -> dict[str, Any]:
    return make_event("monarch_set", {"seat": seat})


def _initiative(seat: int) -> dict[str, Any]:
    return make_event("initiative_set", {"seat": seat})


def _pass() -> dict[str, Any]:
    return make_event("turn_passed")


def _run(state: GameState, *events: dict[str, Any]) -> GameState:
    for event in events:
        state = accept(state, event)
    return state


def _code(state: GameState, event: Any) -> str:
    """The error code of an event, or ``ok``."""
    result = apply(state, event)
    return str(result.error.code) if isinstance(result, ApplyError) else "ok"


def _seat(state: GameState, seat_id: int) -> Seat:
    return next(s for s in state.seats if s.seat == seat_id)


def _lives(state: GameState) -> list[Any]:
    return [s.life for s in state.seats]


def _in_game(state: GameState) -> list[int]:
    return [s.seat for s in state.seats if s.eliminated_at_seq is None]


def _with_seat(state: GameState, seat_id: int, **changes: Any) -> GameState:
    """Change a seat without validation (``model_copy`` does not validate)."""
    seats = [s.model_copy(update=changes) if s.seat == seat_id else s for s in state.seats]
    return state.model_copy(update={"seats": seats})


def _out_at(state: GameState, seat_id: int, at_seq: int) -> GameState:
    return _with_seat(
        state,
        seat_id,
        elimination_reason="concession",
        eliminated_by=None,
        eliminated_at_seq=at_seq,
        eliminated_round=1,
    )


def _all_lives(state: GameState, life: int) -> GameState:
    return state.model_copy(
        update={"seats": [s.model_copy(update={"life": life}) for s in state.seats]}
    )


def _canon(state: GameState) -> str:
    return canonical_json(state.to_json_value())


def _in_phase(state: GameState, phase: str) -> GameState:
    return state.model_copy(
        update={"phase": phase, "resume_phase": "active" if phase == "abandoned" else None}
    )


# --- the five criteria, with hand-derived numbers ---------------------------------------------


def test_criterion_1_four_seats_at_40_drain_3_with_gain_gives_49_37_37_37() -> None:
    before = _game()
    assert _lives(_run(before, _gd(1, 3, True))) == [49, 37, 37, 37]
    assert _lives(_run(before, _gd(1, 3, False))) == [40, 37, 37, 37]


def test_criterion_2_an_eliminated_seat_4_is_skipped_and_seat_1_gains_6() -> None:
    before = _game()
    after = _run(before, _concede(4), _gd(1, 3, True))
    assert _lives(after) == [46, 37, 37, 40]
    assert _seat(after, 4).elimination_reason == "concession"
    assert _seat(after, 4).eliminated_at_seq == before.last_seq + 1


def test_criterion_3_seats_2_and_3_at_2_life_are_eliminated_by_seat_1_at_the_same_seq() -> None:
    before = _game()
    after = _run(before, _concede(4), _lc(2, -38), _lc(3, -38), _gd(1, 3, True))
    for seat_id in (2, 3):
        seat = _seat(after, seat_id)
        assert seat.life == -1
        assert seat.elimination_reason == "life"
        assert seat.eliminated_by == 1
        assert seat.eliminated_at_seq == after.last_seq
        assert seat.eliminated_round == 1
        assert seat.elimination_cause is None
    assert _seat(after, 4).eliminated_at_seq == before.last_seq + 1
    assert _seat(after, 1).life == 46
    assert _in_game(after) == [1]
    assert after.no_winner is False
    assert after.winner_seat == 1
    assert after.phase == "ending"


def test_criterion_4_amounts_outside_1_to_999_and_an_eliminated_source() -> None:
    state = _game()
    for amount in (0, -1, 1000, 5000):
        assert _code(state, _gd(1, amount, True)) == "invalid_amount"
    for amount in (1, 999):
        assert _code(state, _gd(1, amount, True)) == "ok"
    out = _run(state, _concede(2))
    assert _code(out, _gd(2, 3, True)) == "seat_eliminated"
    assert _code(out, _gd(2, 0, True)) == "seat_eliminated"


def test_criterion_5_the_whole_effect_is_one_event_with_one_seq() -> None:
    before = _run(_game(), _monarch(3), _initiative(2), _lc(2, -38), _lc(3, -38))
    drained = _run(before, _gd(1, 3, True))
    assert drained.last_seq == before.last_seq + 1
    old, new = before.to_json_value(), drained.to_json_value()
    changed = sorted(k for k in new if canonical_json(new[k]) != canonical_json(old[k]))
    assert changed == ["initiative", "last_seq", "monarch", "seats"]
    assert [s.seat for s in drained.seats if s.eliminated_at_seq == drained.last_seq] == [2, 3]
    # The fold without the event leaves the state before it; later events apply to their numbers.
    log = [_lc(1, -1), _gd(1, 3, True), _lc(4, -1)]
    assert _lives(_run(_game(), log[0], log[2])) == [39, 40, 40, 39]
    assert _lives(_run(_game(), *log)) == [48, 37, 37, 36]


# --- payload shape (check 1) -------------------------------------------------------------------

BAD_PAYLOADS: list[tuple[str, dict[str, Any]]] = [
    ("gain absent", {"source_seat": 1, "amount": 3}),
    ("gain null", {"source_seat": 1, "amount": 3, "gain": None}),
    ("gain 'true'", {"source_seat": 1, "amount": 3, "gain": "true"}),
    ("gain 'false'", {"source_seat": 1, "amount": 3, "gain": "false"}),
    ("gain 1", {"source_seat": 1, "amount": 3, "gain": 1}),
    ("gain 0", {"source_seat": 1, "amount": 3, "gain": 0}),
    ("gain list", {"source_seat": 1, "amount": 3, "gain": [True]}),
    ("gain object", {"source_seat": 1, "amount": 3, "gain": {}}),
    ("amount '3'", {"source_seat": 1, "amount": "3", "gain": True}),
    ("amount true", {"source_seat": 1, "amount": True, "gain": True}),
    ("amount null", {"source_seat": 1, "amount": None, "gain": True}),
    ("amount absent", {"source_seat": 1, "gain": True}),
    ("amount list", {"source_seat": 1, "amount": [3], "gain": True}),
    ("source absent", {"amount": 3, "gain": True}),
    ("source 0", {"source_seat": 0, "amount": 3, "gain": True}),
    ("source 9", {"source_seat": 9, "amount": 3, "gain": True}),
    ("source '1'", {"source_seat": "1", "amount": 3, "gain": True}),
    ("source null", {"source_seat": None, "amount": 3, "gain": True}),
    ("source true", {"source_seat": True, "amount": 3, "gain": True}),
    ("source 1.5", {"source_seat": 1.5, "amount": 3, "gain": True}),
    ("empty payload", {}),
]


@pytest.mark.parametrize(("name", "payload"), BAD_PAYLOADS, ids=[n for n, _ in BAD_PAYLOADS])
def test_a_bad_payload_is_invalid_payload(name: str, payload: dict[str, Any]) -> None:
    assert reject_code(_game(), make_event("group_drain", payload)) == "invalid_payload"


def test_unknown_keys_are_ignored() -> None:
    event = make_event(
        "group_drain", {"source_seat": 1, "amount": 3, "gain": False, "extra": {"a": 1}}
    )
    assert _lives(accept(_game(), event)) == [40, 37, 37, 37]


# --- check order -------------------------------------------------------------------------------


def test_the_checks_run_in_the_order_of_the_contract() -> None:
    seated = _game()
    assert _code(seated, make_event("group_drain", {"source_seat": 7, "amount": 0})) == (
        "invalid_payload"
    )
    assert _code(_in_phase(seated, "finished"), _gd(7, 0, True)) == "invalid_phase"
    assert _code(seated, _gd(7, 0, True)) == "unknown_seat"
    assert _code(_run(seated, _concede(2)), _gd(2, 0, True)) == "seat_eliminated"
    assert _code(seated, _gd(1, 0, True)) == "invalid_amount"
    # the amount rule comes before the numbers of the state
    unreadable = _with_seat(seated, 2, life="x")
    assert _code(unreadable, _gd(1, 0, True)) == "invalid_amount"
    assert _code(_in_phase(unreadable, "lobby"), _gd(1, 3, True)) == "invalid_phase"


def test_the_numbered_codes_of_section_4_8_are_the_ones_tested_here_in_order() -> None:
    text = contract_text()
    start = text.index("### 4.8 ")
    end = text.index("\n### 4.9 ", start)
    codes: list[str] = []
    for line in text[start:end].split("\n"):
        if not re.match(r"^\d\. \*\*", line):
            continue
        found = [t for t in re.findall(r"`([a-z_]+)`", line) if t in REDUCER_ERROR_CODES]
        if found:
            codes.append(found[0])
    assert codes == [
        "invalid_payload",
        "invalid_phase",
        "unknown_seat",
        "seat_eliminated",
        "invalid_amount",
        "invalid_amount",
    ]


# --- phases ------------------------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["lobby", "finished", "abandoned"])
def test_a_phase_other_than_active_or_ending_is_invalid_phase(phase: str) -> None:
    assert _code(_in_phase(_game(), phase), _gd(1, 3, True)) == "invalid_phase"


def test_ending_follows_active() -> None:
    after = _run(_in_phase(_game(), "ending"), _gd(1, 3, True))
    assert _lives(after) == [49, 37, 37, 37]
    assert after.phase == "ending"


# --- who is drained and the total --------------------------------------------------------------


def test_the_total_counts_the_seats_it_eliminates_and_skips_the_ones_already_out() -> None:
    state = _out_at(_with_seat(_game(), 2, life=1), 4, 5)
    after = _run(state, _gd(1, 3, True))
    # seats 2 (1 -> -2, eliminated) and 3 (37) are drained: 2 x 3 = 6
    assert _lives(after) == [46, -2, 37, 40]
    assert _in_game(after) == [1, 3]


def test_an_eliminated_opponent_with_a_life_that_is_not_an_integer_is_never_read() -> None:
    state = _out_at(_with_seat(_game(), 4, life="x"), 4, 5)
    assert _lives(_run(state, _gd(1, 3, True)))[:3] == [46, 37, 37]


def test_an_eliminated_opponent_keeps_every_field() -> None:
    state = _out_at(_game(), 4, 5)
    assert _seat(_run(state, _gd(1, 3, True)), 4) == _seat(state, 4)


def test_with_no_opponent_left_the_event_is_valid_and_changes_only_last_seq() -> None:
    state = _out_at(_out_at(_out_at(_game(), 2, 5), 3, 5), 4, 5)
    for gain in (True, False):
        after = _run(state, _gd(1, 3, gain))
        assert _canon(after) == _canon(state.model_copy(update={"last_seq": state.last_seq + 1}))


def test_a_seat_already_at_0_life_and_still_in_the_game_is_drained_and_eliminated() -> None:
    state = _with_seat(_game(3), 2, life=0)
    seat = _seat(_run(state, _gd(1, 1, False)), 2)
    assert (seat.life, seat.elimination_reason, seat.eliminated_by) == (-1, "life", 1)


def test_a_seat_that_reaches_exactly_0_is_eliminated_and_one_above_is_not() -> None:
    state = _with_seat(_with_seat(_game(3), 2, life=3), 3, life=4)
    after = _run(state, _gd(1, 3, False))
    assert (_seat(after, 2).life, _seat(after, 2).eliminated_at_seq) == (0, after.last_seq)
    assert (_seat(after, 3).life, _seat(after, 3).eliminated_at_seq) == (1, None)


def test_the_entries_share_one_seq_and_round_and_the_source_is_never_eliminated() -> None:
    state = _game(8).model_copy(update={"round": 3})
    after = _run(state, _gd(5, 999, True))
    others = [s for s in after.seats if s.seat != 5]
    assert {s.eliminated_at_seq for s in others} == {after.last_seq}
    assert all(s.eliminated_round == 3 for s in others)
    assert all(s.eliminated_by == 5 and s.elimination_reason == "life" for s in others)
    assert _seat(after, 5).life == 40 + 7 * 999
    assert _seat(after, 5).eliminated_at_seq is None
    assert after.no_winner is False
    assert after.winner_seat == 5


def test_commander_damage_poison_counters_and_the_turn_are_untouched() -> None:
    before = _run(
        _game(),
        make_event(
            "commander_damage",
            {"source_seat": 1, "commander": 0, "target_seat": 2, "amount": 5},
        ),
        make_event("poison_changed", {"seat": 3, "delta": 4}),
        make_event("counter_changed", {"seat": 4, "counter": "energy", "delta": 2}),
    )
    after = _run(before, _gd(1, 3, True))
    assert after.commander_damage == before.commander_damage
    assert [(s.poison, s.energy, s.experience) for s in after.seats] == [
        (s.poison, s.energy, s.experience) for s in before.seats
    ]
    assert (after.active_seat, after.turn, after.round) == (1, 1, 1)
    assert after.settings == before.settings
    assert after.order == before.order


# --- numbers in the state (check 6): all or nothing --------------------------------------------


def test_a_drained_seat_whose_life_is_not_an_integer_rejects_the_whole_event() -> None:
    state = _with_seat(_game(), 3, life="40")
    result = apply(state, _gd(1, 3, True))
    assert isinstance(result, ApplyError)
    assert result.error.code == "invalid_amount"


@pytest.mark.parametrize("life", [True, 4.5, None, [], {}, "x"])
def test_a_life_that_is_not_an_integer_is_invalid_amount(life: Any) -> None:
    state = _with_seat(_game(), 2, life=life)
    assert _code(state, _gd(1, 1, False)) == "invalid_amount"


def test_the_source_life_is_read_only_when_gain_is_true() -> None:
    state = _with_seat(_game(), 1, life="x")
    assert _code(state, _gd(1, 3, True)) == "invalid_amount"
    assert _lives(_run(state, _gd(1, 3, False)))[1:] == [37, 37, 37]


def test_with_gain_true_and_nobody_to_drain_an_unreadable_source_life_is_invalid_amount() -> None:
    state = _out_at(_with_seat(_game(2), 1, life="x"), 2, 5)
    assert _code(state, _gd(1, 3, True)) == "invalid_amount"
    assert _code(state, _gd(1, 3, False)) == "ok"


def test_the_gain_and_the_drain_may_not_leave_the_safe_range() -> None:
    top = _all_lives(_game(), MAX)
    assert _code(top, _gd(1, 3, True)) == "invalid_amount"
    assert _lives(_run(top, _gd(1, 3, False))) == [MAX, MAX - 3, MAX - 3, MAX - 3]
    # exactly at the bound: seat 1 at MAX - 9 gains 9 and reaches MAX
    assert _seat(_run(_with_seat(top, 1, life=MAX - 9), _gd(1, 3, True)), 1).life == MAX
    assert _code(_with_seat(top, 1, life=MAX - 8), _gd(1, 3, True)) == "invalid_amount"
    low = _all_lives(_game(), -MAX)
    assert _code(low, _gd(1, 1, False)) == "invalid_amount"
    # a drain that ends exactly on -MAX is valid
    assert _lives(_run(_all_lives(_game(), -MAX + 1), _gd(1, 1, False)))[1:] == [-MAX] * 3
    # one opponent at the bound and the rest fine: nobody is drained
    assert _code(_with_seat(_game(), 3, life=-MAX), _gd(1, 1, True)) == "invalid_amount"


def test_a_life_outside_the_safe_range_is_not_an_integer() -> None:
    assert _code(_with_seat(_game(), 2, life=MAX + 1), _gd(1, 1, False)) == "invalid_amount"
    assert _code(_with_seat(_game(), 2, life=-MAX - 1), _gd(1, 1, False)) == "invalid_amount"


def test_a_rejected_event_changes_nothing() -> None:
    state = _with_seat(_game(), 4, life=-MAX)
    before = _canon(state)
    assert _code(state, _gd(1, 3, True)) == "invalid_amount"
    assert _canon(state) == before


def test_an_accepted_event_does_not_mutate_the_state_it_was_given() -> None:
    state = _run(_game(), _monarch(3), _lc(2, -38), _lc(3, -38))
    before = _canon(state)
    seats_before = [s.model_copy(deep=True) for s in state.seats]
    order_before = list(state.order)
    accept(state, _gd(1, 3, True))
    assert _canon(state) == before
    assert state.seats == seats_before
    assert state.order == order_before


# --- the hand-off of the monarch and the initiative (rows 1 to 6 of 4.8) -----------------------


def _crowns(state: GameState) -> tuple[int | None, int | None]:
    return state.monarch, state.initiative


def _table(active: int, monarch: int | None, initiative: int | None, *low: int) -> GameState:
    """A started 4-seat game with the given active seat, monarch and initiative; ``low`` at 2."""
    state = _game()
    for _ in range(1, active):
        state = accept(state, _pass())
    if monarch is not None:
        state = accept(state, _monarch(monarch))
    if initiative is not None:
        state = accept(state, _initiative(initiative))
    return _run(state, *[_lc(seat, -38) for seat in low])


def test_row_1_the_active_source_takes_both() -> None:
    assert _crowns(_run(_table(1, 3, 2, 2, 3), _gd(1, 3, True))) == (1, 1)


def test_row_2_every_opponent_out_the_only_survivor_takes_both() -> None:
    after = _run(_table(1, 2, 3, 1, 2, 3), _gd(4, 3, True))
    assert _crowns(after) == (4, 4)
    assert after.active_seat == 1
    assert _in_game(after) == [4]
    assert after.no_winner is False
    assert after.winner_seat == 4
    assert after.phase == "ending"


def test_row_3_an_active_opponent_that_survives_takes_both() -> None:
    assert _crowns(_run(_table(1, 2, 3, 2, 3), _gd(4, 3, True))) == (1, 1)


def test_row_4_the_active_seat_is_out_with_the_holders_the_next_survivor_takes_both() -> None:
    assert _crowns(_run(_table(2, 2, 3, 2, 3), _gd(1, 3, True))) == (4, 4)


def test_row_5_the_scan_skips_the_eliminated_seats_and_wraps() -> None:
    assert _crowns(_run(_table(3, 4, 3, 3, 4), _gd(2, 3, True))) == (1, 1)


def test_row_6_nobody_who_holds_a_crown_is_out_so_nothing_changes() -> None:
    assert _crowns(_run(_table(1, 1, 4, 2, 3), _gd(1, 3, True))) == (1, 4)


def test_a_crown_never_ends_on_an_eliminated_seat_nor_null_while_the_source_stands() -> None:
    for monarch in range(1, 5):
        for initiative in range(1, 5):
            for active in range(1, 5):
                after = _run(_table(active, monarch, initiative, 1, 2, 3, 4), _gd(1, 3, True))
                assert 1 in _in_game(after)
                for key in _crowns(after):
                    assert key is not None
                    assert key in _in_game(after)


# --- a brute-force oracle written from the contract --------------------------------------------


class _Rng:
    """The generator of ``group-drain.test.ts``, bit for bit.

    The TypeScript one multiplies in doubles, so its product loses low bits above 2^53; floats here
    give the same rounding. Plain integers would run different cases.
    """

    def __init__(self, seed: int) -> None:
        self.x = float(seed)

    def next(self) -> float:
        self.x = (self.x * 1103515245.0 + 12345.0) % 2147483648.0
        return self.x / 2147483648.0

    def pick(self, n: int) -> int:
        return math.floor(self.next() * n)


def _next_survivor(order: list[int], active: int | None, alive: set[int]) -> int | None:
    """The next surviving seat after ``active`` in ``order``, scanning ``active`` itself last."""
    at = -1 if active is None else order.index(active)
    for step in range(1, len(order) + 1):
        candidate = order[(at + step) % len(order)]
        if candidate in alive:
            return candidate
    return None


def test_the_oracle_matches_1500_random_tables() -> None:
    rng = _Rng(617)
    for _ in range(1500):
        count = 2 + rng.pick(7)
        state = _game(count)
        k = 0
        while k < rng.pick(4):  # the bound is drawn again on every pass, as in the TypeScript test
            from_seat = 1 + rng.pick(count)
            to_seat = 1 + rng.pick(count)
            state = accept(
                state,
                make_event("seat_moved", {"from": from_seat, "to": to_seat, "correction": True}),
            )
            k += 1
        out = dict.fromkeys(range(1, count + 1), False)
        for seat_id in range(1, count + 1):
            roll = rng.next()
            still_in = sum(1 for gone in out.values() if not gone)
            if roll < 0.2 and still_in > 1:
                state = accept(state, _concede(seat_id))
                out[seat_id] = True
            elif roll < 0.6:
                state = accept(state, _lc(seat_id, 1 + rng.pick(12) - 40))
        alive = _in_game(state)
        monarch = alive[rng.pick(len(alive))]
        initiative = alive[rng.pick(len(alive))]
        state = _run(state, _monarch(monarch), _initiative(initiative))
        source = alive[rng.pick(len(alive))]
        amount = 1 + rng.pick(15)
        gain = rng.next() < 0.5
        before = state

        # the oracle, from 4.8
        drained = [seat_id for seat_id in alive if seat_id != source]
        want = {s.seat: s.life for s in before.seats}
        for seat_id in drained:
            want[seat_id] -= amount
        if gain:
            want[source] += amount * len(drained)
        dead = [seat_id for seat_id in drained if want[seat_id] <= 0]
        survivors = {seat_id for seat_id in alive if seat_id not in dead}

        def holder(
            held: int | None,
            before: GameState = before,
            dead: list[int] = dead,
            survivors: set[int] = survivors,
        ) -> int | None:
            if held is None or held not in dead:
                return held
            if before.active_seat is not None and before.active_seat in survivors:
                return before.active_seat
            return _next_survivor(before.order, before.active_seat, survivors)

        after = accept(before, _gd(source, amount, gain))
        for seat in after.seats:
            assert seat.life == want[seat.seat]
            was = _seat(before, seat.seat)
            if was.eliminated_at_seq is not None:
                assert seat == was
            elif seat.seat in dead:
                assert (
                    seat.elimination_reason,
                    seat.eliminated_by,
                    seat.eliminated_at_seq,
                    seat.eliminated_round,
                ) == ("life", source, after.last_seq, 1)
            else:
                assert seat.eliminated_at_seq is None
        assert _crowns(after) == (holder(before.monarch), holder(before.initiative))
        assert after.no_winner is False
        standing = [s.seat for s in after.seats if s.eliminated_at_seq is None]
        assert (after.phase, after.winner_seat) == (
            ("ending", standing[0]) if len(standing) == 1 else ("active", None)
        )
        assert after.order == before.order
        assert after.active_seat == before.active_seat
