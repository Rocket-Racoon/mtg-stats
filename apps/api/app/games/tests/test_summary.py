"""The summary built from a log (S-6.7.2), on logs made in memory."""

import itertools
import time
from typing import Any

import pytest

from app.games.core import GameState, ReplayOk, apply, initial_state, replay
from app.games.services.events import StoredEvent
from app.games.services.summary import GameSummary, summarize
from app.games.tests.lobby_helpers import GAME_ID, PLAYER_ID

Step = tuple[str, dict[str, Any]]

_ids = itertools.count(1)


def _table(seats: int) -> list[Step]:
    return [
        *(
            ("seat_joined", {"seat": n, "player_id": None, "name": f"P{n}"})
            for n in range(1, seats + 1)
        ),
        ("game_started", {"first_seat": 1, "started_at": "2026-11-21T12:00:00.000Z"}),
    ]


def _play(steps: list[Step]) -> tuple[GameState, list[StoredEvent]]:
    events = [
        StoredEvent(
            event_id=f"00000000-0000-4000-8000-{next(_ids):012d}",
            game_id=GAME_ID,
            seq=seq,
            type=type_,
            payload=payload,
            actor={"kind": "player", "player_id": PLAYER_ID},
            on_behalf_of_seat=None,
            ts=f"2026-11-21T12:{seq // 60:02d}:{seq % 60:02d}.000Z",
            v=1,
        )
        for seq, (type_, payload) in enumerate(steps, start=1)
    ]
    outcome = replay(initial_state(GAME_ID), [event.to_wire() for event in events])
    assert isinstance(outcome, ReplayOk), outcome
    return outcome.state, events


def _summary(steps: list[Step], seats: int = 4) -> GameSummary:
    return summarize(*_play([*_table(seats), *steps]))


def _places(summary: GameSummary) -> list[tuple[int, str]]:
    return [(s.placement, s.result) for s in summary.seats]


def test_seats_eliminated_by_one_event_share_a_place() -> None:
    summary = _summary(
        [
            ("life_changed", {"seat": 4, "delta": -40}),
            ("life_changed", {"seat": 2, "delta": -38}),
            ("life_changed", {"seat": 3, "delta": -38}),
            ("group_drain", {"source_seat": 1, "amount": 2, "gain": False}),
        ]
    )

    assert _places(summary) == [(1, "win"), (2, "loss"), (2, "loss"), (4, "loss")]
    assert (summary.winner_seat, summary.win_condition) == (1, "life_drain")


def test_full_draw_shares_first_place_and_has_no_condition() -> None:
    summary = _summary(
        [
            ("player_conceded", {"seat": 4}),
            ("game_end_requested", {"no_winner": True}),
        ]
    )

    assert _places(summary) == [(1, "draw"), (1, "draw"), (1, "draw"), (4, "loss")]
    assert (summary.no_winner, summary.winner_seat, summary.win_condition) == (True, None, None)


@pytest.mark.parametrize(
    ("last", "condition"),
    [
        (("life_changed", {"seat": 2, "delta": -40}), "combat_damage"),
        (("group_drain", {"source_seat": 1, "amount": 40, "gain": False}), "life_drain"),
        (("drain", {"source_seat": 1, "target_seat": 2, "amount": 40}), "life_drain"),
        (("poison_changed", {"seat": 2, "delta": 10}), "poison"),
        (
            (
                "commander_damage",
                {"source_seat": 1, "commander": 0, "target_seat": 2, "amount": 21},
            ),
            "commander_damage",
        ),
        (("player_conceded", {"seat": 2}), "concession"),
        (("player_eliminated", {"seat": 2, "cause": "mill"}), "mill"),
        (("player_eliminated", {"seat": 2}), "last_standing"),
    ],
)
def test_condition_proposed_from_the_last_elimination(last: Step, condition: str) -> None:
    assert _summary([last], seats=2).win_condition == condition


def test_concession_after_another_kind_of_elimination_is_last_standing() -> None:
    summary = _summary(
        [("life_changed", {"seat": 2, "delta": -40}), ("player_conceded", {"seat": 3})], seats=3
    )

    assert summary.win_condition == "last_standing"


def test_host_request_gives_the_condition_and_the_standing_losers_share_second() -> None:
    summary = _summary(
        [
            ("turn_passed", {}),
            (
                "game_end_requested",
                {"winner_seat": 3, "win_condition": "other", "win_condition_note": "Time"},
            ),
        ],
        seats=3,
    )

    assert _places(summary) == [(2, "loss"), (2, "loss"), (1, "win")]
    assert (summary.win_condition, summary.win_condition_note) == ("other", "Time")
    assert (summary.round_count, summary.turn_count) == (1, 2)


def test_reverted_events_are_ignored_and_duration_ends_where_ending_starts() -> None:
    summary = _summary(
        [
            ("player_conceded", {"seat": 2}),  # seq 4: reverted
            ("event_reverted", {"target_seq": 4}),
            ("life_changed", {"seat": 2, "delta": -40}),  # seq 6: the game ends here
            ("turn_passed", {}),
        ],
        seats=2,
    )

    assert summary.win_condition == "combat_damage"
    assert summary.duration_seconds == 6


def test_a_2000_event_game_is_summarized_in_under_200_ms() -> None:
    steps: list[Step] = [*_table(4), *[("turn_passed", {})] * 1994]
    steps.append(("game_end_requested", {"winner_seat": 1, "win_condition": "combo"}))
    state, events = _play(steps)
    assert len(events) == 2000

    started = time.perf_counter()
    summarize(state, events)

    assert time.perf_counter() - started < 0.2


def test_the_summary_is_a_valid_game_ended_payload() -> None:
    state, events = _play(
        [*_table(3), ("life_changed", {"seat": 2, "delta": -40}), ("player_conceded", {"seat": 3})]
    )
    summary = summarize(state, events)

    outcome = apply(
        state,
        {
            **events[-1].to_wire(),
            "event_id": "00000000-0000-4000-8000-999999999999",
            "seq": state.last_seq + 1,
            "type": "game_ended",
            "payload": {
                "summary": {
                    "no_winner": summary.no_winner,
                    "win_condition": summary.win_condition,
                    "win_condition_note": summary.win_condition_note,
                    "round_count": summary.round_count,
                    "seats": [
                        {"seat": s.seat, "placement": s.placement, "result": s.result}
                        for s in summary.seats
                    ],
                }
            },
        },
    )

    assert outcome.ok, outcome
