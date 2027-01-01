"""S-6.3.6 "Reconnect and replay missed events", the server's ``sync {since}`` (T-6.3.6.1)."""

import asyncio
import time
from typing import Any

import pytest
from fastapi import FastAPI

from app.core import websocket as rooms
from app.core.db import AppSession
from app.core.websocket import SocketTiming
from app.games.services import ReplayOk, initial_state, read_events_since, replay, room
from tests.test_game_room_acceptance import (
    Table,
    expiring_token,
    guest_token,
    join,
    log,
    make_table,
    serve,
    user_token,
)
from tests.test_game_submit_acceptance import envelope, log_size, start, submit
from tests.ws_support import PATIENT, ClosedError, Socket, connect

# The test database is never migrated: build the real tables in the rolled-back transaction.
pytestmark = pytest.mark.usefixtures("app_schema")

INVALID = {"type": "error", "code": "invalid_message"}


async def play(session: AppSession, table: Table, count: int) -> None:
    """Append ``count`` life changes."""
    for i in range(count):
        await log(session, table, "life_changed", {"seat": 1, "delta": 1 if i % 2 else -1})
    await session.commit()


async def sync(socket: Socket, since: object) -> dict[str, Any]:
    await socket.send({"type": "sync", "since": since})
    return await socket.receive()


async def replayed(socket: Socket, since: int, last_seq: int) -> list[dict[str, Any]]:
    """Send ``sync`` and read the events up to ``last_seq``."""
    await socket.send({"type": "sync", "since": since})
    events = []
    for _ in range(last_seq - since):
        message = await socket.receive()
        assert message["type"] == "event", message
        events.append(message["event"])
    return events


async def assert_nothing_more(socket: Socket) -> None:
    """The next reply is the one to a probe, so ``sync`` sent nothing else."""
    await socket.send({"type": "probe"})
    assert await socket.receive() == {"type": "error", "code": "unknown_message_type"}


# --- criterion 1: the missed events, in order, and the same state ---------------------------


