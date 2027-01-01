"""Acceptance tests for S-6.6.1 "Revert an event with a compensating event" through the log.

The reducer rules are pinned by the shared ``event-reverted`` vectors; these tests cover what only
the server does: the log stays as it was, the snapshot and the ack, and rejections write nothing.
"""

from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.games.services import Appended, Rejected, append_event, rebuild_state
from tests.games_rebuild_support import event_rows, independent_state, read_game, state_bytes
from tests.games_support import make_game, player_actor, submission

pytestmark = pytest.mark.usefixtures("app_schema")

SETTINGS = {
    "starting_life": 40,
    "commander_damage_threshold": 21,
    "poison_threshold": 10,
    "trust_mode": "casual",
}


async def send(
    session: AsyncSession, game_id: UUID, type_: str, **payload: Any
) -> Appended | Rejected:
    return await append_event(
        session, game_id, submission(game_id, type_, payload), actor=player_actor()
    )


async def ok(session: AsyncSession, game_id: UUID, type_: str, **payload: Any) -> Appended:
    result = await send(session, game_id, type_, **payload)
    assert isinstance(result, Appended), (type_, result)
    return result


async def started_game(session: AsyncSession) -> UUID:
    """A started four-seat game: seqs 1 to 6."""
    game_id = await make_game(session)
    await ok(session, game_id, "game_created", settings=SETTINGS)
    for seat in (1, 2, 3, 4):
        await ok(session, game_id, "seat_joined", seat=seat, player_id=None, name=f"P{seat}")
    await ok(session, game_id, "game_started", first_seat=1, started_at="2026-11-21T12:00:00.000Z")
    return game_id


def life(result: Appended, seat: int) -> int:
    return next(s.life for s in result.state.seats if s.seat == seat)


async def assert_snapshot_is_the_replay(session: AsyncSession, game_id: UUID) -> None:
    row = await read_game(session, game_id)
    state, count = await independent_state(session, game_id)
    assert row.last_seq == count
    assert state_bytes(row.state) == state_bytes(state.to_json_value())


async def test_a_revert_appends_and_leaves_every_earlier_row_unchanged(
    app_schema: AsyncSession,
) -> None:
    game_id = await started_game(app_schema)
    for _ in range(3):
        await ok(app_schema, game_id, "turn_passed")
    target = await ok(app_schema, game_id, "life_changed", seat=3, delta=-7)
    await ok(app_schema, game_id, "turn_passed")
    await ok(app_schema, game_id, "life_changed", seat=3, delta=2)
    await ok(app_schema, game_id, "turn_passed")
    assert target.event.seq == 10
    before = await event_rows(app_schema, game_id)

    reverted = await ok(app_schema, game_id, "event_reverted", target_seq=10)

    assert reverted.event.seq == 14
    assert life(reverted, 3) == 42
    assert reverted.voided == []
    after = await event_rows(app_schema, game_id)
    assert after[:13] == before  # xmin included: no row was rewritten
    assert len(after) == 14
    await assert_snapshot_is_the_replay(app_schema, game_id)

    redone = await ok(app_schema, game_id, "event_reverted", target_seq=14)
    assert life(redone, 3) == 35
    assert redone.state.reverted == [14]
    # The next ordinary event is applied to the refolded snapshot.
    assert life(await ok(app_schema, game_id, "life_changed", seat=3, delta=1), 3) == 36
    await assert_snapshot_is_the_replay(app_schema, game_id)
    assert not (await rebuild_state(app_schema, game_id)).changed


async def test_the_ack_of_a_revert_lists_the_voided_seqs(app_schema: AsyncSession) -> None:
    game_id = await started_game(app_schema)
    plus = await ok(app_schema, game_id, "poison_changed", seat=2, delta=3)
    minus = await ok(app_schema, game_id, "poison_changed", seat=2, delta=-2)

    result = await ok(app_schema, game_id, "event_reverted", target_seq=plus.event.seq)

    assert result.voided == [minus.event.seq]
    assert result.state.voided == [minus.event.seq]
    assert (await read_game(app_schema, game_id)).state["voided"] == [minus.event.seq]


@pytest.mark.parametrize(
    ("target", "code"),
    [
        (1, "not_revertible"),  # game_created
        (6, "not_revertible"),  # game_started
        (2, "not_revertible"),  # a seat of a started game
        (7, "already_reverted"),
        (99, "invalid_payload"),
    ],
)
async def test_a_rejected_revert_writes_nothing(
    app_schema: AsyncSession, target: int, code: str
) -> None:
    game_id = await started_game(app_schema)
    await ok(app_schema, game_id, "life_changed", seat=1, delta=-1)
    await ok(app_schema, game_id, "event_reverted", target_seq=7)
    rows = await event_rows(app_schema, game_id)
    before = await read_game(app_schema, game_id)

    result = await send(app_schema, game_id, "event_reverted", target_seq=target)

    assert result == Rejected(code)  # type: ignore[arg-type]
    assert await event_rows(app_schema, game_id) == rows
    assert await read_game(app_schema, game_id) == before


async def test_game_ended_is_not_revertible(app_schema: AsyncSession) -> None:
    game_id = await started_game(app_schema)
    await ok(app_schema, game_id, "game_end_requested", no_winner=True)
    seats = [{"seat": seat, "placement": 1, "result": "draw"} for seat in (1, 2, 3, 4)]
    summary = {"no_winner": True, "round_count": 1, "seats": seats}
    ended = await ok(app_schema, game_id, "game_ended", summary=summary)

    result = await send(app_schema, game_id, "event_reverted", target_seq=ended.event.seq)

    assert result == Rejected("not_revertible")


async def test_a_resent_revert_is_a_duplicate(app_schema: AsyncSession) -> None:
    game_id = await started_game(app_schema)
    await ok(app_schema, game_id, "life_changed", seat=1, delta=-1)
    body = submission(game_id, "event_reverted", {"target_seq": 7})
    first = await append_event(app_schema, game_id, body, actor=player_actor())
    again = await append_event(app_schema, game_id, body, actor=player_actor())

    assert isinstance(first, Appended)
    assert isinstance(again, Appended)
    assert again.duplicate
    assert again.event.seq == first.event.seq == 8
