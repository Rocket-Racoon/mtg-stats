"""Acceptance tests of S-6.1.7 (group drain: each opponent loses N), the Python twin of
``packages/game-core/src/acceptance-s617.test.ts``: same cases, same numbers.

Written from the five acceptance criteria of the story (issue #211), from the note S-6.1.3 left on
the issue (shared vectors for several seats eliminated by one event, and for earlier eliminations
keeping their own seq) and from CONTRACT.md 3, 4.1, 4.2, 4.4.10, 4.5.1, 4.5.2, 4.5.3, 4.7.6, 4.8, 6
and 8, not from the handlers. The shared vectors (``test_vectors.py``) are the primary proof for
everything reachable through events. This file adds the criteria with their own numbers, built
through real events from ``game_created``, the check list and the example tables parsed from the
contract (so the document and the code cannot drift), the fold without the event (criterion 5), the
phases and stored numbers no log reaches, purity, and an oracle written from the contract's words
over seeded generated cases. The generator is Park-Miller, exact in both languages.

Where the criteria and the contract differ in words (the contract wins, 4.1 and 4.8):

- Criterion 4 says an amount outside 1 to 999 is ``invalid_amount``. That holds for every integer.
  A value that is not an integer at all (a fraction, a string, a boolean, ``null``, absent, ``NaN``,
  an integer beyond 2^53 - 1) is ``invalid_payload``, as for the S-6.1.3 to S-6.1.5 handlers.
- Criterion 3 says that if only seat 1 is left, seat 1 is the provisional winner (S-6.7.1). The
  provisional winner is S-6.7.1's: 4.5.2 sets ``winner_seat``, ``win_condition`` and ``phase``
  alone. What the reducer owes this story is that seat 1 is the only seat in the game,
  ``no_winner`` is ``False`` and ``winner_seat`` is ``None``.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from app.games.core import (
    REDUCER_ERROR_CODES,
    ApplyError,
    GameState,
    ReplayError,
    ReplayOk,
    apply,
    initial_state,
    replay,
)
from app.games.core import canonical_json as canonical
from app.games.tests.lobby_helpers import GAME_ID, accept, lobby, make_event
from app.games.tests.repo_files import VECTORS_DIR, contract_text, require

MAX_SAFE = 9007199254740991
ABSENT: Any = object()  # a payload key that is not written at all
Event = dict[str, Any]
MONARCH_KEYS = ("monarch", "initiative")
# A checksum of the labels and steps of the first 100 generated cases (the TypeScript twin has the
# same number).
CHECKSUM_OF_FIRST_100_CASES = 376810966


def ev(event_type: str, payload: dict[str, Any] | None = None) -> Event:
    return make_event(event_type, payload)


def gd(source: Any, amount: Any, gain: Any = True) -> Event:
    """``group_drain {source_seat, amount, gain}``; ``ABSENT`` leaves the key out."""
    payload: dict[str, Any] = {}
    if source is not ABSENT:
        payload["source_seat"] = source
    if amount is not ABSENT:
        payload["amount"] = amount
    if gain is not ABSENT:
        payload["gain"] = gain
    return ev("group_drain", payload)


def lc(seat: int, delta: int, source: Any = ABSENT) -> Event:
    payload: dict[str, Any] = {"seat": seat, "delta": delta}
    if source is not ABSENT:
        payload["source_seat"] = source
    return ev("life_changed", payload)


def concede(seat: int) -> Event:
    return ev("player_conceded", {"seat": seat})


def declare(seat: int, cause: Any = ABSENT) -> Event:
    payload: dict[str, Any] = {"seat": seat}
    if cause is not ABSENT:
        payload["cause"] = cause
    return ev("player_eliminated", payload)


def cd(source: int, commander: int, target: int, amount: int) -> Event:
    return ev(
        "commander_damage",
        {"source_seat": source, "commander": commander, "target_seat": target, "amount": amount},
    )


def pc(seat: int, delta: int, source: Any = ABSENT) -> Event:
    payload: dict[str, Any] = {"seat": seat, "delta": delta}
    if source is not ABSENT:
        payload["source_seat"] = source
    return ev("poison_changed", payload)


def turn() -> Event:
    return ev("turn_passed")


def monarch_set(seat: int) -> Event:
    return ev("monarch_set", {"seat": seat})


def initiative_set(seat: int) -> Event:
    return ev("initiative_set", {"seat": seat})


def joined(seat: int) -> Event:
    return ev("seat_joined", {"seat": seat, "player_id": None, "name": f"Seat {seat}"})


def started(first: int = 1) -> Event:
    return ev("game_started", {"first_seat": first, "started_at": "2026-11-21T12:00:00.000Z"})


def run(state: GameState, *events: Event) -> GameState:
    for event in events:
        state = accept(state, event)
    return state


def lobby_log(*, count: int = 4, life: int = 40) -> list[Event]:
    """The lobby of a game as a real log: ``game_created`` and the seats, no start."""
    settings = {
        "starting_life": life,
        "commander_damage_threshold": 21,
        "poison_threshold": 10,
        "trust_mode": "casual",
    }
    return [ev("game_created", {"settings": settings}), *(joined(i) for i in range(1, count + 1))]


def lobby_of(**opts: Any) -> GameState:
    return run(lobby(), *lobby_log(**opts))


def game(*, first: int = 1, **opts: Any) -> GameState:
    """A started game built from ``game_created``, seat 1 first unless ``first`` says otherwise."""
    return run(lobby_of(**opts), started(first))


def raw_game(settings: dict[str, Any], count: int = 4) -> GameState:
    """The same game from the placeholder settings of ``initial_state`` (not validated)."""
    state = initial_state(GAME_ID, settings)
    return run(state, *(joined(i) for i in range(1, count + 1)), started(1))


def seat_of(state: GameState, seat_id: int) -> Any:
    return next(s for s in state.seats if s.seat == seat_id)


def lives(state: GameState) -> list[Any]:
    return [s.life for s in state.seats]


def in_game(state: GameState) -> list[int]:
    return [s.seat for s in state.seats if s.eliminated_at_seq is None]


def in_phase(state: GameState, phase: str) -> GameState:
    return state.model_copy(
        update={"phase": phase, "resume_phase": "active" if phase == "abandoned" else None}
    )


def with_seat(state: GameState, seat_id: int, **changes: Any) -> GameState:
    seats = [s.model_copy(update=changes) if s.seat == seat_id else s for s in state.seats]
    return state.model_copy(update={"seats": seats})


def canon(state: GameState) -> str:
    return canonical(state.to_json_value())


def plain(state: GameState) -> dict[str, Any]:
    return copy.deepcopy(state.to_json_value())


DRAIN_SEAT_KEYS = (
    "life",
    "elimination_reason",
    "eliminated_by",
    "eliminated_at_seq",
    "eliminated_round",
    "elimination_cause",
)
DRAIN_TOP_KEYS = ("monarch", "initiative", "last_seq")


def strip_drain_fields(value: dict[str, Any]) -> str:
    """A plain state without the fields a group drain may change (4.8), as canonical text."""
    copied = copy.deepcopy(value)
    for seat in copied["seats"]:
        for key in DRAIN_SEAT_KEYS:
            seat.pop(key, None)
    for key in DRAIN_TOP_KEYS:
        copied.pop(key, None)
    return canonical(copied)


def everything_else(state: GameState) -> str:
    """The canonical state without the fields a group drain is allowed to change."""
    return strip_drain_fields(plain(state))


def eliminated_at(state: GameState, seq: int) -> list[int]:
    return [s.seat for s in state.seats if s.eliminated_at_seq == seq]


def code_of(state: GameState, event: Event) -> str:
    """``ok`` when the event is accepted, otherwise the error code."""
    result = apply(state, event)
    return str(result.error.code) if isinstance(result, ApplyError) else "ok"


# Every kind of earlier elimination that exists, for a seat: (name, events, reason, by, cause).
Killer = tuple[str, Callable[[int], list[Event]], str, int | None, str | None]
KILLERS: list[Killer] = [
    ("a concession", lambda s: [concede(s)], "concession", None, None),
    ("a host elimination", lambda s: [declare(s, "mill")], "declared", None, "mill"),
    ("life loss", lambda s: [lc(s, -45, 1)], "life", 1, None),
    ("commander damage", lambda s: [cd(1, 0, s, 21)], "commander_damage", 1, None),
    ("poison", lambda s: [pc(s, 10, 1)], "poison", 1, None),
]
KILLER_IDS = [k[0].replace(" ", "-") for k in KILLERS]

# --- parsing the contract -------------------------------------------------------------------------


def section(heading_prefix: str) -> str:
    lines = contract_text().split("\n")
    start = next(i for i, line in enumerate(lines) if line.startswith(heading_prefix))
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.match(r"^#{1,4} ", lines[i]):
            end = i
            break
    return "\n".join(lines[start:end])


def numbered_codes(text: str) -> list[str]:
    """The first reducer error code in each numbered item of a text, in order."""
    out: list[str] = []
    for item in re.finditer(r"^\d+\. (.*)$", text, flags=re.MULTILINE):
        tokens = re.findall(r"`([a-z_]+)`", item.group(1))
        code = next((t for t in tokens if t in REDUCER_ERROR_CODES), None)
        if code is not None:
            out.append(code)
    return out


def tables(text: str) -> list[list[list[str]]]:
    """Each table of a text, as the rows whose first cell is a number, cells trimmed."""
    out: list[list[list[str]]] = []
    current: list[list[str]] | None = None
    for line in text.split("\n"):
        if not line.startswith("|"):
            current = None
            continue
        if current is None:
            current = []
            out.append(current)
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        if re.fullmatch(r"\d+", cells[0]):
            current.append(cells)
    return out


def numbers_in(text: str) -> list[int]:
    return [int(m) for m in re.findall(r"-?\d+", text)]


def s48() -> str:
    return section("### 4.8 ")


def s48_tables() -> list[list[list[str]]]:
    return tables(s48())


def checks_48() -> list[str]:
    return numbered_codes(s48())


# --- the contract text ----------------------------------------------------------------------------

SEVEN = ["invalid_payload", "invalid_phase", "unknown_seat", "seat_eliminated"]


def test_4_8_lists_six_checks_shape_phase_unknown_seat_seat_eliminated_amount_numbers() -> None:
    assert checks_48() == [*SEVEN, "invalid_amount", "invalid_amount"]


def test_the_first_four_checks_of_4_8_are_the_order_of_4_5_1() -> None:
    shared = numbered_codes(section("#### 4.5.1 "))[:4]
    assert shared == SEVEN
    assert checks_48()[:4] == shared


def test_4_8_has_two_tables_the_hand_off_6_rows_and_the_worked_examples_16_rows() -> None:
    found = s48_tables()
    assert len(found) == 2
    assert [int(r[0]) for r in found[0]] == [1, 2, 3, 4, 5, 6]
    assert [int(r[0]) for r in found[1]] == list(range(1, 17))


def test_the_registry_row_of_group_drain_gives_the_payload_keys_of_the_story() -> None:
    row = next(
        line
        for line in contract_text().split("\n")
        if line.startswith("| `group_drain`") and "S-6.1.7" in line
    )
    assert "`source_seat`, `amount`, `gain` (boolean)" in row


def test_4_8_says_only_the_reason_life_can_fire_and_the_full_draw_can_never_fire() -> None:
    text = s48()
    assert "only the reason `life` can fire" in text
    assert "a group drain never eliminates every seat that is still in the game" in text


def test_4_8_and_4_1_give_the_amount_range_1_to_999_and_3_2_the_default_40() -> None:
    assert "is below 1 or above 999: `invalid_amount`" in s48()
    row = next(
        line for line in section("### 3.2 ").split("\n") if line.startswith("| `starting_life`")
    )
    assert "| 1 to 999 " in row
    assert lobby().settings.starting_life == 40


def test_the_routine_entries_4_8_relies_on_are_one_call_in_ascending_seat_order() -> None:
    text = s48()
    assert "The handler makes **one call** to the routine" in text
    assert "in **ascending seat id**" in text


def test_every_vector_family_the_contract_names_for_s_6_1_7_exists() -> None:
    names = re.findall(r"`((?:accept|reject)-group-drain-[a-z0-9-]+)(\*?)`", contract_text())
    assert len(names) >= 4
    files = [p.name for p in require(VECTORS_DIR).glob("*.json")]
    for stem, star in names:
        if star:
            assert any(f.startswith(stem) for f in files), stem
        else:
            assert f"{stem}.json" in files, stem


# --- criterion 1 ----------------------------------------------------------------------------------


def test_criterion_1_4_seats_at_40_source_1_amount_3_gain_true_gives_49_37_37_37() -> None:
    before = game()
    assert lives(before) == [40, 40, 40, 40]
    after = run(before, gd(1, 3, True))
    assert lives(after) == [49, 37, 37, 37]
    assert in_game(after) == [1, 2, 3, 4]
    assert after.last_seq == before.last_seq + 1


def test_criterion_1_the_total_is_9_three_opponents_times_3() -> None:
    assert seat_of(run(game(), gd(1, 3, True)), 1).life == 40 + 3 * 3


def test_criterion_1_gain_false_leaves_seat_1_at_40() -> None:
    assert lives(run(game(), gd(1, 3, False))) == [40, 37, 37, 37]


def test_criterion_1_gain_true_and_false_on_the_same_log_differ_only_in_the_source_life() -> None:
    base = game()
    gained = run(base, gd(1, 3, True))
    kept = run(base, gd(1, 3, False))
    assert seat_of(gained, 1).life == 49
    assert seat_of(kept, 1).life == 40
    assert canon(with_seat(gained, 1, life=40)) == canon(kept)


@pytest.mark.parametrize("source", [2, 3, 4])
def test_criterion_1_a_source_that_is_not_the_active_seat_gains_9_and_the_others_lose_3(
    source: int,
) -> None:
    after = run(game(), gd(source, 3, True))
    for seat in (1, 2, 3, 4):
        assert seat_of(after, seat).life == (49 if seat == source else 37)
    assert after.active_seat == 1


@pytest.mark.parametrize("source", [2, 3, 4])
def test_criterion_1_a_source_with_gain_false_keeps_its_40(source: int) -> None:
    after = run(game(), gd(source, 3, False))
    for seat in (1, 2, 3, 4):
        assert seat_of(after, seat).life == (40 if seat == source else 37)


def test_criterion_1_first_seat_3_active_and_source_1_gives_49_37_37_37() -> None:
    before = game(first=3)
    assert before.active_seat == 3
    assert lives(run(before, gd(1, 3, True))) == [49, 37, 37, 37]


def test_criterion_1_amount_1_is_the_smallest_drain_39_39_39_and_the_source_at_43() -> None:
    assert lives(run(game(), gd(1, 1, True))) == [43, 39, 39, 39]


def test_criterion_1_amount_999_takes_every_opponent_to_minus_959_and_eliminates_them() -> None:
    before = game()
    after = run(before, gd(1, 999, True))
    assert lives(after) == [40 + 2997, -959, -959, -959]
    assert in_game(after) == [1]
    assert eliminated_at(after, before.last_seq + 1) == [2, 3, 4]


def test_criterion_1_only_the_lives_the_eliminations_the_crowns_and_last_seq_change() -> None:
    before = run(game(), cd(1, 0, 2, 5), pc(2, 3), monarch_set(3), initiative_set(4), turn())
    after = run(before, gd(1, 3, True))
    assert everything_else(after) == everything_else(before)
    assert (after.monarch, after.initiative) == (3, 4)
    assert after.commander_damage == before.commander_damage
    assert (after.active_seat, after.turn, after.round) == (2, 2, 1)
    assert after.no_winner is False
    assert (after.winner_seat, after.win_condition, after.phase) == (None, None, "active")


def test_criterion_1_the_same_numbers_from_the_default_settings_of_initial_state() -> None:
    assert lives(run(raw_game({}), gd(1, 3, True))) == [49, 37, 37, 37]
    assert lives(run(raw_game({}), gd(1, 3, False))) == [40, 37, 37, 37]


def test_criterion_1_a_different_table_5_seats_at_30_source_2_amount_4_gain_16() -> None:
    after = run(game(count=5, life=30), gd(2, 4, True))
    assert lives(after) == [26, 46, 26, 26, 26]


def test_criterion_1_two_group_drains_in_a_row_compound() -> None:
    assert lives(run(game(), gd(1, 3, True), gd(1, 3, True))) == [58, 34, 34, 34]


# --- criterion 2 ----------------------------------------------------------------------------------


def killed(kill: Callable[[int], list[Event]]) -> GameState:
    return run(game(), *kill(4))


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_2_the_earlier_elimination_is_a_real_one_of_the_kind_named(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    out = seat_of(killed(kill), 4)
    assert (out.elimination_reason, out.eliminated_by, out.elimination_cause) == (reason, by, cause)
    assert out.eliminated_at_seq == game().last_seq + 1


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_2_only_seats_2_and_3_lose_3_and_seat_1_gains_6(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    after = run(killed(kill), gd(1, 3, True))
    assert [seat_of(after, i).life for i in (1, 2, 3)] == [46, 37, 37]
    assert in_game(after) == [1, 2, 3]


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_2_with_gain_false_seat_1_stays_at_40(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    after = run(killed(kill), gd(1, 3, False))
    assert [seat_of(after, i).life for i in (1, 2, 3)] == [40, 37, 37]


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_2_seat_4_is_untouched_every_field_the_elimination_fields_included(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    start = killed(kill)
    after = run(start, gd(1, 3, True))
    assert seat_of(after, 4) == seat_of(start, 4)


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_2_nobody_else_is_eliminated_the_full_draw_does_not_fire(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    start = killed(kill)
    after = run(start, gd(1, 3, True))
    assert after.no_winner is False
    assert everything_else(after) == everything_else(start)
    assert after.last_seq == start.last_seq + 1


def test_criterion_2_two_seats_eliminated_earlier_only_seat_2_loses_3_and_seat_1_gains_3() -> None:
    after = run(game(), concede(3), declare(4), gd(1, 3, True))
    assert [seat_of(after, i).life for i in (1, 2, 3, 4)] == [43, 37, 40, 40]


def test_criterion_2_the_seat_eliminated_is_the_middle_one_seats_2_and_4_lose_3() -> None:
    after = run(game(), concede(3), gd(1, 3, True))
    assert [seat_of(after, i).life for i in (1, 2, 3, 4)] == [46, 37, 40, 37]


# --- criterion 3 ----------------------------------------------------------------------------------


def at_two(**opts: Any) -> GameState:
    """Seats 2 and 3 brought to 2 life by life_changed events, as the criterion has it."""
    return run(game(**opts), lc(2, -38), lc(3, -38))


def test_criterion_3_seats_2_and_3_are_at_2_life_and_still_in_the_game() -> None:
    before = at_two()
    assert [seat_of(before, i).life for i in (2, 3)] == [2, 2]
    assert in_game(before) == [1, 2, 3, 4]


def test_criterion_3_a_drain_of_3_eliminates_both_with_reason_life_by_1_at_the_seq() -> None:
    before = at_two()
    after = run(before, gd(1, 3, True))
    seq = before.last_seq + 1
    for seat_id in (2, 3):
        seat = seat_of(after, seat_id)
        assert seat.life == -1
        assert seat.elimination_reason == "life"
        assert seat.eliminated_by == 1
        assert seat.eliminated_at_seq == seq
        assert seat.eliminated_round == 1
        assert seat.elimination_cause is None
    assert after.last_seq == seq


def test_criterion_3_both_share_the_seq_a_server_assigned_to_the_event() -> None:
    before = at_two()
    seq = before.last_seq + 1
    event = make_event("group_drain", {"source_seat": 1, "amount": 3, "gain": True}, seq=seq)
    after = run(before, event)
    assert seat_of(after, 2).eliminated_at_seq == seq
    assert seat_of(after, 3).eliminated_at_seq == seq


def test_criterion_3_seat_4_survives_at_37_seat_1_gains_9_to_49_and_nobody_has_won() -> None:
    after = run(at_two(), gd(1, 3, True))
    assert in_game(after) == [1, 4]
    assert [seat_of(after, i).life for i in (1, 4)] == [49, 37]
    assert after.no_winner is False
    assert after.winner_seat is None


def test_criterion_3_seat_4_already_eliminated_seat_1_is_alone_at_46_with_gain() -> None:
    before = run(game(), concede(4), lc(2, -38), lc(3, -38))
    after = run(before, gd(1, 3, True))
    assert in_game(after) == [1]
    assert seat_of(after, 1).life == 46
    assert seat_of(after, 4).eliminated_at_seq == before.last_seq - 2
    assert eliminated_at(after, after.last_seq) == [2, 3]
    assert after.no_winner is False
    assert after.winner_seat == 1


# Criterion 3: the only seat left is the provisional winner (S-6.7.1, CONTRACT.md 4.5.2).
def test_criterion_3_a_3_seat_game_both_opponents_out_at_once_leave_seat_1_alone() -> None:
    before = run(game(count=3), lc(2, -38), lc(3, -38))
    after = run(before, gd(1, 3, True))
    assert in_game(after) == [1]
    assert eliminated_at(after, after.last_seq) == [2, 3]
    seat = seat_of(after, 1)
    assert (seat.life, seat.eliminated_at_seq) == (46, None)
    assert after.no_winner is False
    assert (after.winner_seat, after.win_condition, after.phase) == (1, None, "ending")
    assert (after.active_seat, after.turn, after.round) == (1, 1, 1)


def test_criterion_3_every_opponent_at_2_1_and_3_life_is_out_at_once_the_source_stands() -> None:
    before = run(game(), lc(2, -38), lc(3, -39), lc(4, -37))
    after = run(before, gd(1, 3, True))
    assert [seat_of(after, i).life for i in (2, 3, 4)] == [-1, -2, 0]
    assert eliminated_at(after, after.last_seq) == [2, 3, 4]
    for seat_id in (2, 3, 4):
        seat = seat_of(after, seat_id)
        assert (seat.elimination_reason, seat.eliminated_by) == ("life", 1)
    seat_1 = seat_of(after, 1)
    assert (seat_1.life, seat_1.eliminated_at_seq) == (49, None)
    assert after.no_winner is False
    assert after.winner_seat == 1


def test_criterion_3_0_or_less_eliminates_3_life_at_amount_3_is_out_4_life_is_not() -> None:
    before = run(game(), lc(2, -37), lc(3, -36), lc(4, -38))
    after = run(before, gd(1, 3, True))
    assert [seat_of(after, i).life for i in (2, 3, 4)] == [0, 1, -1]
    assert in_game(after) == [1, 3]
    assert eliminated_at(after, after.last_seq) == [2, 4]


def test_criterion_3_eliminated_round_is_the_round_of_the_state_when_the_drain_was_applied() -> (
    None
):
    round_two = run(game(), turn(), turn(), turn(), turn())
    assert round_two.round == 2
    after = run(run(round_two, lc(2, -38), lc(3, -38)), gd(1, 3, True))
    assert [seat_of(after, i).eliminated_round for i in (2, 3)] == [2, 2]
    assert after.round == 2


def test_criterion_3_the_total_counts_the_seats_it_eliminates_3_each_9_in_all() -> None:
    assert seat_of(run(at_two(), gd(1, 3, True)), 1).life == 40 + 9


def test_criterion_3_without_gain_the_source_keeps_its_life_while_opponents_are_out() -> None:
    after = run(at_two(), gd(1, 3, False))
    assert seat_of(after, 1).life == 40
    assert eliminated_at(after, after.last_seq) == [2, 3]


@pytest.mark.parametrize("gain", [True, False])
def test_criterion_3_the_source_is_never_eliminated_by_its_own_drain_even_at_1_life(
    gain: bool,
) -> None:
    after = run(run(game(), lc(1, -39)), gd(1, 3, gain))
    assert seat_of(after, 1).eliminated_at_seq is None
    assert seat_of(after, 1).life == (10 if gain else 1)


def test_criterion_3_a_seat_at_0_life_still_in_the_game_unvalidated_is_drained_and_out() -> None:
    after = run(raw_game({"starting_life": 0}), gd(1, 1, True))
    assert lives(after) == [3, -1, -1, -1]
    assert eliminated_at(after, after.last_seq) == [2, 3, 4]


# --- criterion 4 ----------------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [0, -1, -3, -999, -1000, 1000, 1001, 5000])
def test_criterion_4_an_amount_outside_1_to_999_is_invalid_amount(amount: int) -> None:
    assert code_of(game(), gd(1, amount)) == "invalid_amount"


@pytest.mark.parametrize("amount", [1, 2, 998, 999])
def test_criterion_4_an_amount_inside_1_to_999_is_accepted(amount: int) -> None:
    assert code_of(game(), gd(1, amount)) == "ok"


# Criterion 4 says "an amount outside 1 to 999 is invalid_amount". For a value that is not an
# integer, 4.1 and 4.8 say invalid_payload: the amount cannot even be compared with the range.
NON_INTEGER_AMOUNTS: list[tuple[str, Any]] = [
    ("a fraction", 1.5),
    ("a string", "3"),
    ("true", True),
    ("false", False),
    ("null", None),
    ("an array", [3]),
    ("an object", {}),
    ("NaN", float("nan")),
    ("an infinity", float("inf")),
    ("2^53", MAX_SAFE + 1),
    ("-2^53", -MAX_SAFE - 1),
    ("absent", ABSENT),
]


@pytest.mark.parametrize(
    "amount", [a for _, a in NON_INTEGER_AMOUNTS], ids=[n for n, _ in NON_INTEGER_AMOUNTS]
)
def test_criterion_4_an_amount_that_is_not_an_integer_is_invalid_payload_not_invalid_amount(
    amount: Any,
) -> None:
    assert code_of(game(), gd(1, amount)) == "invalid_payload"


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_4_a_source_eliminated_by_each_kind_is_seat_eliminated_whatever_the_amount(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    state = killed(kill)
    for amount in (3, 1, 999, 0, 1000, -1):
        assert code_of(state, gd(4, amount, True)) == "seat_eliminated", amount
        assert code_of(state, gd(4, amount, False)) == "seat_eliminated", amount


@pytest.mark.parametrize(("name", "kill", "reason", "by", "cause"), KILLERS, ids=KILLER_IDS)
def test_criterion_4_the_rejection_changes_nothing_and_the_other_seats_can_still_drain(
    name: str,
    kill: Callable[[int], list[Event]],
    reason: str,
    by: int | None,
    cause: str | None,
) -> None:
    state = killed(kill)
    snapshot = canon(state)
    result = apply(state, gd(4, 3, True))
    assert isinstance(result, ApplyError)
    assert result.error.code == "seat_eliminated"
    assert canon(state) == snapshot
    assert code_of(state, gd(2, 3, True)) == "ok"


def test_criterion_4_a_source_eliminated_by_an_earlier_group_drain_is_seat_eliminated() -> None:
    state = run(game(), lc(2, -38), gd(1, 3, True))
    assert seat_of(state, 2).eliminated_by == 1
    assert code_of(state, gd(2, 3, True)) == "seat_eliminated"


@pytest.mark.parametrize("source", [5, 6, 7, 8])
def test_criterion_4_a_source_not_at_a_4_seat_table_is_unknown_seat(source: int) -> None:
    assert code_of(game(), gd(source, 3)) == "unknown_seat"


def test_criterion_4_seat_4_is_unknown_at_a_3_seat_table() -> None:
    assert code_of(game(count=3), gd(4, 3)) == "unknown_seat"


@pytest.mark.parametrize(
    "source",
    [0, 9, -1, 255, "1", None, 1.5, True, ABSENT],
    ids=["0", "9", "-1", "255", "a-string", "null", "a-fraction", "true", "absent"],
)
def test_criterion_4_a_source_seat_that_can_never_be_a_seat_is_invalid_payload(
    source: Any,
) -> None:
    assert code_of(game(), gd(source, 3)) == "invalid_payload"


def closed() -> GameState:
    return in_phase(game(), "finished")


def unreadable() -> GameState:
    return with_seat(game(), 3, life="40")


ORDER_CASES: list[tuple[str, Callable[[], GameState], Event, str]] = [
    (
        "a missing gain beats a lobby, an unknown source and a bad amount",
        lobby_of,
        gd(7, 0, ABSENT),
        "invalid_payload",
    ),
    ("a lobby beats an unknown source and a bad amount", lobby_of, gd(7, 0), "invalid_phase"),
    ("a closed game beats an unknown source", closed, gd(7, 3), "invalid_phase"),
    (
        "an unknown source beats a bad amount and an unreadable life",
        unreadable,
        gd(7, 0),
        "unknown_seat",
    ),
    (
        "an eliminated source beats a bad amount and an unreadable life",
        lambda: with_seat(run(unreadable(), concede(2)), 3, life="40"),
        gd(2, 0),
        "seat_eliminated",
    ),
    (
        "a bad amount and an unreadable life are both invalid_amount",
        unreadable,
        gd(1, 0),
        "invalid_amount",
    ),
    ("an unreadable life alone is invalid_amount", unreadable, gd(1, 3), "invalid_amount"),
]


@pytest.mark.parametrize(
    ("build", "event", "code"),
    [(b, e, c) for _, b, e, c in ORDER_CASES],
    ids=[n for n, _, _, _ in ORDER_CASES],
)
def test_criterion_4_the_order_when_several_things_are_wrong_at_once(
    build: Callable[[], GameState], event: Event, code: str
) -> None:
    assert code_of(build(), event) == code


def test_criterion_4_every_rejection_changes_nothing_the_state_keeps_the_same_bytes() -> None:
    state = run(game(), monarch_set(3), lc(2, -38))
    snapshot = canon(state)
    for bad in (
        gd(1, 0),
        gd(1, 1000),
        gd(1, 3, ABSENT),
        gd(7, 3),
        gd(0, 3),
        gd(1, 1.5),
        gd(1, 3, "true"),
    ):
        assert isinstance(apply(state, bad), ApplyError)
        assert canon(state) == snapshot


# --- criterion 5 ----------------------------------------------------------------------------------
# The revert itself is S-6.6.1's event and this file does not call or implement it. What the
# criterion needs from the reducer is that the whole effect is one event with one seq, so that the
# fold of the log without that event gives back every seat it touched. ``replay`` folds a log as it
# is and applies no revert (6.5): the "without" logs below just omit the event.


def prefix() -> list[Event]:
    return [
        *lobby_log(),
        started(1),
        monarch_set(2),
        initiative_set(3),
        lc(2, -38),
        lc(3, -38),
    ]


def fold(events: list[Event]) -> GameState:
    result = replay(lobby(), events)
    assert isinstance(result, ReplayOk), f"replay stopped: {result}"
    return result.state


def test_criterion_5_differs_from_the_state_before_only_in_documented_fields() -> None:
    before = fold(prefix())
    after = run(before, gd(1, 3, True))
    assert everything_else(after) == everything_else(before)
    assert after.no_winner == before.no_winner
    assert after.last_seq == before.last_seq + 1
    # ... and these fields did change: lives, eliminations and both crowns.
    assert lives(after) == [49, -1, -1, 37]
    assert eliminated_at(after, after.last_seq) == [2, 3]
    assert (before.monarch, before.initiative) == (2, 3)
    assert (after.monarch, after.initiative) == (1, 1)


def test_criterion_5_nothing_but_eliminated_at_seq_and_last_seq_refers_to_the_drain() -> None:
    seq = fold(prefix()).last_seq + 1
    after = fold([*prefix(), gd(1, 3, True)])
    text = json.dumps(plain(after), separators=(",", ":"))
    # Two eliminated seats carry the seq as eliminated_at_seq, and last_seq is the third place.
    assert len(re.findall(rf":{seq}(?![0-9])", text)) == 3


def test_criterion_5_the_log_without_the_drain_restores_every_seat_the_crowns_together() -> None:
    before = fold(prefix())
    after = fold([*prefix(), gd(1, 3, True)])
    without = fold(prefix())
    assert canon(without) == canon(before)
    assert canon(without) != canon(after)
    for seat_id in (1, 2, 3, 4):
        assert seat_of(without, seat_id) == seat_of(before, seat_id)
    assert lives(without) == [40, 2, 2, 40]
    assert in_game(without) == [1, 2, 3, 4]
    assert (without.monarch, without.initiative) == (2, 3)


def test_criterion_5_later_events_that_follow_the_drain_still_fold_without_it() -> None:
    later = [lc(4, -5), turn()]
    with_drain = fold([*prefix(), gd(1, 3, True), *later])
    without = fold([*prefix(), *later])
    assert seat_of(with_drain, 4).life == 32
    assert seat_of(without, 4).life == 35
    assert in_game(without) == [1, 2, 3, 4]
    assert without.last_seq == with_drain.last_seq - 1
    assert (without.active_seat, with_drain.active_seat) == (2, 4)


def test_criterion_5_replay_with_the_drain_rejects_a_later_event_on_a_seat_it_eliminated() -> None:
    later = lc(2, -1)
    result = replay(lobby(), [*prefix(), gd(1, 3, True), later])
    assert isinstance(result, ReplayError)
    assert result.index == len(prefix()) + 1
    assert result.error.code == "seat_eliminated"
    without = fold([*prefix(), later])
    seat = seat_of(without, 2)
    assert (seat.life, seat.eliminated_at_seq) == (1, None)


def test_criterion_5_replay_without_the_drain_rejects_an_event_only_the_drain_made_valid() -> None:
    # Every seat starts 5 below the top of the safe range. Raising an opponent by 999 overflows
    # unless the drain of 999 took it down first.
    settings = {"starting_life": MAX_SAFE - 5}
    head = [*(joined(i) for i in range(1, 5)), started(1)]
    later = lc(2, 999)
    with_drain = replay(initial_state(GAME_ID, settings), [*head, gd(1, 999, False), later])
    assert isinstance(with_drain, ReplayOk)
    assert seat_of(with_drain.state, 2).life == MAX_SAFE - 5
    assert with_drain.state.voided == []
    without = replay(initial_state(GAME_ID, settings), [*head, later])
    assert isinstance(without, ReplayError)
    assert without.index == len(head)
    assert without.error.code == "invalid_amount"


def test_criterion_5_a_drain_that_eliminated_several_and_moved_both_crowns_is_undone_together() -> (
    None
):
    after = run(fold(prefix()), gd(1, 3, True))
    assert in_game(after) == [1, 4]
    restored = fold(prefix())
    assert in_game(restored) == [1, 2, 3, 4]
    assert all(s.elimination_reason is None for s in restored.seats)
    assert (restored.monarch, restored.initiative) == (2, 3)


def test_criterion_5_a_drain_that_eliminated_nobody_leaves_only_lives_and_last_seq() -> None:
    before = game()
    after = run(before, gd(1, 3, True))
    assert everything_else(after) == everything_else(before)
    assert all(s.eliminated_at_seq is None for s in after.seats)
    assert canon(fold([*lobby_log(), started(1)])) == canon(before)


# --- the multi-seat cases S-6.1.3 owed ------------------------------------------------------------


def test_owed_several_seats_eliminated_by_one_drain_share_seq_round_and_eliminated_by() -> None:
    before = run(game(), lc(2, -38), lc(3, -39), lc(4, -37))
    after = run(before, gd(1, 3, True))
    rows = [seat_of(after, i) for i in (2, 3, 4)]
    assert {s.eliminated_at_seq for s in rows} == {after.last_seq}
    assert {s.eliminated_round for s in rows} == {1}
    assert {s.eliminated_by for s in rows} == {1}


def test_owed_a_seat_eliminated_earlier_keeps_its_own_seq_and_round_while_more_are_eliminated() -> (
    None
):
    round_one = run(game(), concede(2))
    conceded_at = round_one.last_seq
    # Play on to round 2: seat 2 is skipped, and the round goes up when play returns to seat 1.
    round_two = run(round_one, turn(), turn(), turn(), lc(3, -38), lc(4, -38))
    assert round_two.round == 2
    after = run(round_two, gd(1, 3, True))
    two = seat_of(after, 2)
    assert (two.eliminated_at_seq, two.eliminated_round) == (conceded_at, 1)
    assert (two.elimination_reason, two.eliminated_by) == ("concession", None)
    for seat_id in (3, 4):
        seat = seat_of(after, seat_id)
        assert seat.eliminated_at_seq == after.last_seq
        assert (seat.eliminated_round, seat.elimination_reason, seat.eliminated_by) == (
            2,
            "life",
            1,
        )
    assert seat_of(after, 2).life == 40
    assert seat_of(after, 1).life == 40 + 6


def test_owed_seats_eliminated_by_an_earlier_drain_keep_that_seq_and_are_skipped_by_the_next() -> (
    None
):
    first = run(game(), lc(2, -38), gd(1, 3, False))
    first_seq = first.last_seq
    after = run(first, gd(1, 5, True))
    assert seat_of(after, 2) == seat_of(first, 2)
    assert seat_of(after, 2).eliminated_at_seq == first_seq
    assert lives(after) == [40 + 10, -1, 32, 32]


def test_owed_after_every_opponent_is_out_nobody_else_can_drain_and_the_source_drains_nobody() -> (
    None
):
    before = run(game(), lc(2, -38), lc(3, -38), lc(4, -38))
    after = run(before, gd(1, 3, True))
    assert in_game(after) == [1]
    for other in (2, 3, 4):
        assert code_of(after, gd(other, 3)) == "seat_eliminated"
    again = run(after, gd(1, 3, True))
    assert again.last_seq == after.last_seq + 1
    assert canon(again.model_copy(update={"last_seq": after.last_seq})) == canon(after)
    assert seat_of(again, 1).life == 49


def test_owed_the_last_seat_conceding_afterwards_follows_the_full_draw_rule() -> None:
    before = run(game(), lc(2, -38), lc(3, -38), lc(4, -38))
    drained = run(before, gd(1, 3, True))
    assert drained.no_winner is False
    after = run(drained, concede(1))
    assert after.no_winner is True
    one = seat_of(after, 1)
    assert (one.elimination_reason, one.eliminated_by) == ("concession", None)
    assert one.eliminated_at_seq == after.last_seq
    for seat_id in (2, 3, 4):
        assert seat_of(after, seat_id).eliminated_at_seq == drained.last_seq
    assert after.winner_seat is None


def test_owed_the_last_seat_losing_its_life_afterwards_is_a_full_draw_and_the_crowns_go_null() -> (
    None
):
    before = run(game(), monarch_set(2), initiative_set(1), lc(2, -38), lc(3, -38), lc(4, -38))
    drained = run(before, gd(1, 3, True))
    assert (drained.monarch, drained.initiative) == (1, 1)
    after = run(drained, lc(1, -49, 1))
    assert after.no_winner is True
    one = seat_of(after, 1)
    assert (one.elimination_reason, one.eliminated_by) == ("life", 1)
    assert (after.monarch, after.initiative) == (None, None)


# --- turn_passed after a drain --------------------------------------------------------------------


def after_passes(state: GameState, count: int) -> list[tuple[int, int, int | None]]:
    """``(turn, round, active)`` after each of ``count`` passes."""
    trace: list[tuple[int, int, int | None]] = []
    for _ in range(count):
        state = run(state, turn())
        trace.append((state.turn, state.round, state.active_seat))
    return trace


def test_turn_the_active_seat_2_out_with_seat_3_the_next_pass_goes_to_4_and_the_round_stays() -> (
    None
):
    before = run(game(), turn(), lc(2, -38), lc(3, -38))
    assert (before.active_seat, before.turn, before.round) == (2, 2, 1)
    drained = run(before, gd(1, 3, True))
    assert seat_of(drained, 2).eliminated_at_seq is not None
    assert (drained.active_seat, drained.turn, drained.round) == (2, 2, 1)
    # 2 -> 4 (walks 3, 4; seat 1 is not walked), 4 -> 1 (round 2), 1 -> 4 (walks 2, 3, 4), 4 -> 1.
    assert after_passes(drained, 4) == [(3, 1, 4), (4, 2, 1), (5, 2, 4), (6, 3, 1)]


def test_turn_seat_2_drains_the_first_seat_and_seat_3_the_round_follows_the_first_seats_place() -> (
    None
):
    before = run(game(), lc(1, -38), lc(3, -38))
    drained = run(before, gd(2, 3, True))
    assert eliminated_at(drained, drained.last_seq) == [1, 3]
    assert drained.active_seat == 1
    # 1 (out) -> 2 (row 11: no round), 2 -> 4 (walks 3, 4), 4 -> 2 (walks 1, 2: round 2).
    assert after_passes(drained, 3) == [(2, 1, 2), (3, 1, 4), (4, 2, 2)]


def test_turn_every_opponent_eliminated_the_one_seat_left_counts_no_round_in_ending() -> None:
    before = run(game(), lc(2, -38), lc(3, -38), lc(4, -38))
    drained = run(before, gd(1, 3, True))
    assert after_passes(drained, 2) == [(2, 1, 1), (3, 1, 1)]


def test_turn_the_active_seat_is_an_eliminated_opponent_the_source_alone_is_next() -> None:
    before = run(game(), turn(), lc(1, -38), lc(2, -38), lc(3, -38))
    drained = run(before, gd(4, 3, True))
    assert in_game(drained) == [4]
    assert drained.active_seat == 2
    # 2 -> 4 walks 3, 4 (seat 1 is not walked); 4 -> 4 walks all, but ending counts no round.
    assert after_passes(drained, 2) == [(3, 1, 4), (4, 1, 4)]


def test_turn_first_seat_3_seats_4_and_1_drained_out_the_walk_and_rounds_follow_the_contract() -> (
    None
):
    before = run(game(first=3), lc(4, -38), lc(1, -38))
    drained = run(before, gd(2, 3, True))
    assert eliminated_at(drained, drained.last_seq) == [1, 4]
    # Active 3. 3 -> 2 (walks 4, 1, 2: the first seat 3 is not walked); 2 -> 3 (walks 3: round 2).
    assert after_passes(drained, 2) == [(2, 1, 2), (3, 2, 3)]


# --- check order ----------------------------------------------------------------------------------

Ctx = tuple[GameState, dict[str, Any]]
Maker = Callable[[Ctx], Ctx]


def base_ctx() -> Ctx:
    return game(), {"source_seat": 1, "amount": 3, "gain": True}


def out_seat(state: GameState, seat_id: int) -> GameState:
    return with_seat(
        state, seat_id, elimination_reason="concession", eliminated_at_seq=1, eliminated_round=1
    )


# One maker per numbered check of 4.8, in the order of the list.
MAKERS: list[Maker] = [
    lambda c: (c[0], {k: v for k, v in c[1].items() if k != "gain"}),
    lambda c: (in_phase(c[0], "finished"), c[1]),
    lambda c: (c[0], {**c[1], "source_seat": 7}),
    lambda c: (out_seat(c[0], 2), {**c[1], "source_seat": 2}),
    lambda c: (c[0], {**c[1], "amount": 0}),
    lambda c: (with_seat(c[0], 3, life="40"), c[1]),
]


def test_check_order_the_listed_codes_and_the_makers_agree_in_number() -> None:
    assert len(MAKERS) == len(checks_48())


def test_check_order_no_violation_is_accepted_and_each_violation_alone_gives_its_own_code() -> None:
    state, payload = base_ctx()
    assert code_of(state, ev("group_drain", payload)) == "ok"
    for i, maker in enumerate(MAKERS):
        broken_state, broken_payload = maker(base_ctx())
        assert code_of(broken_state, ev("group_drain", broken_payload)) == checks_48()[i], i + 1


def test_check_order_every_one_of_the_63_sets_of_violations_gives_the_earliest_check() -> None:
    failures: list[str] = []
    codes = checks_48()
    for mask in range(1, 1 << len(MAKERS)):
        picked = [i for i in range(len(MAKERS)) if mask & (1 << i)]
        ctx = base_ctx()
        # The latest check is applied first, so an earlier violation of the same field wins.
        for i in reversed(picked):
            ctx = MAKERS[i](ctx)
        actual = code_of(ctx[0], ev("group_drain", ctx[1]))
        if actual != codes[picked[0]]:
            failures.append(f"{'+'.join(str(i + 1) for i in picked)} gave {actual}")
    assert failures == []


# --- the worked examples of 4.8 -------------------------------------------------------------------


def hand_off_state(row: list[str]) -> tuple[GameState, int, list[int]]:
    """The scenario of a hand-off row: 4 seats, ``order`` [1,2,3,4], source and active as given."""
    source, active = numbers_in(row[1])
    out = numbers_in(row[2])
    monarch, initiative = numbers_in(row[3])
    state = game()
    for _ in range(1, active):
        state = run(state, turn())
    state = run(state, monarch_set(monarch), initiative_set(initiative))
    for seat_id in out:
        state = run(state, lc(seat_id, -38))
    assert state.active_seat == active
    return state, source, out


@pytest.mark.parametrize("number", [1, 2, 3, 4, 5, 6])
def test_4_8_hand_off_row(number: int) -> None:
    row = s48_tables()[0][number - 1]
    state, source, out = hand_off_state(row)
    after = run(state, gd(source, 3, True))
    assert eliminated_at(after, after.last_seq) == out
    assert [after.monarch, after.initiative] == numbers_in(row[4])
    assert after.no_winner is False
    # The source stands, so neither crown is ever null and neither ends on an eliminated seat.
    for key in MONARCH_KEYS:
        holder = getattr(after, key)
        assert holder is not None
        assert seat_of(after, holder).eliminated_at_seq is None


CODE_IN_CELL = re.compile(r"`(invalid_[a-z]+|seat_eliminated|unknown_[a-z]+)`")


def is_out(state: GameState, seat_id: int) -> None:
    seat = seat_of(state, seat_id)
    assert (seat.elimination_reason, seat.eliminated_by) == ("life", 1)


def stays_in(state: GameState, seat_id: int) -> None:
    assert seat_of(state, seat_id).eliminated_at_seq is None


def check_row_1() -> None:
    s = run(game(), gd(1, 3, True))
    assert lives(s) == [49, 37, 37, 37]
    assert in_game(s) == [1, 2, 3, 4]


def check_row_2() -> None:
    assert lives(run(game(), gd(1, 3, False))) == [40, 37, 37, 37]


def check_row_3() -> None:
    s = run(game(), concede(4), gd(1, 3, True))
    assert lives(s) == [46, 37, 37, 40]
    assert seat_of(s, 4).elimination_reason == "concession"


def check_row_4() -> None:
    before = run(game(), concede(4), lc(2, -38), lc(3, -38))
    s = run(before, gd(1, 3, True))
    assert lives(s) == [46, -1, -1, 40]
    is_out(s, 2)
    is_out(s, 3)
    assert eliminated_at(s, s.last_seq) == [2, 3]
    assert seat_of(s, 4).eliminated_at_seq == before.last_seq - 2
    assert (s.no_winner, s.winner_seat) == (False, 1)


def check_row_5() -> None:
    s = run(game(), lc(2, -38), lc(3, -38), gd(1, 3, True))
    assert lives(s) == [49, -1, -1, 37]
    assert eliminated_at(s, s.last_seq) == [2, 3]
    stays_in(s, 4)


def check_row_6() -> None:
    s = run(game(), lc(2, -38), lc(3, -39), lc(4, -37), gd(1, 3, True))
    assert lives(s) == [49, -1, -2, 0]
    assert eliminated_at(s, s.last_seq) == [2, 3, 4]
    assert (s.no_winner, s.winner_seat, s.phase) == (False, 1, "ending")


def check_row_7() -> None:
    before = run(game(), concede(2), concede(3), concede(4))
    s = run(before, gd(1, 3, True))
    assert canon(s.model_copy(update={"last_seq": before.last_seq})) == canon(before)
    assert s.last_seq == before.last_seq + 1


def check_row_8() -> None:
    s = run(game(), gd(1, 999, True))
    assert lives(s) == [3037, -959, -959, -959]
    assert eliminated_at(s, s.last_seq) == [2, 3, 4]


def check_row_14() -> None:
    s = run(raw_game({"starting_life": MAX_SAFE}), gd(1, 3, False))
    assert lives(s) == [MAX_SAFE, MAX_SAFE - 3, MAX_SAFE - 3, MAX_SAFE - 3]


def check_row_15() -> None:
    s = run(raw_game({"starting_life": 0}), gd(1, 1, True))
    assert lives(s) == [3, -1, -1, -1]
    for seat_id in (2, 3, 4):
        is_out(s, seat_id)
    stays_in(s, 1)


Bad = list[tuple[GameState, Event]]
# number -> (numbers the result cell must mention, code the cell must name, events that must give
# it, a check of the state the row describes)
ROW_SPECS: dict[int, tuple[list[int], str | None, Callable[[], Bad], Callable[[], None] | None]] = {
    1: ([37, 49, 9], None, list, check_row_1),
    2: ([37, 40], None, list, check_row_2),
    3: ([37, 46, 6, 40], None, list, check_row_3),
    4: ([-1, 46], None, list, check_row_4),
    5: ([37, 49], None, list, check_row_5),
    6: ([-1, -2, 0, 49], None, list, check_row_6),
    7: ([], None, list, check_row_7),
    8: ([-959, 3037], None, list, check_row_8),
    9: ([], "invalid_amount", lambda: [(game(), gd(1, a, True)) for a in (0, -3, 1000)], None),
    10: (
        [],
        "seat_eliminated",
        lambda: [
            (run(game(), concede(2)), gd(2, 3, True)),
            (run(game(), concede(2)), gd(2, 0, False)),
        ],
        None,
    ),
    11: (
        [],
        "invalid_payload",
        lambda: [(game(), gd(1, 3, g)) for g in (ABSENT, None, "true", 1)],
        None,
    ),
    12: ([], "unknown_seat", lambda: [(game(), gd(5, a, True)) for a in (3, 0)], None),
    13: ([], "invalid_amount", lambda: [(raw_game({"starting_life": "40"}), gd(1, 3, True))], None),
    14: (
        [9007199254740988],
        "invalid_amount",
        lambda: [(raw_game({"starting_life": MAX_SAFE}), gd(1, 3, True))],
        check_row_14,
    ),
    15: ([-1, 3], None, list, check_row_15),
    16: ([], "invalid_phase", lambda: [(lobby_of(), gd(1, 3, True))], None),
}


def test_4_8_has_a_spec_for_each_of_the_sixteen_rows() -> None:
    assert sorted(ROW_SPECS) == list(range(1, 17))


@pytest.mark.parametrize("number", range(1, 17))
def test_4_8_worked_example_row(number: int) -> None:
    mentions, code, bad, check = ROW_SPECS[number]
    result = s48_tables()[1][number - 1][3]
    for m in mentions:
        assert re.search(rf"(^|[^0-9])-?{m}([^0-9]|$)", result), f"row {number} mentions {m}"
    if code is not None:
        assert f"`{code}`" in result
        for state, event in bad():
            assert code_of(state, event) == code
    else:
        assert not CODE_IN_CELL.search(result)
    if check is not None:
        check()


# --- phases ---------------------------------------------------------------------------------------


def test_phases_the_lobby_is_invalid_phase_and_nothing_changes() -> None:
    state = lobby_of()
    snapshot = canon(state)
    result = apply(state, gd(1, 3, True))
    assert isinstance(result, ApplyError)
    assert result.error.code == "invalid_phase"
    assert canon(state) == snapshot
    assert lives(state) == [40, 40, 40, 40]


@pytest.mark.parametrize("phase", ["finished", "abandoned"])
def test_phases_finished_and_abandoned_are_invalid_phase(phase: str) -> None:
    assert code_of(in_phase(game(), phase), gd(1, 3, True)) == "invalid_phase"


def test_phases_active_is_accepted() -> None:
    assert code_of(game(), gd(1, 3, True)) == "ok"


def test_phases_ending_accepts_stays_in_ending_and_has_the_effect_it_has_in_active() -> None:
    in_active = run(game(), gd(1, 3, True))
    in_ending = run(in_phase(game(), "ending"), gd(1, 3, True))
    assert in_ending.phase == "ending"
    assert canon(in_ending) == canon(in_active.model_copy(update={"phase": "ending"}))


def test_phases_ending_eliminations_and_the_crown_hand_off_work_as_in_active() -> None:
    start = in_phase(
        run(game(), monarch_set(3), initiative_set(2), lc(2, -38), lc(3, -38)), "ending"
    )
    after = run(start, gd(1, 3, True))
    assert eliminated_at(after, after.last_seq) == [2, 3]
    assert (after.monarch, after.initiative, after.phase) == (1, 1, "ending")


def test_phases_ending_the_other_rules_hold() -> None:
    ending = in_phase(game(), "ending")
    assert code_of(ending, gd(7, 3)) == "unknown_seat"
    assert code_of(ending, gd(1, 0)) == "invalid_amount"
    assert code_of(ending, gd(1, 3, ABSENT)) == "invalid_payload"
    assert code_of(run(ending, concede(2)), gd(2, 3)) == "seat_eliminated"


def test_phases_a_closed_game_takes_no_drain_and_so_no_hand_off() -> None:
    state = in_phase(run(game(), monarch_set(3), lc(3, -38)), "finished")
    assert code_of(state, gd(1, 3, True)) == "invalid_phase"
    assert state.monarch == 3


# --- stored numbers and all or nothing ------------------------------------------------------------

UNREADABLE: list[tuple[str, Any]] = [
    ("a string", "40"),
    ("null", None),
    ("true", True),
    ("a fraction", 40.5),
    ("2^53", MAX_SAFE + 1),
    ("an array", [40]),
]


@pytest.mark.parametrize("seat_id", [2, 3, 4])
@pytest.mark.parametrize(
    "life", [v for _, v in UNREADABLE], ids=[n.replace(" ", "-") for n, _ in UNREADABLE]
)
def test_stored_a_drained_seat_whose_life_is_unreadable_rejects_and_no_seat_changes(
    seat_id: int, life: Any
) -> None:
    state = with_seat(game(), seat_id, life=life)
    snapshot = state.model_copy(deep=True)
    for gain in (True, False):
        result = apply(state, gd(1, 3, gain))
        assert isinstance(result, ApplyError)
        assert result.error.code == "invalid_amount"
    assert state == snapshot


def test_stored_a_rejection_changes_nothing_even_when_others_would_have_been_eliminated() -> None:
    state = with_seat(run(game(), lc(2, -38), lc(3, -38)), 4, life="40")
    snapshot = state.model_copy(deep=True)
    assert code_of(state, gd(1, 3, True)) == "invalid_amount"
    assert state == snapshot
    assert lives(state) == [40, 2, 2, "40"]


@pytest.mark.parametrize("life", [v for _, v in UNREADABLE], ids=[n for n, _ in UNREADABLE])
def test_stored_the_life_of_an_eliminated_opponent_is_never_read(life: Any) -> None:
    state = with_seat(run(game(), concede(4)), 4, life=life)
    after = run(state, gd(1, 3, True))
    assert seat_of(after, 4).life == life
    assert seat_of(after, 1).life == 46


@pytest.mark.parametrize("life", [v for _, v in UNREADABLE], ids=[n for n, _ in UNREADABLE])
def test_stored_the_life_of_the_source_is_read_only_when_gain_is_true(life: Any) -> None:
    state = with_seat(game(), 1, life=life)
    assert code_of(state, gd(1, 3, True)) == "invalid_amount"
    kept = run(state, gd(1, 3, False))
    assert seat_of(kept, 1).life == life
    assert lives(kept)[1:] == [37, 37, 37]


def test_stored_with_gain_true_and_nobody_to_drain_an_unreadable_source_life_is_invalid() -> None:
    alone = with_seat(run(game(), concede(2), concede(3), concede(4)), 1, life="40")
    assert code_of(alone, gd(1, 3, True)) == "invalid_amount"
    assert code_of(alone, gd(1, 3, False)) == "ok"


def test_stored_the_gain_may_end_exactly_at_2_53_minus_1_and_not_one_above() -> None:
    assert seat_of(run(with_seat(game(), 1, life=MAX_SAFE - 9), gd(1, 3, True)), 1).life == MAX_SAFE
    assert code_of(with_seat(game(), 1, life=MAX_SAFE - 8), gd(1, 3, True)) == "invalid_amount"


def test_stored_an_opponent_may_end_exactly_at_minus_2_53_plus_1_and_not_one_below() -> None:
    edge = with_seat(game(), 2, life=-MAX_SAFE + 3)
    after = run(edge, gd(1, 3, False))
    seat = seat_of(after, 2)
    assert (seat.life, seat.elimination_reason) == (-MAX_SAFE, "life")
    assert code_of(with_seat(game(), 2, life=-MAX_SAFE + 2), gd(1, 3, False)) == "invalid_amount"


def test_stored_the_gain_total_is_read_from_the_drained_seats_only() -> None:
    state = with_seat(run(game(), concede(3), concede(4)), 1, life=MAX_SAFE - 3)
    assert seat_of(run(state, gd(1, 3, True)), 1).life == MAX_SAFE
    assert code_of(with_seat(game(), 1, life=MAX_SAFE - 3), gd(1, 3, True)) == "invalid_amount"


# --- purity ---------------------------------------------------------------------------------------


def holding() -> GameState:
    return run(game(), monarch_set(3), initiative_set(2), lc(2, -38), lc(3, -38))


def closing() -> GameState:
    return run(holding(), concede(4))


PURITY_EVENTS: list[Event] = [
    gd(1, 3, True),
    gd(1, 3, False),
    gd(4, 3, True),
    gd(2, 3, True),
    gd(1, 999, True),
    gd(1, 0, True),
    gd(7, 3, True),
    gd(1, 3, ABSENT),
    gd(1, 3, "true"),
    gd(1, 1.5, True),
]


@pytest.mark.parametrize("which", ["holding", "closing"])
@pytest.mark.parametrize(
    "event", PURITY_EVENTS, ids=[f"event-{i}" for i in range(len(PURITY_EVENTS))]
)
def test_purity_neither_the_state_nor_the_event_is_mutated_accepted_or_rejected(
    which: str, event: Event
) -> None:
    state = holding() if which == "holding" else closing()
    snapshot = canon(state)
    sent = copy.deepcopy(event)
    result = apply(state, sent)
    assert canon(state) == snapshot
    assert sent == event
    if not isinstance(result, ApplyError):
        assert result.state is not state


def test_purity_the_same_event_on_the_same_state_gives_the_same_result_twice() -> None:
    state = holding()
    first, second = apply(state, gd(1, 3, True)), apply(state, gd(1, 3, True))
    assert not isinstance(first, ApplyError)
    assert not isinstance(second, ApplyError)
    assert canon(first.state) == canon(second.state)


def test_purity_a_successful_drain_does_not_alias_the_seats_list_a_drained_seat_or_the_order() -> (
    None
):
    state = holding()
    result = apply(state, gd(1, 3, True))
    assert not isinstance(result, ApplyError)
    assert result.state.seats is not state.seats
    for seat_id in (1, 2, 3, 4):
        assert seat_of(result.state, seat_id) is not seat_of(state, seat_id)
    assert lives(state) == [40, 2, 2, 40]
    assert (state.monarch, state.initiative) == (3, 2)
    assert result.state.order == state.order


# --- the oracle -----------------------------------------------------------------------------------

CASES_GENERATED = 3000
PHASES = [
    "active",
    "active",
    "active",
    "active",
    "active",
    "active",
    "active",
    "ending",
    "ending",
    "lobby",
    "finished",
    "abandoned",
]
COUNTS = [3, 4, 4, 5, 6, 7, 8]
# Lives of seats in the game: mostly small, a few at the edges of the safe range and one that is
# not an integer. The unvalidated 0 and -3 are seats in the game at 0 or less (3.5, 4.8).
LIVES: list[Any] = [
    40, 40, 40, 40, 40, 40, 25, 25, 10, 10, 5, 5, 3, 3, 2, 2, 1, 0, -3, 7, 20, MAX_SAFE - 4,
    -MAX_SAFE + 2, "40",
]  # fmt: skip
# Lives of eliminated seats: never read by a drain.
OUT_LIVES: list[Any] = [0, -5, "x", None, True, 12, MAX_SAFE]
AMOUNTS: list[Any] = [
    1, 2, 3, 3, 3, 4, 5, 7, 12, 40, 999, 0, -1, 1000, "3", None, True, 1.5, ABSENT,
]  # fmt: skip
GAINS: list[Any] = [True, True, True, True, False, False, False, "true", 1, 0, None, ABSENT]
TYPES = [
    "group_drain", "group_drain", "group_drain", "group_drain",
    "group_drain", "group_drain", "group_drain", "group_drain",
    "life_changed", "life_changed", "player_conceded", "commander_damage",
    "poison_changed", "turn_passed", "turn_passed", "seat_moved",
]  # fmt: skip
LIFE_DELTAS: list[Any] = [-1, -3, -5, -10, -40, 5, 10, 0, 1000, "1", ABSENT]
CD_INDEXES: list[Any] = [0, 0, 0, 1, -1, "0", ABSENT]
CD_AMOUNTS: list[Any] = [1, 2, 5, 7, 12, 21, 25, 0, 1000, "5", ABSENT]
POISON_DELTAS: list[Any] = [1, 1, 2, 3, 5, 9, 10, -1, -3, 0, 1000, "1", ABSENT]
CORRECTIONS: list[Any] = [True, True, True, ABSENT, False]


class Generator:
    """Park-Miller: the same numbers in the TypeScript twin, so both run the same cases."""

    def __init__(self, seed: int) -> None:
        self.seed = seed

    def next(self) -> int:
        self.seed = (self.seed * 48271) % 2147483647
        return self.seed

    def pick(self, items: list[Any]) -> Any:
        return items[self.next() % len(items)]


def ids(n: int) -> list[int]:
    return list(range(1, n + 1))


def seat_pool(n: int) -> list[Any]:
    return [*ids(n), *ids(n), *ids(n), 7, 0, 9, "2", None, ABSENT]


def source_pool(n: int) -> list[Any]:
    return [ABSENT, ABSENT, ABSENT, None, *ids(n), 7, 0, "1"]


def holder_pool(n: int) -> list[Any]:
    return [None, None, *ids(n)]


def put(payload: dict[str, Any], key: str, value: Any) -> None:
    if value is not ABSENT:
        payload[key] = value


# The payload keys of each event type in the order the generator picks them, with their pools.
EVENT_FIELDS: dict[str, list[tuple[str, str | list[Any]]]] = {
    "group_drain": [("source_seat", "source"), ("amount", AMOUNTS), ("gain", GAINS)],
    "life_changed": [("seat", "seat"), ("delta", LIFE_DELTAS), ("source_seat", "source")],
    "player_conceded": [("seat", "seat")],
    "commander_damage": [
        ("source_seat", "seat"),
        ("commander", CD_INDEXES),
        ("target_seat", "seat"),
        ("amount", CD_AMOUNTS),
    ],
    "poison_changed": [("seat", "seat"), ("delta", POISON_DELTAS), ("source_seat", "source")],
    "turn_passed": [],
    "seat_moved": [("from", "seat"), ("to", "seat"), ("correction", CORRECTIONS)],
}


def gen_step(gen: Generator, count: int) -> tuple[str, dict[str, Any]]:
    step_type: str = gen.pick(TYPES)
    picked: list[tuple[str, Any]] = []
    for key, pool in EVENT_FIELDS[step_type]:
        items = (
            seat_pool(count) if pool == "seat" else source_pool(count) if pool == "source" else pool
        )
        assert isinstance(items, list)
        picked.append((key, gen.pick(items)))
    payload: dict[str, Any] = {}
    for key, value in picked:
        put(payload, key, value)
    return step_type, payload


def nn(value: Any) -> str:
    return "null" if value is None else str(value)


def build_case(
    gen: Generator, bases: dict[int, GameState]
) -> tuple[GameState, list[tuple[str, dict[str, Any]]], str]:
    phase = gen.pick(PHASES)
    count = gen.pick(COUNTS)
    order = ids(count)
    for _ in range(gen.next() % 3):
        a = gen.next() % count
        b = gen.next() % count
        order[a], order[b] = order[b], order[a]
    lone = gen.next() % 5 == 0
    lone_seat = 1 + gen.next() % count
    out = [gen.next() % 4 == 0 for _ in ids(count)]
    active = 1 + gen.next() % count
    first = 1 + gen.next() % count
    round_ = 1 + gen.next() % 3
    turn_number = 1 + gen.next() % 9
    monarch = gen.pick(holder_pool(count))
    initiative = gen.pick(holder_pool(count))
    lives_in = [gen.pick(LIVES) for _ in ids(count)]
    lives_out = [gen.pick(OUT_LIVES) for _ in ids(count)]
    base = bases[count]
    out_seqs = [2 + gen.next() % (base.last_seq - 1) for _ in ids(count)]
    out_rounds = [1 + gen.next() % round_ for _ in ids(count)]
    seats = []
    for i, seat in enumerate(base.seats):
        is_out = seat.seat != lone_seat if lone else out[i]
        changes: dict[str, Any] = {"life": lives_out[i] if is_out else lives_in[i]}
        if is_out:
            changes.update(
                elimination_reason="life",
                eliminated_by=None,
                eliminated_at_seq=out_seqs[i],
                eliminated_round=out_rounds[i],
                elimination_cause=None,
            )
        seats.append(seat.model_copy(update=changes))
    state = in_phase(
        base.model_copy(
            update={
                "order": order,
                "seats": seats,
                "active_seat": active,
                "first_seat": first,
                "round": round_,
                "turn": turn_number,
                "monarch": monarch,
                "initiative": initiative,
            }
        ),
        phase,
    )
    steps = [gen_step(gen, count) for _ in range(2 + gen.next() % 5)]
    label = (
        f"{phase} n={count} order={''.join(map(str, order))} active={active} first={first} "
        f"monarch={nn(monarch)} initiative={nn(initiative)} "
        f"out={''.join('1' if o else '0' for o in out)} lone={lone_seat if lone else 0}"
    )
    return state, steps, label


def tok(value: Any) -> str:
    """One token per payload value, the same text in TypeScript and Python."""
    if value is ABSENT:
        return "-"
    if isinstance(value, str):
        return f"s:{value}"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    return repr(value)


def step_text(step_type: str, payload: dict[str, Any]) -> str:
    inner = ",".join(f"{k}={tok(payload[k])}" for k in sorted(payload))
    return f"{step_type}({inner})"


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) <= MAX_SAFE


def is_seat_id(value: Any) -> bool:
    return is_int(value) and 1 <= value <= 8


def is_absent(value: Any) -> bool:
    return value is None


def pget(payload: dict[str, Any], key: str) -> Any:
    return payload.get(key)


def scan_after(p: dict[str, Any], start: int | None) -> list[int]:
    """The seats after ``start`` in ``order``, cyclically, ``start`` itself last (4.4.10)."""
    order: list[int] = p["order"]
    at = -1 if start is None else order.index(start)
    return [*order[at + 1 :], *order[: at + 1]]


def standing_ids(p: dict[str, Any]) -> list[int]:
    return [s["seat"] for s in p["seats"] if s["eliminated_at_seq"] is None]


def eliminate_in(p: dict[str, Any], entries: list[tuple[int, str, int | None, str | None]]) -> None:
    """4.5.2 steps 1 to 4 on ``p`` after the event's own changes (``last_seq`` is the seq)."""
    standing = standing_ids(p)
    applied: list[int] = []
    for seat, reason, by, cause in entries:
        if seat not in standing or seat in applied:
            continue
        applied.append(seat)
        row = next(s for s in p["seats"] if s["seat"] == seat)
        row["elimination_reason"] = reason
        row["eliminated_by"] = by
        row["elimination_cause"] = cause
        row["eliminated_at_seq"] = p["last_seq"]
        row["eliminated_round"] = p["round"]
    survivors = [i for i in standing if i not in applied]
    if applied and len(survivors) <= 1:
        p["phase"] = "ending"
        p["no_winner"] = not survivors
        p["winner_seat"] = survivors[0] if survivors else None
    for key in MONARCH_KEYS:
        holder = p[key]
        if holder is None or holder not in applied:
            continue
        if not survivors:
            p[key] = None
        elif p["active_seat"] is not None and p["active_seat"] in survivors:
            p[key] = p["active_seat"]
        else:
            p[key] = next((i for i in scan_after(p, p["active_seat"]) if i in survivors), None)