@pytest.mark.parametrize("who", ["host", "member", "guest"])
async def test_client_at_120_receives_121_to_135_in_order_and_reaches_the_server_state(
    db_session: AppSession, api_app: FastAPI, who: str
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    await play(db_session, table, 135 - await log_size(db_session, table))
    token = {
        "host": user_token(table.host_user),
        "member": user_token(table.member_user),
        "guest": guest_token(table),
    }[who]
    async with connect(serve(api_app, db_session), table.path) as socket:
        began = time.perf_counter()
        welcome = await join(socket, token)
        events = await replayed(socket, 120, 135)
        elapsed = time.perf_counter() - began
        await assert_nothing_more(socket)
    assert [e["seq"] for e in events] == list(range(121, 136))
    held = [e.to_wire() for e in await read_events_since(db_session, table.game_id, 0, 120)]
    rebuilt = replay(initial_state(str(table.game_id)), [*held, *events])
    assert isinstance(rebuilt, ReplayOk)
    assert rebuilt.state.to_json_value() == welcome["state"]
    assert elapsed < 2


async def test_client_that_is_up_to_date_gets_no_reply(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    last_seq = await log_size(db_session, table)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await socket.send({"type": "sync", "since": last_seq})
        await assert_nothing_more(socket)


async def test_an_event_published_during_the_replay_arrives_after_it(
    db_session: AppSession, api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = await make_table(db_session)
    real = room.read_events_since
    live = {"type": "event", "event": {"seq": 99}}

    async def publish_while_reading(*args: Any) -> Any:
        events = await real(*args)
        rooms.hub.publish(f"game:{table.game_id}", live)
        await asyncio.sleep(0.05)  # let the broadcast run up to the held connection
        return events

    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        monkeypatch.setattr(room, "read_events_since", publish_while_reading)
        await socket.send({"type": "sync", "since": 0})
        received = [await socket.receive() for _ in range(4)]
    assert [m["event"]["seq"] for m in received] == [1, 2, 3, 99]


async def test_a_replay_longer_than_the_send_timeout_loses_no_broadcast(
    db_session: AppSession, api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = await make_table(db_session)
    real = room.read_events_since
    live = {"type": "event", "event": {"seq": 99}}

    async def slow_read(*args: Any) -> Any:
        events = await real(*args)
        rooms.hub.publish(f"game:{table.game_id}", live)
        await asyncio.sleep(0.5)
        return events

    timing = SocketTiming(ping_interval=60, heartbeat_timeout=0.3)
    async with connect(serve(api_app, db_session, timing), table.path) as socket:
        await join(socket, user_token(table.member_user))
        monkeypatch.setattr(room, "read_events_since", slow_read)
        monkeypatch.setattr(rooms, "SEND_TIMEOUT_SECONDS", 0.1)
        await socket.send({"type": "sync", "since": 0})
        received = [await socket.receive() for _ in range(4)]
        # Nor is the client taken for silent because nothing was read meanwhile.
        await assert_nothing_more(socket)
    assert [m["event"]["seq"] for m in received] == [1, 2, 3, 99]


# --- criterion 2: actions made offline are not applied twice --------------------------------


async def test_resending_a_stored_event_after_the_replay_returns_the_original_ack(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    since = await log_size(db_session, table)
    app = serve(api_app, db_session)
    event = envelope(table, "life_changed", {"seat": 2, "delta": -3})
    async with connect(app, table.path) as socket:
        await join(socket, user_token(table.member_user))
        first = await submit(socket, event)
    async with connect(app, table.path) as socket:
        await join(socket, user_token(table.member_user))
        [missed] = await replayed(socket, since, since + 1)
        again = await submit(socket, event)
    assert missed["event_id"] == event["event_id"]
    assert again == first
    assert await log_size(db_session, table) == since + 1


# --- criterion 3: more than 500 behind ------------------------------------------------------


async def test_500_behind_gets_events_and_501_behind_gets_a_snapshot(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    await play(db_session, table, 500)
    last_seq = await log_size(db_session, table)
    async with connect(serve(api_app, db_session), table.path) as socket:
        welcome = await join(socket, guest_token(table))
        events = await replayed(socket, last_seq - 500, last_seq)
        snapshot = await sync(socket, last_seq - 501)
        await assert_nothing_more(socket)
    assert [e["seq"] for e in events] == list(range(last_seq - 499, last_seq + 1))
    assert snapshot == welcome
    assert (snapshot["type"], snapshot["last_seq"]) == ("welcome", last_seq)


async def test_a_since_the_game_has_not_reached_gets_a_snapshot(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        welcome = await join(socket, user_token(table.member_user))
        assert await sync(socket, welcome["last_seq"] + 1) == welcome
        assert await sync(socket, 2**53 - 1) == welcome


# --- malformed ``since`` --------------------------------------------------------------------


@pytest.mark.parametrize("since", [None, -1, "3", True, False, [1], {"seq": 1}, 1.5, 1.0, 2**64])
async def test_malformed_since_is_an_error_and_the_socket_stays_open(
    db_session: AppSession, api_app: FastAPI, since: object
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        assert await sync(socket, since) == INVALID
        assert len(await replayed(socket, 0, 3)) == 3


async def test_sync_without_since_is_an_error(db_session: AppSession, api_app: FastAPI) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await socket.send({"type": "sync"})
        assert await socket.receive() == INVALID


# --- authorization ---------------------------------------------------------------------------


async def test_someone_who_is_not_in_the_game_cannot_join_to_sync(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await socket.send({"type": "auth", "token": user_token(table.outsider_user)})
        await socket.send({"type": "sync", "since": 0})
        with pytest.raises(ClosedError) as closed:
            await socket.receive()
    assert closed.value.code == 4403


async def test_a_player_who_lost_their_seat_since_joining_gets_no_events(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await log(db_session, table, "seat_left", {"seat": 1})  # a spectator from here on
        await db_session.commit()
        await socket.send({"type": "sync", "since": 0})
        with pytest.raises(ClosedError) as closed:
            await socket.receive()
    assert closed.value.code == 4403


async def test_expired_auth_refuses_sync_until_a_fresh_token(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session, PATIENT), table.path) as socket:
        await join(socket, expiring_token(table.member_user))
        assert await socket.receive() == {"type": "auth_expired"}
        assert await sync(socket, 0) == {"type": "error", "code": "auth_expired"}
        assert (await join(socket, user_token(table.member_user)))["type"] == "welcome"
        assert len(await replayed(socket, 0, 3)) == 3
