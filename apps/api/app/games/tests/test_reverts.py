"""Internals of the revert fold: its checkpoints must equal a fold from scratch."""

import random

from app.games.core import ApplyOk, GameState, ReplayOk, apply, initial_state, replay
from app.games.core.reverts import excluded_seqs
from app.games.tests.lobby_helpers import make_event

SETUP: list[tuple[str, dict[str, object]]] = [
    ("seat_joined", {"seat": 1, "player_id": None, "name": ""}),
    ("seat_joined", {"seat": 2, "player_id": None, "name": ""}),
    ("seat_joined", {"seat": 3, "player_id": None, "name": ""}),
    ("game_started", {"first_seat": 1, "started_at": ""}),
]
PLAY: list[tuple[str, dict[str, object]]] = [
    ("turn_passed", {}),
    ("life_changed", {"seat": 1, "delta": -15}),
    ("life_changed", {"seat": 2, "delta": 7}),
    ("poison_changed", {"seat": 3, "delta": 4}),
    ("poison_changed", {"seat": 3, "delta": -3}),
    ("monarch_set", {"seat": 2}),
    ("player_conceded", {"seat": 2}),
]


def _from_scratch(initial: GameState, log: list[dict[str, object]]) -> GameState:
    reverts = {
        seq: e["payload"]["target_seq"]  # type: ignore[index]
        for seq, e in enumerate(log, start=1)
        if e["type"] == "event_reverted"
    }
    excluded = excluded_seqs(reverts)
    state = initial
    voided: list[int] = []
    for seq, event in enumerate(log, start=1):
        result = None
        if seq not in excluded and seq not in reverts:
            result = apply(state.model_copy(update={"last_seq": seq - 1}), event)
        if isinstance(result, ApplyOk):
            state = result.state
        else:
            voided += [seq] if result is not None else []
            state = state.model_copy(update={"last_seq": seq})
    return state.model_copy(update={"voided": voided, "reverted": sorted(excluded)})


def test_random_logs_with_reverts_fold_like_a_fold_from_scratch() -> None:
    rng = random.Random(661)  # noqa: S311
    for _ in range(40):
        initial = initial_state("g")
        log = [make_event(t, p, game_id="g") for t, p in SETUP]
        for _ in range(60):
            if rng.random() < 0.3:
                event = make_event(
                    "event_reverted", {"target_seq": rng.randint(5, len(log) + 1)}, game_id="g"
                )
            else:
                kind, payload = rng.choice(PLAY)
                event = make_event(kind, payload, game_id="g")
            outcome = replay(initial, [*log, event])
            if not isinstance(outcome, ReplayOk):
                assert outcome.index == len(log)  # only the new event can be refused
                continue
            log.append(event)
            assert outcome.state == _from_scratch(initial, log)
