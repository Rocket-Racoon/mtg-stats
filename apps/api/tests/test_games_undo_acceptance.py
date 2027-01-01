"""S-6.6.2 "Who can undo, and when": reverts submitted to the game room, criterion by criterion."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from alembic import command
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import db
from app.core import websocket as rooms
from app.core.db import AppSession
from app.games.core import Actor, GameState
from app.games.services import Appended, append_event, get_snapshot, read_events_since
from app.games.services.guest_access import GameActor
from app.games.services.submit import submit_handler
from tests.games_support import submission
from tests.migration_support import alembic_config, temporary_database
from tests.test_game_room_acceptance import (
    Table,
    guest_token,
    join,
    make_table,
    serve,
    user_token,
)
from tests.test_game_submit_acceptance import envelope, start, submit
from tests.ws_support import ClosedError, connect

# The test database is never migrated: build the real tables in the rolled-back transaction.
pytestmark = pytest.mark.usefixtures("app_schema")

# ``start`` leaves the member in seat 1, a guest in seat 2 and the host in seat 3, at seq 5.
LIFE = {"seat": 1, "delta": -1}


async def add(
    session: AppSession,
    table: Table,
    who: str,
    type_: str = "life_changed",
    payload: dict[str, Any] | None = None,
) -> int:
    """Append an event by ``who`` without the room's permission check; returns its ``seq``."""
    player_id = {"host": table.host_id, "member": table.member_id, "guest": table.guest_id}[who]
    result = await append_event(
        session,
        table.game_id,
        submission(table.game_id, type_, LIFE if payload is None else payload),
        actor=Actor(kind="player", player_id=str(player_id)),
    )
    assert isinstance(result, Appended), result
    await session.commit()
    return result.event.seq


def token_of(table: Table, who: str) -> str:
    if who == "guest":
        return guest_token(table)
    users = {"host": table.host_user, "member": table.member_user, "other": table.outsider_user}
    return user_token(users[who])


async def revert(app: FastAPI, table: Table, who: str, target: Any) -> dict[str, Any]:
    async with connect(app, table.path) as socket:
        await join(socket, token_of(table, who))
        return await submit(socket, envelope(table, "event_reverted", {"target_seq": target}))


def outcome(reply: dict[str, Any]) -> str:
    return str(reply.get("code", reply["type"]))


async def state_of(session: AppSession, table: Table) -> GameState:
    return (await get_snapshot(session, table.game_id))[0]


async def started(session: AppSession, api_app: FastAPI, *, mode: str = "casual") -> Any:
    table = await make_table(session)
    await start(session, table, trust_mode=mode)
    return table, serve(api_app, session)


# --- criterion 1: a player's own 10 most recent events ---------------------------------------


@pytest.mark.parametrize("who", ["member", "guest"])
@pytest.mark.parametrize(
    ("nth_newest", "expected"), [(1, "ack"), (10, "ack"), (11, "undo_window_expired")]
)
async def test_a_player_reverts_their_own_ten_most_recent_events(
    db_session: AppSession, api_app: FastAPI, who: str, nth_newest: int, expected: str
) -> None:
    table, app = await started(db_session, api_app)
    mine = [await add(db_session, table, who) for _ in range(11)]
    for _ in range(12):  # other players' events do not use up my window
        await add(db_session, table, "host")

    reply = await revert(app, table, who, mine[-nth_newest])

    assert outcome(reply) == expected, reply