class Oracle:
    """The expected outcome of one event on a plain state, from the contract's words."""

    def __init__(self, before: dict[str, Any]) -> None:
        self.p = copy.deepcopy(before)
        self.live = self.p["phase"] in ("active", "ending")
        self.p["last_seq"] += 1

    def row(self, seat_id: Any) -> dict[str, Any] | None:
        return next((s for s in self.p["seats"] if s["seat"] == seat_id), None)

    def out(self, seat_id: Any) -> bool:
        row = self.row(seat_id)
        assert row is not None
        return row["eliminated_at_seq"] is not None

    def source_given(self, source: Any) -> bool:
        return not is_absent(source)

    def seat_checks(self, seat: Any, source: Any = None) -> str | None:
        """Checks 3 and 4 of 4.5.1: unknown_seat, then seat_eliminated (``seat`` then source)."""
        if self.row(seat) is None or (self.source_given(source) and self.row(source) is None):
            return "unknown_seat"
        if self.out(seat) or (self.source_given(source) and self.out(source)):
            return "seat_eliminated"
        return None

    def group_drain(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        source = pget(payload, "source_seat")
        amount = pget(payload, "amount")
        gain = pget(payload, "gain")
        if not is_seat_id(source) or not is_int(amount) or not isinstance(gain, bool):
            return "invalid_payload"
        if not self.live:
            return "invalid_phase"
        if self.row(source) is None:
            return "unknown_seat"
        if self.out(source):
            return "seat_eliminated"
        if amount < 1 or amount > 999:
            return "invalid_amount"
        # Who is drained: every seat in the game but the source, read before the event.
        drained = [i for i in standing_ids(self.p) if i != source]
        for seat_id in drained:
            row = self.row(seat_id)
            assert row is not None
            if not is_int(row["life"]) or row["life"] - amount < -MAX_SAFE:
                return "invalid_amount"
        total = amount * len(drained)
        source_row = self.row(source)
        assert source_row is not None
        if gain and (not is_int(source_row["life"]) or source_row["life"] + total > MAX_SAFE):
            return "invalid_amount"
        for seat_id in drained:
            row = self.row(seat_id)
            assert row is not None
            row["life"] -= amount
        if gain:
            source_row["life"] += total
        entries: list[tuple[int, str, int | None, str | None]] = []
        for seat_id in drained:
            row = self.row(seat_id)
            assert row is not None
            if row["life"] <= 0:
                entries.append((seat_id, "life", source, None))
        eliminate_in(self.p, entries)
        return self.p

    def life_changed(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        seat, delta, source = (
            pget(payload, "seat"),
            pget(payload, "delta"),
            pget(payload, "source_seat"),
        )
        if not is_seat_id(seat) or not is_int(delta):
            return "invalid_payload"
        if not (is_absent(source) or is_seat_id(source)):
            return "invalid_payload"
        if not self.live:
            return "invalid_phase"
        failed = self.seat_checks(seat, source)
        if failed is not None:
            return failed
        if delta == 0 or abs(delta) > 999:
            return "invalid_amount"
        target = self.row(seat)
        assert target is not None
        if not is_int(target["life"]) or abs(target["life"] + delta) > MAX_SAFE:
            return "invalid_amount"
        target["life"] += delta
        if delta < 0 and target["life"] <= 0:
            by = source if self.source_given(source) else None
            eliminate_in(self.p, [(seat, "life", by, None)])
        return self.p

    def player_conceded(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        seat = pget(payload, "seat")
        if not is_seat_id(seat):
            return "invalid_payload"
        if not self.live:
            return "invalid_phase"
        failed = self.seat_checks(seat)
        if failed is not None:
            return failed
        eliminate_in(self.p, [(seat, "concession", None, None)])
        return self.p

    def commander_damage(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        s, c = pget(payload, "source_seat"), pget(payload, "commander")
        t, a = pget(payload, "target_seat"), pget(payload, "amount")
        if not is_seat_id(s) or not is_seat_id(t) or not is_int(c) or not is_int(a):
            return "invalid_payload"
        if not self.live:
            return "invalid_phase"
        if self.row(s) is None or self.row(t) is None:
            return "unknown_seat"
        if self.out(t) or self.out(s):
            return "seat_eliminated"
        if a < 1 or a > 999:
            return "invalid_amount"
        source_row, target = self.row(s), self.row(t)
        assert source_row is not None
        assert target is not None
        if c < 0 or c >= len(source_row["commanders"]):
            return "unknown_commander"
        threshold = self.p["settings"]["commander_damage_threshold"]
        key = f"{s}:{c}"
        tally = self.p["commander_damage"].get(str(t), {}).get(key, 0) + a
        if not is_int(target["life"]):
            return "invalid_amount"
        if abs(target["life"] - a) > MAX_SAFE or tally > MAX_SAFE:
            return "invalid_amount"
        self.p["commander_damage"][str(t)] = {
            **self.p["commander_damage"].get(str(t), {}),
            key: tally,
        }
        target["life"] -= a
        if tally >= threshold:
            eliminate_in(self.p, [(t, "commander_damage", s, None)])
        elif target["life"] <= 0:
            eliminate_in(self.p, [(t, "life", s, None)])
        return self.p

    def poison_changed(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        seat, delta, source = (
            pget(payload, "seat"),
            pget(payload, "delta"),
            pget(payload, "source_seat"),
        )
        if not is_seat_id(seat) or not is_int(delta):
            return "invalid_payload"
        if not (is_absent(source) or is_seat_id(source)):
            return "invalid_payload"
        if not self.live:
            return "invalid_phase"
        failed = self.seat_checks(seat, source)
        if failed is not None:
            return failed
        if delta == 0 or abs(delta) > 999:
            return "invalid_amount"
        target = self.row(seat)
        assert target is not None
        poison = target["poison"] + delta
        if poison < 0 or poison > MAX_SAFE:
            return "invalid_amount"
        target["poison"] = poison
        if delta > 0 and poison >= self.p["settings"]["poison_threshold"]:
            by = source if self.source_given(source) else None
            eliminate_in(self.p, [(seat, "poison", by, None)])
        return self.p

    def turn_passed(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        if not self.live:
            return "invalid_phase"
        if not standing_ids(self.p):
            return "invalid_phase"
        scan = scan_after(self.p, self.p["active_seat"])
        n = next(i for i in scan if not self.out(i))
        walked = scan[: scan.index(n) + 1]
        self.p["active_seat"] = n
        self.p["turn"] += 1
        if self.p["phase"] == "active" and self.p["first_seat"] in walked:
            self.p["round"] += 1
        return self.p

    def seat_moved(self, payload: dict[str, Any]) -> str | dict[str, Any]:
        from_seat, to_seat = pget(payload, "from"), pget(payload, "to")
        correction = pget(payload, "correction")
        if not is_seat_id(from_seat) or not is_seat_id(to_seat):
            return "invalid_payload"
        if not is_absent(correction) and not isinstance(correction, bool):
            return "invalid_payload"
        allowed = self.p["phase"] == "lobby" or (self.live and correction is True)
        if not allowed:
            return "invalid_phase"
        if self.row(from_seat) is None or self.row(to_seat) is None:
            return "unknown_seat"
        order: list[int] = self.p["order"]
        a, b = order.index(from_seat), order.index(to_seat)
        order[a], order[b] = order[b], order[a]
        return self.p

    def apply(self, step_type: str, payload: dict[str, Any]) -> str | dict[str, Any]:
        handler: Callable[[dict[str, Any]], str | dict[str, Any]] = getattr(self, step_type)
        return handler(payload)


REQUIRED = [
    "ok:group_drain",
    "ok:life_changed",
    "ok:player_conceded",
    "ok:commander_damage",
    "ok:poison_changed",
    "ok:turn_passed",
    "ok:seat_moved",
    "drain:invalid_payload",
    "drain:invalid_phase",
    "drain:unknown_seat",
    "drain:seat_eliminated",
    "drain:invalid_amount",
    "drain:none_out",
    "drain:one_out",
    "drain:several_out",
    "drain:several_not_all",
    "drain:all_out",
    "drain:no_opponent",
    "drain:gain",
    "drain:no_gain",
    "drain:skips_an_eliminated_opponent",
    "drain:handoff_active",
    "drain:handoff_walk",
    "drain:handoff_monarch",
    "drain:handoff_initiative",
    "drain:eliminates_the_active_seat",
]


def classify(
    seen: dict[str, int], before: dict[str, Any], after: dict[str, Any], payload: dict[str, Any]
) -> None:
    """The outcome class of an accepted group drain, from the oracle's own state."""

    def bump(kind: str) -> None:
        seen[kind] = seen.get(kind, 0) + 1

    source = payload["source_seat"]
    standing = [i for i in standing_ids(before) if i != source]
    eliminated = [s for s in after["seats"] if s["eliminated_at_seq"] == after["last_seq"]]
    if not standing:
        bump("drain:no_opponent")
    elif not eliminated:
        bump("drain:none_out")
    elif len(eliminated) == len(standing):
        bump("drain:all_out")
    if len(eliminated) == 1:
        bump("drain:one_out")
    if len(eliminated) >= 2:
        bump("drain:several_out")
    if 2 <= len(eliminated) < len(standing):
        bump("drain:several_not_all")
    bump("drain:gain" if payload.get("gain") is True else "drain:no_gain")
    if standing and any(
        s["eliminated_at_seq"] is not None and s["seat"] != source for s in before["seats"]
    ):
        bump("drain:skips_an_eliminated_opponent")
    if any(s["seat"] == source for s in eliminated):
        bump("drain:source_out")
    if after["no_winner"] and not before["no_winner"]:
        bump("drain:no_winner_set")
    for key in MONARCH_KEYS:
        was = before[key]
        if was is None or after[key] == was:
            continue
        lost = next(s for s in after["seats"] if s["seat"] == was)
        if lost["eliminated_at_seq"] != after["last_seq"]:
            continue
        if after[key] is None:
            bump("drain:handoff_null")
        elif after[key] == after["active_seat"]:
            bump("drain:handoff_active")
        else:
            bump("drain:handoff_walk")
        bump(f"drain:handoff_{key}")
    if after["active_seat"] is not None:
        active = next((s for s in after["seats"] if s["seat"] == after["active_seat"]), None)
        if active is not None and active["eliminated_at_seq"] == after["last_seq"]:
            bump("drain:eliminates_the_active_seat")


def test_the_generator_gives_the_same_numbers_as_the_typescript_one() -> None:
    gen = Generator(617)
    assert [gen.next() for _ in range(6)] == [
        29783207,
        998625254,
        74211625,
        266627179,
        491061038,
        82869712,
    ]


def test_it_builds_the_same_first_100_cases_as_the_typescript_twin() -> None:
    gen = Generator(617)
    bases = {n: game(count=n) for n in COUNTS}
    h = 0
    for _ in range(100):
        _, steps, label = build_case(gen, bases)
        text = f"{label}|{';'.join(step_text(t, p) for t, p in steps)}"
        for ch in text:
            h = (h * 31 + ord(ch)) % 2147483647
    assert h == CHECKSUM_OF_FIRST_100_CASES


def test_the_reducer_agrees_with_the_oracle_on_3000_generated_cases_whole_states_each_step() -> (
    None
):
    gen = Generator(617)
    bases = {n: game(count=n) for n in COUNTS}
    seen: dict[str, int] = {}
    mismatches: list[str] = []
    for _ in range(CASES_GENERATED):
        state, steps, label = build_case(gen, bases)
        for step_type, payload in steps:
            before = plain(state)
            expected = Oracle(before).apply(step_type, payload)
            result = apply(state, ev(step_type, payload))
            actual = (
                str(result.error.code) if isinstance(result, ApplyError) else canon(result.state)
            )
            want = expected if isinstance(expected, str) else canonical(expected)
            if actual != want:
                if len(mismatches) < 5:
                    mismatches.append(
                        f"{label} {step_text(step_type, payload)}\n  want {want}\n  got  {actual}"
                    )
                break
            if isinstance(expected, str):
                prefix_kind = "drain" if step_type == "group_drain" else "other"
                key = f"{prefix_kind}:{expected}"
                seen[key] = seen.get(key, 0) + 1
                continue
            key = f"ok:{step_type}"
            seen[key] = seen.get(key, 0) + 1
            if step_type == "group_drain":
                classify(seen, before, expected, payload)
            assert not isinstance(result, ApplyError)
            state = result.state
    assert mismatches == []
    for kind in REQUIRED:
        assert seen.get(kind, 0) > 0, f"the generator never produced {kind}"
    assert seen.get("drain:handoff_null", 0) == 0, "a group drain can never null a crown"
    assert seen.get("drain:no_winner_set", 0) == 0, "a group drain never sets no_winner"
    assert seen.get("drain:source_out", 0) == 0, "a group drain never eliminates its source"


# --- the vectors are named after their content (8.6) and hold the criteria ------------------------

VECTOR_NAME = re.compile(r"^(accept|reject)-group-drain-.*\.json$")
FAMILY_PREFIX = re.compile(r"^(accept|reject)-group-drain-")


def vector_files() -> list[str]:
    if not VECTORS_DIR.is_dir():
        return []
    return sorted(p.name for p in VECTORS_DIR.glob("*.json") if VECTOR_NAME.match(p.name))


def load_vector(file: str) -> dict[str, Any]:
    loaded = json.loads((VECTORS_DIR / file).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def state_after(vector: dict[str, Any], n: int) -> GameState:
    """The state after the first ``n`` events of a vector (folded; nothing is expected)."""
    state = initial_state(vector["game_id"], vector["settings"])
    for event in vector["events"][:n]:
        state = accept(state, {**event, "game_id": vector["game_id"]})
    return state


def last_drain(vector: dict[str, Any]) -> int:
    types = [e["type"] for e in vector["events"]]
    return len(types) - 1 - types[::-1].index("group_drain") if "group_drain" in types else -1


def seat_in(p: dict[str, Any], seat_id: Any) -> dict[str, Any]:
    return next(s for s in p["seats"] if s["seat"] == seat_id)


def out_at_drain(p: dict[str, Any]) -> list[int]:
    return [s["seat"] for s in p["seats"] if s["eliminated_at_seq"] == p["last_seq"]]


def next_survivor(p: dict[str, Any]) -> int | None:
    order: list[int] = p["order"]
    at = order.index(p["active_seat"])
    scan = [*order[at + 1 :], *order[: at + 1]]
    return next((i for i in scan if seat_in(p, i)["eliminated_at_seq"] is None), None)


Rule = Callable[[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]], None]
EARLIER = {
    "life": "life",
    "declared": "declared",
    "commander-damage": "commander_damage",
    "poison": "poison",
}


def skip_rule(kind: str | None) -> Rule:
    def rule(
        v: dict[str, Any], final: dict[str, Any], drain: dict[str, Any], before: dict[str, Any]
    ) -> None:
        out = seat_in(before, 4)
        assert out["eliminated_at_seq"] is not None, "seat 4 was eliminated before the drain"
        if kind is not None:
            assert out["elimination_reason"] == EARLIER[kind]
        payload = drain["payload"]
        assert (payload["source_seat"], payload["amount"], payload["gain"]) == (1, 3, True)
        assert seat_in(final, 4) == seat_in(before, 4)
        assert seat_in(final, 1)["life"] == seat_in(before, 1)["life"] + 6
        assert [seat_in(final, i)["life"] for i in (2, 3)] == [37, 37]
        assert out_at_drain(final) == []

    return rule


def hand_off_rule(
    check: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], None],
) -> Rule:
    def rule(
        v: dict[str, Any], final: dict[str, Any], drain: dict[str, Any], before: dict[str, Any]
    ) -> None:
        assert before["monarch"] is not None or before["initiative"] is not None
        for key in MONARCH_KEYS:
            if before[key] is not None:
                assert final[key] is not None, f"{key} of the eliminated holder moved"
        check(final, before, drain)

    return rule


def rule_amount_1(v: Any, final: Any, d: Any, before: Any) -> None:
    assert d["payload"]["amount"] == 1
    assert [s["life"] for s in final["seats"]] == [43, 39, 39, 39]


def rule_amount_999(v: Any, final: Any, d: Any, before: Any) -> None:
    assert d["payload"]["amount"] == 999
    assert [s["life"] for s in final["seats"]] == [3037, -959, -959, -959]
    assert out_at_drain(final) == [2, 3, 4]


def rule_earlier_keeps_seq(v: Any, final: Any, d: Any, before: Any) -> None:
    earlier = [s for s in before["seats"] if s["eliminated_at_seq"] is not None]
    assert len(earlier) >= 1
    for s in earlier:
        assert seat_in(final, s["seat"]) == s
        assert s["eliminated_at_seq"] < final["last_seq"]
    assert len(out_at_drain(final)) >= 2


def rule_changes_nothing(v: Any, final: Any, d: Any, before: Any) -> None:
    types = [e["type"] for e in v["events"]]
    for needed in ("commander_damage", "poison_changed", "commander_cast"):
        assert needed in types
    assert strip_drain_fields(final) == strip_drain_fields(before)
    assert final["last_seq"] == before["last_seq"] + 1


def rule_every_opponent_at_once(v: Any, final: Any, d: Any, before: Any) -> None:
    assert [s["seat"] for s in final["seats"] if s["eliminated_at_seq"] is None] == [
        d["payload"]["source_seat"]
    ]
    assert len(out_at_drain(final)) == 3
    assert final["no_winner"] is False


def rule_top_of_the_safe_range(v: Any, final: Any, d: Any, before: Any) -> None:
    assert v["settings"]["starting_life"] == MAX_SAFE
    assert d["payload"]["gain"] is False
    assert [s["life"] for s in final["seats"]] == [MAX_SAFE, *[MAX_SAFE - 3] * 3]


def rule_holder_keeps_it(v: Any, final: Any, d: Any, before: Any) -> None:
    keeper = next(
        (
            k
            for k in MONARCH_KEYS
            if before[k] is not None and before[k] == d["payload"]["source_seat"]
        ),
        None,
    )
    assert keeper is not None, "a crown held by a seat that stands"
    assert final[keeper] == before[keeper]
    assert len(out_at_drain(final)) >= 1


def check_both_out_active_source(final: Any, before: Any, d: Any) -> None:
    assert d["payload"]["source_seat"] == final["active_seat"]
    for key in MONARCH_KEYS:
        assert before[key] in out_at_drain(final)
        assert final[key] == d["payload"]["source_seat"]


def check_every_opponent_out_active(final: Any, before: Any, d: Any) -> None:
    assert final["active_seat"] in out_at_drain(final)
    assert [s["seat"] for s in final["seats"] if s["eliminated_at_seq"] is None] == [
        d["payload"]["source_seat"]
    ]
    for key in MONARCH_KEYS:
        assert final[key] == d["payload"]["source_seat"]


def check_active_opponent_survives(final: Any, before: Any, d: Any) -> None:
    assert final["active_seat"] != d["payload"]["source_seat"]
    assert seat_in(final, final["active_seat"])["eliminated_at_seq"] is None
    for key in MONARCH_KEYS:
        assert before[key] in out_at_drain(final)
        assert final[key] == final["active_seat"]


def check_active_out_with_holders(final: Any, before: Any, d: Any) -> None:
    assert final["active_seat"] in out_at_drain(final)
    for key in MONARCH_KEYS:
        assert before[key] in out_at_drain(final)
        assert final[key] == next_survivor(final)


def check_scan_wraps(final: Any, before: Any, d: Any) -> None:
    order: list[int] = final["order"]
    at = order.index(final["active_seat"])
    assert final["active_seat"] in out_at_drain(final)
    for key in MONARCH_KEYS:
        assert before[key] in out_at_drain(final)
        assert final[key] == next_survivor(final)
        assert order.index(final[key]) < at, "the scan wrapped"
    assert seat_in(final, order[(at + 1) % len(order)])["eliminated_at_seq"] is not None


def rule_unknown_keys(v: Any, final: Any, d: Any, before: Any) -> None:
    extra = [k for k in d["payload"] if k not in ("source_seat", "amount", "gain")]
    assert extra != []


def rule_no_opponent_left(v: Any, final: Any, d: Any, before: Any) -> None:
    assert [s["seat"] for s in before["seats"] if s["eliminated_at_seq"] is None] == [
        d["payload"]["source_seat"]
    ]
    assert canonical({**final, "last_seq": 0}) == canonical({**before, "last_seq": 0})
    assert final["last_seq"] == before["last_seq"] + 1


def rule_several_leave_source_alone(v: Any, final: Any, d: Any, before: Any) -> None:
    assert len(out_at_drain(final)) >= 2
    assert [s["seat"] for s in final["seats"] if s["eliminated_at_seq"] is None] == [
        d["payload"]["source_seat"]
    ]
    assert final["no_winner"] is False


def rule_several_another_survives(v: Any, final: Any, d: Any, before: Any) -> None:
    assert len(out_at_drain(final)) >= 2
    assert len([s for s in final["seats"] if s["eliminated_at_seq"] is None]) >= 2
    assert final["no_winner"] is False


def rule_source_not_active(v: Any, final: Any, d: Any, before: Any) -> None:
    assert d["payload"]["source_seat"] != final["active_seat"]


def rule_starting_life_0(v: Any, final: Any, d: Any, before: Any) -> None:
    assert v["settings"]["starting_life"] == 0
    assert out_at_drain(final) == [2, 3, 4]
    assert [s["life"] for s in final["seats"]] == [3, -1, -1, -1]
    assert d["payload"]["amount"] == 1


def rule_with_gain(v: Any, final: Any, d: Any, before: Any) -> None:
    payload = d["payload"]
    assert (payload["source_seat"], payload["amount"], payload["gain"]) == (1, 3, True)
    assert [s["life"] for s in final["seats"]] == [49, 37, 37, 37]


def rule_without_gain_eliminated(v: Any, final: Any, d: Any, before: Any) -> None:
    assert d["payload"]["gain"] is False
    assert len(out_at_drain(final)) >= 2
    assert seat_in(final, 1)["life"] == seat_in(before, 1)["life"]


def rule_without_gain(v: Any, final: Any, d: Any, before: Any) -> None:
    payload = d["payload"]
    assert (payload["source_seat"], payload["amount"], payload["gain"]) == (1, 3, False)
    assert [s["life"] for s in final["seats"]] == [40, 37, 37, 37]


def rule_active_out_then_turn(v: Any, final: Any, d: Any, before: Any) -> None:
    drained = plain(state_after(v, last_drain(v) + 1))
    assert drained["active_seat"] in out_at_drain(drained)
    assert v["events"][-1]["type"] == "turn_passed"
    assert final["active_seat"] != drained["active_seat"]
    assert final["turn"] == drained["turn"] + 1


def rule_first_seat_round(v: Any, final: Any, d: Any, before: Any) -> None:
    at = last_drain(v)
    drained = plain(state_after(v, at + 1))
    assert drained["first_seat"] in out_at_drain(drained)
    assert all(e["type"] == "turn_passed" for e in v["events"][at + 1 :])
    assert len(v["events"]) - at - 1 == 3
    assert final["round"] == drained["round"] + 1


def rule_full_draw(v: Any, final: Any, d: Any, before: Any) -> None:
    assert v["events"][-1]["type"] == "player_conceded"
    assert final["no_winner"] is True
    assert [s for s in final["seats"] if s["eliminated_at_seq"] is None] == []
    assert seat_in(final, d["payload"]["source_seat"])["elimination_reason"] == "concession"
    drained = plain(state_after(v, last_drain(v) + 1))
    assert drained["no_winner"] is False


def rule_second_drain(v: Any, final: Any, d: Any, before: Any) -> None:
    assert len([e for e in v["events"] if e["type"] == "group_drain"]) == 2
    assert [s["seat"] for s in before["seats"] if s["eliminated_at_seq"] is None] == [
        d["payload"]["source_seat"]
    ]
    assert canonical({**final, "last_seq": 0}) == canonical({**before, "last_seq": 0})


def rule_earlier_drain_skipped(v: Any, final: Any, d: Any, before: Any) -> None:
    assert len([e for e in v["events"] if e["type"] == "group_drain"]) == 2
    earlier = [s for s in before["seats"] if s["eliminated_at_seq"] is not None]
    assert len(earlier) >= 1
    for s in earlier:
        assert seat_in(final, s["seat"]) == s
    assert earlier[0]["elimination_reason"] == "life"
    assert earlier[0]["eliminated_at_seq"] == before["last_seq"]


def rule_round_of_the_drain(v: Any, final: Any, d: Any, before: Any) -> None:
    assert final["round"] >= 2
    earlier = [s for s in before["seats"] if s["eliminated_at_seq"] is not None]
    assert len(earlier) >= 1
    for s in earlier:
        assert s["eliminated_round"] == 1
        assert seat_in(final, s["seat"]) == s
    assert len(out_at_drain(final)) >= 2
    for seat_id in out_at_drain(final):
        assert seat_in(final, seat_id)["eliminated_round"] == final["round"]
    assert len([e for e in v["events"] if e["type"] == "turn_passed"]) >= 1
    assert d["payload"]["gain"] is True


RULES: dict[str, Rule] = {
    "amount-1-is-the-smallest-drain": rule_amount_1,
    "amount-999-takes-every-opponent-far-below-zero": rule_amount_999,
    "an-earlier-elimination-keeps-its-own-seq-while-several-more-share-a-new-one": (
        rule_earlier_keeps_seq
    ),
    "an-eliminated-opponent-is-skipped-and-not-counted-in-the-gain": skip_rule(None),
    "an-opponent-eliminated-by-life-loss-is-skipped-and-not-counted-in-the-gain": skip_rule("life"),
    "an-opponent-eliminated-by-a-host-elimination-is-skipped-and-not-counted-in-the-gain": (
        skip_rule("declared")
    ),
    "an-opponent-eliminated-by-commander-damage-is-skipped-and-not-counted-in-the-gain": (
        skip_rule("commander-damage")
    ),
    "an-opponent-eliminated-by-poison-is-skipped-and-not-counted-in-the-gain": skip_rule("poison"),
    "changes-nothing-but-life-and-the-elimination-fields": rule_changes_nothing,
    "every-opponent-eliminated-at-once-the-source-stands-and-no-winner-stays-false": (
        rule_every_opponent_at_once
    ),
    "gain-false-at-the-top-of-the-safe-range-is-valid": rule_top_of_the_safe_range,
    "hand-off-a-holder-that-is-not-eliminated-keeps-it": rule_holder_keeps_it,
    "hand-off-both-holders-out-the-active-source-takes-them": hand_off_rule(
        check_both_out_active_source
    ),
    "hand-off-every-opponent-out-including-the-active-seat-the-crowns-go-to-the-only-survivor": (
        hand_off_rule(check_every_opponent_out_active)
    ),
    "hand-off-the-active-opponent-that-survives-takes-the-crowns": hand_off_rule(
        check_active_opponent_survives
    ),
    "hand-off-the-active-seat-out-with-the-holders-the-next-survivor-takes-them": hand_off_rule(
        check_active_out_with_holders
    ),
    "hand-off-the-scan-skips-eliminated-seats-and-wraps-to-the-start-of-the-order": hand_off_rule(
        check_scan_wraps
    ),
    "ignores-unknown-payload-keys": rule_unknown_keys,
    "no-opponent-left-is-a-valid-no-op": rule_no_opponent_left,
    "several-opponents-eliminated-together-leave-the-source-alone": rule_several_leave_source_alone,
    "several-opponents-eliminated-together-share-the-seq-while-another-survives": (
        rule_several_another_survives
    ),
    "the-source-need-not-be-the-active-seat": rule_source_not_active,
    "unvalidated-starting-life-0-the-opponents-are-eliminated-by-the-drain": rule_starting_life_0,
    "with-gain-each-opponent-loses-3-and-the-source-gains-9": rule_with_gain,
    "without-gain-opponents-are-eliminated-and-the-source-keeps-its-life": (
        rule_without_gain_eliminated
    ),
    "without-gain-the-source-keeps-its-life": rule_without_gain,
    "eliminating-the-active-seat-then-turn-passed-moves-to-the-next-survivor": (
        rule_active_out_then_turn
    ),
    (
        "eliminating-the-first-seat-and-another-the-round-goes-up-when-play-passes-the-first-seats-place"
    ): (rule_first_seat_round),
    "every-opponent-eliminated-then-the-last-seat-conceding-is-a-full-draw": rule_full_draw,
    "a-second-drain-after-every-opponent-is-out-is-a-no-op": rule_second_drain,
    "seats-eliminated-by-an-earlier-drain-keep-their-seq-and-are-skipped-by-the-next": (
        rule_earlier_drain_skipped
    ),
    "the-seats-it-eliminates-get-the-round-of-the-drain": rule_round_of_the_drain,
}

# The code each reject vector's name promises (the part after the family prefix).
REJECT_CODES: list[tuple[str, str]] = [
    (r"^amount-(0|1000|negative)$", "invalid_amount"),
    (r"^amount-(absent|null|a-string|a-fraction)$", "invalid_payload"),
    (r"^gain-(absent|null|a-number|a-string)$", "invalid_payload"),
    (r"^source-seat-(0|9|a-string|absent|null)$", "invalid_payload"),
    (r"^source-seat-eliminated(-is-checked-before-the-amount)?$", "seat_eliminated"),
    (r"^source-seat-eliminated-by-", "seat_eliminated"),
    (r"^unknown-source-seat$", "unknown_seat"),
    (r"^unknown-seat-is-checked-before-the-amount$", "unknown_seat"),
    (r"^in-the-lobby$", "invalid_phase"),
    (r"^the-phase-is-checked-before-the-seat$", "invalid_phase"),
    (r"^shape-is-checked-before-the-phase$", "invalid_payload"),
    (
        r"^(a-drained-seat-leaves-the-safe-range-below|a-drained-seat-life-that-is-not-an-integer"
        r"|the-gain-leaves-the-safe-range)$",
        "invalid_amount",
    ),
]
REJECT_REASON = {
    "a-host-declaration": "declared",
    "life-loss": "life",
    "commander-damage": "commander_damage",
    "poison": "poison",
    "an-earlier-group-drain": "life",
}
KILL_TYPES = (
    "player_conceded",
    "player_eliminated",
    "life_changed",
    "commander_damage",
    "poison_changed",
    "group_drain",
)


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def seat_joined_seats(events: list[dict[str, Any]]) -> list[Any]:
    return [e["payload"]["seat"] for e in events if e["type"] == "seat_joined"]


def reject_probes(vector: dict[str, Any], before: list[dict[str, Any]]) -> dict[str, bool]:
    """What each reject vector's name promises about its content."""
    index = vector["expect"]["error"]["index"]
    p = vector["events"][index]["payload"]
    started_game = any(e["type"] == "game_started" for e in before)
    joined_seats = seat_joined_seats(before)
    amount = p.get("amount", ABSENT)
    out_of_range = is_number(p.get("amount")) and (p["amount"] < 1 or p["amount"] > 999)
    life = vector["settings"].get("starting_life")
    return {
        "amount-0": amount == 0,
        "amount-1000": amount == 1000,
        "amount-negative": isinstance(amount, int) and not isinstance(amount, bool) and amount < 0,
        "amount-absent": amount is ABSENT,
        "amount-null": "amount" in p and p["amount"] is None,
        "amount-a-string": isinstance(p.get("amount"), str),
        "amount-a-fraction": isinstance(p.get("amount"), float) and not p["amount"].is_integer(),
        "gain-absent": "gain" not in p,
        "gain-null": "gain" in p and p["gain"] is None,
        "gain-a-number": is_number(p.get("gain")),
        "gain-a-string": isinstance(p.get("gain"), str),
        "source-seat-0": p.get("source_seat") == 0 and "source_seat" in p,
        "source-seat-9": p.get("source_seat") == 9,
        "source-seat-a-string": isinstance(p.get("source_seat"), str),
        "source-seat-absent": "source_seat" not in p,
        "source-seat-null": "source_seat" in p and p["source_seat"] is None,
        "unknown-source-seat": isinstance(p.get("source_seat"), int)
        and 1 <= p["source_seat"] <= 8
        and p["source_seat"] not in joined_seats,
        "unknown-seat-is-checked-before-the-amount": p.get("source_seat") not in joined_seats
        and out_of_range,
        "in-the-lobby": not started_game,
        "the-phase-is-checked-before-the-seat": not started_game
        and p.get("source_seat") not in joined_seats,
        "shape-is-checked-before-the-phase": not started_game and "gain" not in p,
        "source-seat-eliminated-is-checked-before-the-amount": out_of_range,
        "the-gain-leaves-the-safe-range": p.get("gain") is True and life == MAX_SAFE,
        "a-drained-seat-leaves-the-safe-range-below": life == -MAX_SAFE,
        "a-drained-seat-life-that-is-not-an-integer": isinstance(life, str),
    }


def test_vectors_there_are_at_least_63_48_of_the_implementation_and_15_added_here() -> None:
    require(VECTORS_DIR)
    assert len(vector_files()) >= 63


def test_vectors_every_accept_vector_has_a_rule_and_every_rule_has_a_vector() -> None:
    require(VECTORS_DIR)
    accepts = [
        FAMILY_PREFIX.sub("", f).removesuffix(".json")
        for f in vector_files()
        if f.startswith("accept-")
    ]
    assert sorted(accepts) == sorted(RULES)


@pytest.mark.parametrize("file", vector_files())
def test_vectors_a_vector_is_named_after_its_content(file: str) -> None:
    vector = load_vector(file)
    stem = file.removesuffix(".json")
    assert vector["name"] == stem
    short = FAMILY_PREFIX.sub("", stem)
    if stem.startswith("accept-"):
        final = vector["expect"]["state"]
        at = last_drain(vector)
        assert at >= 0, "an applied group_drain event"
        before = plain(state_after(vector, at))
        rule = RULES.get(short)
        assert rule is not None, f"no rule for {short}"
        rule(vector, final, vector["events"][at], before)
        return
    error = vector["expect"]["error"]
    index, code = error["index"], error["code"]
    assert vector["events"][index]["type"] == "group_drain"
    assert index == len(vector["events"]) - 1
    promised = next((c for pattern, c in REJECT_CODES if re.search(pattern, short)), None)
    assert promised is not None, f"no code is promised by the name {short}"
    assert code == promised
    before_events = vector["events"][:index]
    probes = reject_probes(vector, before_events)
    if short in probes:
        assert probes[short], f"the content of {short}"
    else:
        assert re.match(r"^source-seat-eliminated(-by-.*)?$", short)
    if short.startswith("source-seat-eliminated"):
        payload = vector["events"][index]["payload"]
        killed_state = plain(state_after(vector, index))
        assert seat_in(killed_state, payload["source_seat"])["eliminated_at_seq"] is not None
        assert any(e["type"] in KILL_TYPES for e in before_events)
        how = re.search(r"-by-(.*)$", short)
        if how is not None:
            assert how.group(1) in REJECT_REASON, how.group(1)
            reason = seat_in(killed_state, payload["source_seat"])["elimination_reason"]
            assert reason == REJECT_REASON[how.group(1)]
            if how.group(1) == "an-earlier-group-drain":
                assert len([e for e in before_events if e["type"] == "group_drain"]) == 1


def test_vectors_criterion_1_gain_true_gives_49_37_37_37_and_gain_false_keeps_40() -> None:
    a = load_vector(
        "accept-group-drain-with-gain-each-opponent-loses-3-and-the-source-gains-9.json"
    )
    drains = [e["payload"] for e in a["events"] if e["type"] == "group_drain"]
    assert drains == [{"source_seat": 1, "amount": 3, "gain": True}]
    assert [s["life"] for s in a["expect"]["state"]["seats"]] == [49, 37, 37, 37]
    b = load_vector("accept-group-drain-without-gain-the-source-keeps-its-life.json")
    assert [s["life"] for s in b["expect"]["state"]["seats"]] == [40, 37, 37, 37]


def test_vectors_criterion_2_seat_4_out_by_each_kind_then_37_37_46() -> None:
    stems = [
        "an-eliminated-opponent",
        "an-opponent-eliminated-by-life-loss",
        "an-opponent-eliminated-by-a-host-elimination",
        "an-opponent-eliminated-by-commander-damage",
        "an-opponent-eliminated-by-poison",
    ]
    reasons: list[str] = []
    for stem in stems:
        v = load_vector(f"accept-group-drain-{stem}-is-skipped-and-not-counted-in-the-gain.json")
        final = v["expect"]["state"]
        assert [seat_in(final, i)["life"] for i in (1, 2, 3)] == [46, 37, 37]
        reasons.append(seat_in(final, 4)["elimination_reason"])
    assert reasons == ["concession", "life", "declared", "commander_damage", "poison"]


@pytest.mark.parametrize(
    "stem",
    [
        "several-opponents-eliminated-together-leave-the-source-alone",
        "several-opponents-eliminated-together-share-the-seq-while-another-survives",
    ],
)
def test_vectors_criterion_3_seats_2_and_3_at_2_life_are_out_together_at_the_event_seq(
    stem: str,
) -> None:
    v = load_vector(f"accept-group-drain-{stem}.json")
    final = v["expect"]["state"]
    life_events = [e["payload"] for e in v["events"] if e["type"] == "life_changed"]
    assert life_events == [{"seat": 2, "delta": -38}, {"seat": 3, "delta": -38}]
    for seat_id in (2, 3):
        seat = seat_in(final, seat_id)
        assert seat["life"] == -1
        assert seat["elimination_reason"] == "life"
        assert seat["eliminated_by"] == 1
        assert seat["eliminated_at_seq"] == final["last_seq"]
    assert final["no_winner"] is False
    alone = [s["seat"] for s in final["seats"] if s["eliminated_at_seq"] is None]
    assert (final["phase"], final["winner_seat"]) == (
        ("ending", alone[0]) if len(alone) == 1 else ("active", None)
    )


def test_vectors_the_kinds_of_task_t_6_1_7_3_each_have_a_vector() -> None:
    files = vector_files()

    def has(pattern: str) -> bool:
        return any(re.search(pattern, f) for f in files)

    assert has(r"^accept-group-drain-with-gain-")
    assert has(r"^accept-group-drain-without-gain-")
    assert has(r"^accept-group-drain-an-.*eliminated.*-is-skipped")
    assert has(r"^accept-group-drain-several-opponents-eliminated-together-")
    assert has(r"^accept-group-drain-every-opponent-eliminated-at-once-")
    assert has(r"^accept-group-drain-no-opponent-left-")
    assert has(r"^reject-group-drain-amount-0\.json$")
    assert has(r"^reject-group-drain-amount-1000\.json$")


def test_vectors_the_multi_seat_vectors_s_6_1_3_owed_and_a_drain_then_turn_passed_exist() -> None:
    files = vector_files()

    def has(pattern: str) -> bool:
        return any(re.search(pattern, f) for f in files)

    assert has(r"^accept-group-drain-several-opponents-eliminated-together-")
    assert has(r"^accept-group-drain-an-earlier-elimination-keeps-its-own-seq-")
    assert has(r"then-turn-passed|the-round-goes-up-when-play-passes")
