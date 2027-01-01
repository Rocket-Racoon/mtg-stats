"""S-6.3.3 "Submit, validate and acknowledge events": one test per criterion and variant."""

import asyncio
import math
import time
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI

from app.core.db import AppSession
from app.core.websocket import SocketTiming
from app.games import repository
from app.games.core import EVENT_TYPES, Actor
from app.games.core.handlers import HANDLERS
from app.games.services import Appended, append_event, read_events_since, room
from tests.games_support import submission
from tests.test_game_room_acceptance import (
    Table,
    guest_token,
    join,
    log,
    make_table,
    serve,
    user_token,
)
from tests.ws_support import PATIENT, Socket, connect

# The test database is never migrated: build the real tables in the rolled-back transaction.
pytestmark = pytest.mark.usefixtures("app_schema")

NOISE = ("ping", "presence")
RECHECK = SocketTiming(auth_timeout=5, ping_interval=0.1, heartbeat_timeout=30, reauth_grace=1)


def envelope(table: Table, type_: str, payload: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {**submission(table.game_id, type_, payload), **extra}


async def submit(socket: Socket, event: Any) -> dict[str, Any]:
    """Send ``submit`` and return the ``ack`` or ``reject``, skipping room broadcasts."""
    await socket.send({"type": "submit", "event": event})
    return await socket.receive(skip=(*NOISE, "event"))


async def next_event(socket: Socket) -> dict[str, Any]:
    message = await socket.receive(skip=(*NOISE, "ack"))
    assert message["type"] == "event", message
    stored: dict[str, Any] = message["event"]
    return stored


async def start(session: AppSession, table: Table, *, trust_mode: str = "casual") -> None:
    """Seat the host as seat 3 and start the game with seat 1 to play."""
    if trust_mode != "casual":
        await log(session, table, "settings_changed", {"trust_mode": trust_mode})
    payload = {"seat": 3, "player_id": str(table.host_id), "name": "Host"}
    await log(session, table, "seat_joined", payload)
    await log(
        session, table, "game_started", {"first_seat": 1, "started_at": "2026-11-21T12:00:00.000Z"}
    )
    await session.commit()


async def log_size(session: AppSession, table: Table) -> int:
    return len(await read_events_since(session, table.game_id, 0))


# --- criterion 1: accepted, stored, acknowledged and broadcast ------------------------------


async def test_life_change_is_acked_stored_and_broadcast_to_the_whole_room(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    app = serve(api_app, db_session)
    async with connect(app, table.path) as sender, connect(app, table.path) as other:
        await join(sender, guest_token(table))  # seat 2
        await join(other, user_token(table.member_user))
        event = envelope(table, "life_changed", {"seat": 2, "delta": -3})
        before = await log_size(db_session, table)
        await sender.send({"type": "submit", "event": event})
        replies = [await sender.receive(), await sender.receive()]
        broadcast = await next_event(other)
    ack = next(r for r in replies if r["type"] == "ack")
    assert ack == {"type": "ack", "event_id": event["event_id"], "seq": before + 1}
    assert next(r for r in replies if r["type"] == "event")["event"] == broadcast
    assert (broadcast["seq"], broadcast["event_id"]) == (before + 1, event["event_id"])
    assert broadcast["actor"] == {"kind": "player", "player_id": str(table.guest_id)}
    assert await log_size(db_session, table) == before + 1
    game = await repository.get_game(db_session, table.game_id)
    assert game is not None
    assert next(s["life"] for s in game.state["seats"] if s["seat"] == 2) == 37


async def test_server_side_p95_from_submit_to_ack_is_within_100_ms(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    durations = []
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        for i in range(100):
            event = envelope(table, "life_changed", {"seat": 2, "delta": 1 if i % 2 else -1})
            began = time.perf_counter()
            reply = await submit(socket, event)
            durations.append(time.perf_counter() - began)
            assert reply["type"] == "ack", reply
    p95 = sorted(durations)[math.ceil(0.95 * len(durations)) - 1]
    assert p95 <= 0.1, f"p95 {p95 * 1000:.1f} ms"


# --- criteria 2 to 4: trust modes and roles (the full table is a unit test) -----------------


@pytest.mark.parametrize(
    ("trust_mode", "who", "type_", "payload", "outcome"),
    [
        ("casual", "member", "life_changed", {"seat": 2, "delta": -1}, "ack"),
        ("casual", "member", "player_conceded", {"seat": 2}, "ack"),
        ("strict", "member", "life_changed", {"seat": 1, "delta": -1}, "ack"),
        ("strict", "member", "life_changed", {"seat": 2, "delta": -1}, "forbidden"),
        ("strict", "member", "life_changed", {"seat": 2, "delta": -1, "source_seat": 1}, "ack"),
        (
            "strict",
            "member",
            "commander_damage",
            {"source_seat": 1, "target_seat": 2, "commander": 0, "amount": 2},
            "ack",
        ),
        ("strict", "guest", "player_conceded", {"seat": 1}, "forbidden"),
        ("strict", "host", "life_changed", {"seat": 2, "delta": -1}, "ack"),
        ("casual", "member", "turn_passed", {}, "ack"),
        ("casual", "guest", "turn_passed", {}, "forbidden"),
        ("casual", "host", "turn_passed", {}, "ack"),
        ("casual", "member", "game_abandoned", {}, "forbidden"),
        ("casual", "member", "seat_moved", {"from": 1, "to": 2, "correction": True}, "forbidden"),
        ("casual", "host", "seat_moved", {"from": 1, "to": 2, "correction": True}, "ack"),
        ("casual", "host", "event_reverted", {"target_seq": 2}, "not_revertible"),
        ("casual", "host", "seat_left", {"seat": 1}, "invalid_phase"),  # lobby only
    ],
)
async def test_who_may_submit_what(
    db_session: AppSession,
    api_app: FastAPI,
    *,
    trust_mode: str,
    who: str,
    type_: str,
    payload: dict[str, Any],
    outcome: str,
) -> None:
    table = await make_table(db_session)
    await start(db_session, table, trust_mode=trust_mode)
    token = {
        "host": user_token(table.host_user),
        "member": user_token(table.member_user),
        "guest": guest_token(table),
    }[who]
    before = await log_size(db_session, table)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, token)
        reply = await submit(socket, envelope(table, type_, payload))
    assert reply.get("code", reply["type"]) == outcome, reply
    assert await log_size(db_session, table) == before + (outcome == "ack")


async def test_permission_is_checked_against_the_state_at_submit_time(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    app = serve(api_app, db_session)
    async with connect(app, table.path) as socket:
        await join(socket, user_token(table.member_user))
        await log(db_session, table, "seat_left", {"seat": 1})  # removed after ``auth``
        await db_session.commit()
        reply = await submit(socket, envelope(table, "life_changed", {"seat": 2, "delta": -1}))
    assert (reply["type"], reply["code"]) == ("reject", "forbidden")


# --- decision R22: types without a reducer handler -------------------------------------------


@pytest.mark.parametrize("type_", sorted(set(EVENT_TYPES) - set(HANDLERS)))
async def test_a_type_without_a_handler_is_rejected_and_not_stored(
    db_session: AppSession, api_app: FastAPI, type_: str
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    before = await log_size(db_session, table)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.host_user))
        reply = await submit(socket, envelope(table, type_, {"anything": "goes"}))
    assert (reply["type"], reply["code"]) == ("reject", "forbidden")
    assert await log_size(db_session, table) == before


async def test_a_type_is_accepted_once_it_has_a_handler(
    db_session: AppSession, api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    monkeypatch.setitem(cast("dict[str, Any]", HANDLERS), "value_set", HANDLERS["life_changed"])
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.host_user))
        value = {"seat": 2, "field": "life", "value": 10}
        reply = await submit(socket, envelope(table, "value_set", value))
    assert reply["type"] == "ack", reply


# --- criterion 5: refused by the reducer ----------------------------------------------------


async def test_reducer_refusal_is_rejected_and_neither_stored_nor_broadcast(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    app = serve(api_app, db_session)
    before = await log_size(db_session, table)
    async with connect(app, table.path) as sender, connect(app, table.path) as other:
        await join(sender, user_token(table.member_user))
        await join(other, guest_token(table))
        bad = envelope(table, "life_changed", {"seat": 7, "delta": -1})
        reply = await submit(sender, bad)
        good = envelope(table, "life_changed", {"seat": 2, "delta": -1})
        await submit(sender, good)
        first_seen = await next_event(other)
    assert reply == {"type": "reject", "event_id": bad["event_id"], "code": "unknown_seat"}
    assert first_seen["event_id"] == good["event_id"]
    assert await log_size(db_session, table) == before + 1


@pytest.mark.parametrize("event", [None, "text", [1]])
async def test_submit_without_an_envelope_is_rejected(
    db_session: AppSession, api_app: FastAPI, event: object
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        reply = await submit(socket, event)
    assert reply == {"type": "reject", "event_id": None, "code": "invalid_event"}


async def test_client_sends_only_id_type_and_payload(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    event = {"event_id": str(uuid4()), "type": "life_changed", "payload": {"seat": 2, "delta": -1}}
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await socket.send({"type": "submit", "event": event})
        stored = await next_event(socket)
        again = await submit(socket, event)
    assert (stored["game_id"], stored["v"], stored["on_behalf_of_seat"]) == (
        str(table.game_id),
        1,
        None,
    )
    assert again == {"type": "ack", "event_id": event["event_id"], "seq": stored["seq"]}


async def test_server_overwrites_started_at_with_its_own_time(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    event = envelope(
        table, "game_started", {"first_seat": 1, "started_at": "1999-01-01T00:00:00.000Z"}
    )
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.host_user))
        await socket.send({"type": "submit", "event": event})
        broadcast = await next_event(socket)
        again = await submit(socket, event)
    assert broadcast["payload"] == {"first_seat": 1, "started_at": broadcast["ts"]}
    (stored,) = await read_events_since(db_session, table.game_id, broadcast["seq"] - 1)
    assert stored.payload == broadcast["payload"]
    game = await repository.get_game(db_session, table.game_id)
    assert game is not None
    assert game.state["started_at"] == broadcast["ts"]
    assert again == {"type": "ack", "event_id": event["event_id"], "seq": broadcast["seq"]}
    resent = await append_event(
        db_session,
        table.game_id,
        event,
        actor=Actor(kind="player", player_id=str(table.host_id)),
    )
    assert isinstance(resent, Appended)
    assert resent.duplicate
    assert not resent.body_differs


# --- criterion 6: resent event --------------------------------------------------------------


async def test_resent_event_gets_the_original_ack_and_is_not_broadcast_again(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    app = serve(api_app, db_session)
    before = await log_size(db_session, table)
    async with connect(app, table.path) as sender, connect(app, table.path) as other:
        await join(sender, user_token(table.member_user))
        await join(other, guest_token(table))
        event = envelope(table, "life_changed", {"seat": 2, "delta": -1})
        first = await submit(sender, event)
        again = await submit(sender, event)
        marker = envelope(table, "life_changed", {"seat": 2, "delta": -1})
        await submit(sender, marker)
        seen = [(await next_event(other))["event_id"] for _ in range(2)]
    assert first == again
    assert first["type"] == "ack"
    assert seen == [event["event_id"], marker["event_id"]]
    assert await log_size(db_session, table) == before + 2


# --- criterion 7: closed games --------------------------------------------------------------


@pytest.mark.parametrize("phase", ["finished", "abandoned"])
@pytest.mark.parametrize("type_", ["life_changed", "settings_changed", "turn_passed"])
async def test_closed_game_rejects_with_game_closed(
    db_session: AppSession, api_app: FastAPI, phase: str, type_: str
) -> None:
    table = await make_table(db_session)
    await start(db_session, table)
    game = await repository.lock_game(db_session, table.game_id)
    assert game is not None
    game.state = {**game.state, "phase": phase}  # no reducer closes a game yet (S-6.7)
    await db_session.commit()
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.host_user))
        reply = await submit(socket, envelope(table, type_, {"seat": 1, "delta": -1}))
    assert (reply["type"], reply["code"]) == ("reject", "game_closed")


# --- follow-ups of the S-6.3.2 review -------------------------------------------------------


@pytest.mark.parametrize("who", ["member", "guest"])
async def test_a_removed_seat_is_closed_with_4403_on_the_next_heartbeat(
    db_session: AppSession, api_app: FastAPI, who: str
) -> None:
    table = await make_table(db_session)
    token = user_token(table.member_user) if who == "member" else guest_token(table)
    async with connect(serve(api_app, db_session, RECHECK), table.path) as socket:
        await join(socket, token)
        await log(db_session, table, "seat_left", {"seat": 1 if who == "member" else 2})
        await db_session.commit()
        assert await socket.close_code() == 4403


async def test_event_committed_between_welcome_and_join_is_not_missed(
    db_session: AppSession, api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = await make_table(db_session)
    real = room.get_snapshot
    late = envelope(table, "settings_changed", {"starting_life": 30})

    async def snapshot_then_event(session: AppSession, game_id: UUID) -> Any:
        before = await real(session, game_id)
        monkeypatch.setattr(room, "get_snapshot", real)
        await log(session, table, late["type"], late["payload"])
        await session.commit()
        return before

    monkeypatch.setattr(room, "get_snapshot", snapshot_then_event)
    async with connect(serve(api_app, db_session), table.path) as socket:
        welcome = await join(socket, user_token(table.member_user))
        missed = await next_event(socket)
    assert (welcome["last_seq"], missed["seq"]) == (3, 4)


async def test_event_committed_during_reauth_follows_the_new_welcome(
    db_session: AppSession, api_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = await make_table(db_session)
    real = room.get_snapshot
    token = user_token(table.member_user)

    async def snapshot_then_event(session: AppSession, game_id: UUID) -> Any:
        before = await real(session, game_id)
        monkeypatch.setattr(room, "get_snapshot", real)
        await log(session, table, "settings_changed", {"starting_life": 30})
        await session.commit()
        return before

    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, token)
        monkeypatch.setattr(room, "get_snapshot", snapshot_then_event)
        welcome = await join(socket, token)
        missed = await next_event(socket)
    assert (welcome["type"], welcome["last_seq"], missed["seq"]) == ("welcome", 3, 4)


async def test_reauth_with_a_new_role_or_seat_broadcasts_presence(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    token = user_token(table.host_user)  # host without a seat
    async with connect(serve(api_app, db_session, PATIENT), table.path) as socket:
        await join(socket, token)
        await socket.receive(skip=())  # presence of the join
        payload = {"seat": 4, "player_id": str(table.host_id), "name": str(uuid4())}
        await log(db_session, table, "seat_joined", payload)
        await db_session.commit()
        await socket.send({"type": "auth", "token": token})
        assert (await socket.receive(skip=()))["type"] == "welcome"
        async with asyncio.timeout(2):
            presence = await socket.receive(skip=())
    assert presence["type"] == "presence"
    assert [p["seat"] for p in presence["connected"]] == [4]