async def test_reverts_do_not_count_towards_either_window(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table, app = await started(db_session, api_app)
    mine = [await add(db_session, table, "member") for _ in range(10)]
    for target in mine[-3:]:
        assert outcome(await revert(app, table, "member", target)) == "ack"

    assert outcome(await revert(app, table, "member", mine[0])) == "ack"


# --- criterion 2: the host and the game's 10 most recent events ------------------------------


@pytest.mark.parametrize(
    ("author", "nth_newest", "expected"),
    [
        ("host", 10, "ack"),
        ("member", 10, "ack"),
        ("guest", 10, "ack"),
        ("member", 11, "undo_window_expired"),
        ("guest", 11, "undo_window_expired"),
    ],
)
async def test_the_host_reverts_the_games_ten_most_recent_events(
    db_session: AppSession, api_app: FastAPI, author: str, nth_newest: int, expected: str
) -> None:
    table, app = await started(db_session, api_app)
    target = await add(db_session, table, author)
    for _ in range(nth_newest - 1):
        await add(db_session, table, "guest")

    reply = await revert(app, table, "host", target)

    assert outcome(reply) == expected, reply


@pytest.mark.parametrize(("nth_own", "expected"), [(10, "ack"), (11, "undo_window_expired")])
async def test_the_host_also_has_their_own_window_as_a_player(
    db_session: AppSession, api_app: FastAPI, nth_own: int, expected: str
) -> None:
    table, app = await started(db_session, api_app)
    mine = [await add(db_session, table, "host") for _ in range(nth_own)]
    for _ in range(10):  # push all of them out of the game's window
        await add(db_session, table, "guest")

    reply = await revert(app, table, "host", mine[0])

    assert outcome(reply) == expected, reply


# --- criterion 3: nobody else's events -------------------------------------------------------


@pytest.mark.parametrize("mode", ["casual", "strict"])
@pytest.mark.parametrize(
    ("author", "who"),
    [("host", "member"), ("guest", "member"), ("member", "guest")],
)
async def test_a_player_cannot_revert_another_players_event_even_on_their_own_seat(
    db_session: AppSession, api_app: FastAPI, mode: str, author: str, who: str
) -> None:
    table, app = await started(db_session, api_app, mode=mode)
    seat = {"member": 1, "guest": 2}[who]
    target = await add(db_session, table, author, payload={"seat": seat, "delta": -3})
    before = await read_events_since(db_session, table.game_id, 0)

    reply = await revert(app, table, who, target)

    assert outcome(reply) == "forbidden", reply
    assert await read_events_since(db_session, table.game_id, 0) == before


async def test_ownership_is_checked_before_the_window(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table, app = await started(db_session, api_app)
    target = await add(db_session, table, "host")
    for _ in range(11):
        await add(db_session, table, "host")

    assert outcome(await revert(app, table, "member", target)) == "forbidden"


async def test_a_spectator_reverts_nothing(db_session: AppSession, api_app: FastAPI) -> None:
    table, app = await started(db_session, api_app)
    target = await add(db_session, table, "member")

    # someone who is not at the table is not even admitted to the room (S-6.8.1 is not built)
    with pytest.raises(ClosedError) as closed:
        await revert(app, table, "other", target)
    assert closed.value.code == 4403


@pytest.mark.parametrize(
    ("target", "expected"),
    [(None, "invalid_payload"), ("6", "invalid_payload"), (999, "invalid_payload")],
)
async def test_a_bad_target_is_refused_by_the_reducer_rules(
    db_session: AppSession, api_app: FastAPI, target: Any, expected: str
) -> None:
    table, app = await started(db_session, api_app)

    assert outcome(await revert(app, table, "member", target)) == expected


# --- criterion 4: a redo follows the original event's rules ----------------------------------


async def test_the_owner_redoes_their_event_even_when_the_host_reverted_it(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table, app = await started(db_session, api_app)
    target = await add(db_session, table, "member", payload={"seat": 1, "delta": -7})
    undone = await revert(app, table, "host", target)
    assert outcome(undone) == "ack"

    assert outcome(await revert(app, table, "guest", undone["seq"])) == "forbidden"
    redone = await revert(app, table, "member", undone["seq"])

    assert outcome(redone) == "ack", redone
    assert (await state_of(db_session, table)).seats[0].life == 33
    # and the redo of the redo is still judged as the member's event
    assert outcome(await revert(app, table, "guest", redone["seq"])) == "forbidden"
    assert outcome(await revert(app, table, "member", redone["seq"])) == "ack"


@pytest.mark.parametrize("who", ["member", "host"])
async def test_a_redo_expires_with_the_original_event(
    db_session: AppSession, api_app: FastAPI, who: str
) -> None:
    table, app = await started(db_session, api_app)
    target = await add(db_session, table, "member")
    undone = await revert(app, table, "member", target)
    for _ in range(10):
        await add(db_session, table, "member")

    assert outcome(await revert(app, table, who, undone["seq"])) == "undo_window_expired"


# --- criterion 5: two clients revert the same event ------------------------------------------


@pytest.fixture
def migrated_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    with temporary_database(monkeypatch) as url:
        db.get_sessionmaker.cache_clear()
        db.get_engine.cache_clear()
        command.upgrade(alembic_config(), "head")
        try:
            yield url
        finally:
            db.get_sessionmaker.cache_clear()
            db.get_engine.cache_clear()


@pytest.fixture
async def committed(migrated_url: str) -> AsyncIterator[list[async_sessionmaker[AppSession]]]:
    """Two session makers with their own pools, standing in for two API processes."""
    engines = [create_async_engine(migrated_url) for _ in range(2)]
    try:
        yield [
            async_sessionmaker(engine, class_=AppSession, expire_on_commit=False)
            for engine in engines
        ]
    finally:
        for engine in engines:
            await engine.dispose()


class SilentHub:
    async def publish(self, room: str, message: dict[str, Any]) -> None:
        return None


async def test_two_concurrent_reverts_give_one_ack_and_one_already_reverted(
    committed: list[async_sessionmaker[AppSession]],
) -> None:
    async with committed[0]() as session:
        table = await make_table(session)
        await start(session, table)
        target = await add(session, table, "member")

    def send(maker: async_sessionmaker[AppSession], user: UUID, player: UUID) -> Any:
        handle = submit_handler(maker, table.game_id, room="r", hub=cast(rooms.Hub, SilentHub()))
        actor = GameActor(
            kind="user",
            player_id=player,
            user_id=user,
            game_id=table.game_id,
            token_id="t",
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        identity = cast(rooms.Authenticated, SimpleNamespace(context=actor))
        event = envelope(table, "event_reverted", {"target_seq": target})
        return handle(identity, {"type": "submit", "event": event})

    replies = await asyncio.wait_for(
        asyncio.gather(
            send(committed[0], table.member_user, table.member_id),
            send(committed[1], table.host_user, table.host_id),
        ),
        60,
    )

    assert sorted(outcome(reply) for reply in replies) == ["ack", "already_reverted"]


# --- criterion 6: one event, so one revert ---------------------------------------------------


@pytest.mark.parametrize(
    ("type_", "payload", "lives"),
    [
        ("life_changed", {"seat": 1, "delta": 5}, [45, 40, 40]),
        ("group_drain", {"source_seat": 1, "amount": 3, "gain": True}, [46, 37, 37]),
    ],
)
async def test_a_batch_or_group_drain_is_undone_whole(
    db_session: AppSession,
    api_app: FastAPI,
    type_: str,
    payload: dict[str, Any],
    lives: list[int],
) -> None:
    table, app = await started(db_session, api_app)
    target = await add(db_session, table, "member", type_, payload)
    assert [s.life for s in (await state_of(db_session, table)).seats] == lives

    assert outcome(await revert(app, table, "member", target)) == "ack"

    assert [s.life for s in (await state_of(db_session, table)).seats] == [40, 40, 40]


# --- the ack, and what keeps the seat rows right ---------------------------------------------


async def test_the_ack_of_a_revert_lists_the_voided_events_and_other_acks_do_not(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table, app = await started(db_session, api_app)
    added = await add(db_session, table, "member", "poison_changed", {"seat": 1, "delta": 3})
    removed = await add(db_session, table, "member", "poison_changed", {"seat": 1, "delta": -2})
    async with connect(app, table.path) as socket:
        await join(socket, user_token(table.member_user))
        plain = await submit(socket, envelope(table, "life_changed", LIFE))

    reply = await revert(app, table, "member", added)

    assert "voided" not in plain
    assert reply["voided"] == [removed]


@pytest.mark.parametrize("who", ["host", "member"])
async def test_taking_a_seat_cannot_be_reverted(
    db_session: AppSession, api_app: FastAPI, who: str
) -> None:
    table = await make_table(db_session)
    app = serve(api_app, db_session)
    own_join = await add(
        db_session,
        table,
        "member",
        "seat_joined",
        {"seat": 4, "player_id": None, "name": "Extra"},
    )

    assert outcome(await revert(app, table, who, own_join)) == "not_revertible"


async def test_what_is_never_revertible_says_so_however_old_it_is(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table, app = await started(db_session, api_app)
    for _ in range(12):
        await add(db_session, table, "host")

    assert outcome(await revert(app, table, "host", 1)) == "not_revertible"
