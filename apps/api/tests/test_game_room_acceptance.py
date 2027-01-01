"""S-6.3.2 "Authenticated WebSocket game room": one test per acceptance criterion and variant."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.core.auth import issue_guest_token, issue_token
from app.core.db import AppSession
from app.core.websocket import SocketTiming
from app.games import repository
from app.games.core import Actor
from app.games.services import append_event
from tests.factories import (
    GameFactory,
    GuestPlayerFactory,
    PlayerFactory,
    PlaygroupFactory,
    UserFactory,
    create,
)
from tests.games_support import submission
from tests.playgroup_support import join as join_playgroup
from tests.playgroup_support import make_user
from tests.ws_support import FAST, PATIENT, Socket, connect, use_test_sockets

# The test database is never migrated: build the real tables in the rolled-back transaction.
pytestmark = pytest.mark.usefixtures("app_schema")

SETTINGS = {
    "starting_life": 40,
    "commander_damage_threshold": 21,
    "poison_threshold": 10,
    "trust_mode": "casual",
}


class Table:
    """A game whose host has no seat, with a member in seat 1 and a guest in seat 2."""

    def __init__(self) -> None:
        self.game_id: UUID
        self.host_user: UUID
        self.host_id: UUID
        self.member_user: UUID
        self.member_id: UUID
        self.guest_id: UUID
        self.outsider_user: UUID

    @property
    def path(self) -> str:
        return f"/ws/games/{self.game_id}"


async def _player(session: AppSession) -> tuple[UUID, UUID]:
    user = await create(session, UserFactory)
    player = await create(session, PlayerFactory, user_id=user.id)
    return user.id, player.id


async def make_table(session: AppSession) -> Table:
    table = Table()
    group = await create(session, PlaygroupFactory)
    table.host_user, table.host_id = await _player(session)
    table.member_user, table.member_id = await _player(session)
    table.outsider_user, _ = await _player(session)
    table.guest_id = (await create(session, GuestPlayerFactory)).id
    game = await create(session, GameFactory, playgroup_id=group.id, host_player_id=table.host_id)
    table.game_id = game.id
    await log(session, table, "game_created", {"settings": SETTINGS})
    for seat, player_id in ((1, table.member_id), (2, table.guest_id)):
        payload = {"seat": seat, "player_id": str(player_id), "name": f"Seat {seat}"}
        await log(session, table, "seat_joined", payload)
    await session.commit()
    return table


async def log(
    session: AppSession,
    table: Table,
    type_: str,
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
) -> None:
    result = await append_event(
        session,
        table.game_id,
        submission(table.game_id, type_, payload),
        actor=Actor(kind="player", player_id=str(table.host_id)),
        now=now,
    )
    assert hasattr(result, "event"), result


async def abandon_25_hours_ago(session: AppSession, table: Table) -> None:
    """Log ``game_abandoned`` and close the snapshot.

    The reducer does not move the phase for this event yet (S-6.2.8), so the test sets it.
    """
    long_ago = datetime.now(UTC) - timedelta(hours=25)
    await log(session, table, "game_abandoned", {"reason": "host"}, now=long_ago)
    game = await repository.lock_game(session, table.game_id)
    assert game is not None
    game.state = {**game.state, "phase": "abandoned"}
    await session.commit()


def user_token(user_id: UUID, *, now: datetime | None = None) -> str:
    return issue_token(user_id, "access", now=now).token


def expiring_token(user_id: UUID, seconds: float = 2) -> str:
    """An access token with a little under ``seconds`` left."""
    return user_token(user_id, now=datetime.now(UTC) - timedelta(minutes=15, seconds=-seconds))


def guest_token(table: Table) -> str:
    return issue_guest_token(table.guest_id, table.game_id).token


def serve(api_app: FastAPI, session: AppSession, timing: SocketTiming = PATIENT) -> FastAPI:
    use_test_sockets(api_app, session, timing)
    return api_app


async def join(socket: Socket, token: str) -> dict[str, Any]:
    await socket.send({"type": "auth", "token": token})
    return await socket.receive()


async def close_code_for(app: FastAPI, path: str, token: str) -> int:
    async with connect(app, path) as socket:
        await socket.send({"type": "auth", "token": token})
        return await socket.close_code()


# --- criterion 1: welcome ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "role", "seat"),
    [("host", "host", None), ("member", "player", 1), ("guest", "player", 2)],
)
async def test_auth_is_answered_by_welcome_with_role_seat_state_and_last_seq(
    db_session: AppSession, api_app: FastAPI, who: str, role: str, seat: int | None
) -> None:
    table = await make_table(db_session)
    token = {
        "host": user_token(table.host_user),
        "member": user_token(table.member_user),
        "guest": guest_token(table),
    }[who]
    async with connect(serve(api_app, db_session), table.path) as socket:
        welcome = await join(socket, token)
    assert welcome["type"] == "welcome"
    assert (welcome["role"], welcome["seat"], welcome["last_seq"]) == (role, seat, 3)
    assert welcome["state"]["game_id"] == str(table.game_id)
    assert welcome["state"]["last_seq"] == 3
    assert [s["seat"] for s in welcome["state"]["seats"]] == [1, 2]


async def test_seated_host_is_host_and_has_their_seat(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    payload = {"seat": 3, "player_id": str(table.host_id), "name": "Host"}
    await log(db_session, table, "seat_joined", payload)
    await db_session.commit()
    async with connect(serve(api_app, db_session), table.path) as socket:
        welcome = await join(socket, user_token(table.host_user))
    assert (welcome["role"], welcome["seat"]) == ("host", 3)


async def test_creator_of_a_game_made_through_the_api_joins_as_host(
    db_session: AppSession, api_app: FastAPI, client: httpx.AsyncClient
) -> None:
    group_id = (await create(db_session, PlaygroupFactory)).id
    user_id, player_id, headers = await make_user(db_session)
    await join_playgroup(db_session, group_id, player_id)
    created = await client.post(f"/api/v1/playgroups/{group_id}/games", headers=headers)
    assert created.status_code == 201
    path = f"/ws/games/{created.json()['id']}"
    async with connect(serve(api_app, db_session), path) as socket:
        welcome = await join(socket, user_token(user_id))
    assert (welcome["role"], welcome["seat"], welcome["last_seq"]) == ("host", 1, 2)


# --- criterion 2: close codes --------------------------------------------------------------


async def test_no_auth_message_in_time_closes_4401(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session, FAST), table.path) as socket:
        assert await socket.close_code() == 4401


@pytest.mark.parametrize(
    "first",
    [
        '{"type": "auth", "token": "not-a-jwt"}',
        '{"type": "auth"}',
        '{"type": "auth", "token": 5}',
        '{"type": "sync", "since": 0}',
        "not json",
        "[]",
    ],
)
async def test_invalid_first_message_closes_4401(
    db_session: AppSession, api_app: FastAPI, first: str
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await socket.send_text(first)
        assert await socket.close_code() == 4401


@pytest.mark.parametrize("kind", ["expired", "refresh"])
async def test_expired_or_refresh_token_closes_4401(
    db_session: AppSession, api_app: FastAPI, kind: str
) -> None:
    table = await make_table(db_session)
    token = (
        user_token(table.member_user, now=datetime.now(UTC) - timedelta(hours=1))
        if kind == "expired"
        else issue_token(table.member_user, "refresh").token
    )
    assert await close_code_for(serve(api_app, db_session), table.path, token) == 4401


async def test_valid_user_who_is_not_in_the_game_closes_4403(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    app = serve(api_app, db_session)
    assert await close_code_for(app, table.path, user_token(table.outsider_user)) == 4403
    assert await close_code_for(app, table.path, user_token(uuid4())) == 4403


async def test_user_whose_seat_was_left_closes_4403(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await log(db_session, table, "seat_left", {"seat": 1})
    await db_session.commit()
    app = serve(api_app, db_session)
    assert await close_code_for(app, table.path, user_token(table.member_user)) == 4403


@pytest.mark.parametrize("game", [str(uuid4()), "not-a-game-id"])
async def test_unknown_game_closes_4404(
    db_session: AppSession, api_app: FastAPI, game: str
) -> None:
    table = await make_table(db_session)
    app = serve(api_app, db_session)
    path = f"/ws/games/{game}"
    assert await close_code_for(app, path, user_token(table.member_user)) == 4404
    assert await close_code_for(app, path, "not-a-jwt") == 4401


# --- criterion 3: guest scope --------------------------------------------------------------


async def test_guest_token_of_game_a_on_game_b_closes_4403(
    db_session: AppSession, api_app: FastAPI
) -> None:
    """The WebSocket rejection S-2.3.2 could not test."""
    table = await make_table(db_session)
    other = await make_table(db_session)
    payload = {"seat": 3, "player_id": str(table.guest_id), "name": "Same guest"}
    await log(db_session, other, "seat_joined", payload)
    await db_session.commit()
    app = serve(api_app, db_session)
    assert await close_code_for(app, other.path, guest_token(table)) == 4403


async def test_guest_who_is_not_seated_closes_4403(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await log(db_session, table, "seat_left", {"seat": 2})
    await db_session.commit()
    app = serve(api_app, db_session)
    assert await close_code_for(app, table.path, guest_token(table)) == 4403


async def test_guest_token_of_a_game_ended_over_24_hours_ago_closes_4401(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    await abandon_25_hours_ago(db_session, table)
    app = serve(api_app, db_session)
    assert await close_code_for(app, table.path, guest_token(table)) == 4401


# --- criterion 4: expiry during the game ---------------------------------------------------


async def test_expiry_sends_auth_expired_refuses_events_and_closes_4401(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, expiring_token(table.member_user))
        assert await socket.receive() == {"type": "auth_expired"}
        await socket.send({"type": "submit"})
        assert await socket.receive() == {"type": "error", "code": "auth_expired"}
        assert await socket.close_code() == 4401


async def test_fresh_token_after_auth_expired_keeps_the_socket_open(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, expiring_token(table.member_user))
        assert await socket.receive() == {"type": "auth_expired"}
        welcome = await join(socket, user_token(table.member_user))
        assert welcome["type"] == "welcome"
        await asyncio.sleep(PATIENT.reauth_grace + 0.2)
        await socket.send({"type": "anything"})
        assert await socket.receive() == {"type": "error", "code": "unknown_message_type"}


@pytest.mark.parametrize(("who", "code"), [("host", 4403), ("outsider", 4403), ("bad", 4401)])
async def test_re_auth_cannot_change_who_is_connected(
    db_session: AppSession, api_app: FastAPI, who: str, code: int
) -> None:
    table = await make_table(db_session)
    token = {
        "host": user_token(table.host_user),
        "outsider": user_token(table.outsider_user),
        "bad": "not-a-jwt",
    }[who]
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await socket.send({"type": "auth", "token": token})
        assert await socket.close_code() == code


async def test_guest_access_that_ends_during_the_connection_expires_it(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    timing = SocketTiming(ping_interval=0.1, heartbeat_timeout=30, reauth_grace=0.3)
    async with connect(serve(api_app, db_session, timing), table.path) as socket:
        await join(socket, guest_token(table))
        await abandon_25_hours_ago(db_session, table)
        assert await socket.receive() == {"type": "auth_expired"}
        assert await socket.close_code() == 4401


# --- criterion 5: heartbeat and presence ---------------------------------------------------


def test_production_timers() -> None:
    assert SocketTiming() == SocketTiming(
        auth_timeout=5, ping_interval=15, heartbeat_timeout=30, reauth_grace=30
    )


async def test_client_that_answers_pings_stays_connected(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session, FAST), table.path) as socket:
        await join(socket, user_token(table.member_user))
        for _ in range(6):  # well past the heartbeat timeout
            assert await socket.receive(skip=("presence",)) == {"type": "ping"}
            await socket.send({"type": "pong"})


async def test_silent_client_is_closed_and_presence_is_updated(
    db_session: AppSession, api_app: FastAPI
) -> None:
    table = await make_table(db_session)
    app = serve(api_app, db_session, FAST)
    host = {"player_id": str(table.host_id), "role": "host", "seat": None}
    member = {"player_id": str(table.member_id), "role": "player", "seat": 1}
    async with connect(app, table.path) as watcher:
        await join(watcher, user_token(table.host_user))
        async with connect(app, table.path) as silent:
            await join(silent, user_token(table.member_user))
            seen: list[list[dict[str, Any]]] = []

            async def answer_until_alone() -> None:
                while not (len(seen) > 1 and seen[-1] == [host]):
                    message = await watcher.receive(skip=())
                    if message["type"] == "ping":
                        await watcher.send({"type": "pong"})
                    else:
                        seen.append(message["connected"])

            _, code = await asyncio.gather(answer_until_alone(), silent.close_code())
    assert code == 1001
    assert sorted(seen[-2], key=lambda e: e["role"]) == [host, member]


async def test_disconnect_updates_presence(db_session: AppSession, api_app: FastAPI) -> None:
    table = await make_table(db_session)
    app = serve(api_app, db_session)
    async with connect(app, table.path) as watcher:
        await join(watcher, user_token(table.host_user))
        assert len((await watcher.receive(skip=()))["connected"]) == 1
        async with connect(app, table.path) as other:
            await join(other, user_token(table.member_user))
            assert len((await watcher.receive(skip=()))["connected"]) == 2
        assert len((await watcher.receive(skip=()))["connected"]) == 1


# --- transport limits ----------------------------------------------------------------------


async def test_oversized_message_closes_1009(db_session: AppSession, api_app: FastAPI) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await socket.send_text("x" * (64 * 1024 + 1))
        assert await socket.close_code() == 1009


async def test_binary_message_closes_1003(db_session: AppSession, api_app: FastAPI) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await socket.send_bytes(b"{}")
        assert await socket.close_code() == 1003


@pytest.mark.parametrize("text", ["{", '{"type": "x", "n": 1.5}', '{"no": "type"}'])
async def test_unreadable_message_after_auth_is_answered_with_an_error(
    db_session: AppSession, api_app: FastAPI, text: str
) -> None:
    table = await make_table(db_session)
    async with connect(serve(api_app, db_session), table.path) as socket:
        await join(socket, user_token(table.member_user))
        await socket.send_text(text)
        assert await socket.receive() == {"type": "error", "code": "invalid_message"}
