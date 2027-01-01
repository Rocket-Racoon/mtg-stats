"""Acceptance tests of S-6.2.6 "Start the game" (API part).

The lobby is filled the way clients do it: ``POST .../games`` and ``POST /games/join``. The start
dialog, its warnings list and the disabled button are the web and mobile tasks.
"""

import secrets
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.core.db import AppSession
from app.decks.models import DeckVersion
from app.games import repository
from app.games import services as games_services
from app.games.models import Game
from tests.factories import DeckFactory, DeckVersionFactory, create
from tests.playgroup_support import make_user
from tests.test_games_join_acceptance import Table, bearer, fill, make_table
from tests.ws_support import PATIENT, Socket, connect, use_test_sockets

pytestmark = pytest.mark.usefixtures("app_schema")

PLACEHOLDER = "2000-01-01T00:00:00.000Z"


def token_of(table: Table) -> str:
    return table.host_headers["Authorization"].removeprefix("Bearer ")


def event(table: Table, type_: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"event_id": str(uuid4()), "type": type_, "payload": payload}


def start_event(table: Table, **payload: Any) -> dict[str, Any]:
    return event(table, "game_started", {"started_at": PLACEHOLDER, **payload})


async def enter(socket: Socket, token: str) -> dict[str, Any]:
    await socket.send({"type": "auth", "token": token})
    welcome = await socket.receive()
    assert welcome["type"] == "welcome", welcome
    return welcome


async def reply(socket: Socket, submission: dict[str, Any]) -> dict[str, Any]:
    await socket.send({"type": "submit", "event": submission})
    return await socket.receive(skip=("ping", "presence", "event"))


async def broadcast(socket: Socket) -> dict[str, Any]:
    message = await socket.receive(skip=("ping", "presence", "ack"))
    assert message["type"] == "event", message
    stored: dict[str, Any] = message["event"]
    return stored


async def game_of(session: AppSession, table: Table) -> Game:
    game = await repository.get_game(session, table.game_id)
    assert game is not None
    return game


async def lobby(
    session: AppSession, client: httpx.AsyncClient, app: FastAPI, guests: int
) -> tuple[Table, list[str]]:
    table = await make_table(session, client)
    tokens = await fill(client, table, guests)
    use_test_sockets(app, session, PATIENT)
    return table, tokens


async def test_host_starts_with_a_chosen_first_player_and_every_device_gets_it(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table, (guest,) = await lobby(db_session, client, api_app, 1)
    path = f"/ws/games/{table.game_id}"
    async with connect(api_app, path) as host, connect(api_app, path) as other:
        await enter(host, token_of(table))
        await enter(other, guest)
        await host.send({"type": "submit", "event": start_event(table, first_seat=2)})
        seen_by_host, seen_by_guest = await broadcast(host), await broadcast(other)

    assert seen_by_host == seen_by_guest
    assert (seen_by_host["type"], seen_by_host["payload"]["first_seat"]) == ("game_started", 2)
    assert seen_by_host["payload"]["started_at"] == seen_by_host["ts"]
    game = await game_of(db_session, table)
    assert (game.status, game.state["active_seat"]) == ("active", 2)


async def test_random_first_player_is_drawn_by_the_server_and_shown_to_everyone(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, (guest, _) = await lobby(db_session, client, api_app, 2)
    offered: list[list[int]] = []

    def last(seats: list[int]) -> int:
        offered.append(list(seats))
        return seats[-1]

    monkeypatch.setattr(secrets, "choice", last)
    path = f"/ws/games/{table.game_id}"
    # The client's placeholder seat is replaced; optimistic clients need one to apply the event.
    submission = start_event(table, first_seat=1, random_first_seat=True)
    async with connect(api_app, path) as host, connect(api_app, path) as other:
        await enter(host, token_of(table))
        await enter(other, guest)
        await host.send({"type": "submit", "event": submission})
        seen_by_host, seen_by_guest = await broadcast(host), await broadcast(other)
        resent = await reply(host, submission)

    assert offered == [[1, 2, 3]]  # a resend does not draw again
    assert seen_by_host == seen_by_guest
    assert seen_by_host["payload"]["first_seat"] == 3
    assert resent == {"type": "ack", "event_id": submission["event_id"], "seq": seen_by_host["seq"]}
    stored = await games_services.get_event(db_session, table.game_id, UUID(submission["event_id"]))
    assert stored is not None
    assert stored.payload == seen_by_host["payload"]
    game = await game_of(db_session, table)
    assert (game.state["first_seat"], game.state["active_seat"]) == (3, 3)


async def test_random_first_player_needs_no_first_seat(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table, _ = await lobby(db_session, client, api_app, 1)
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        answer = await reply(host, start_event(table, random_first_seat=True))

    assert answer["type"] == "ack"
    assert (await game_of(db_session, table)).state["first_seat"] in (1, 2)


@pytest.mark.parametrize("payload", [{"first_seat": 1}, {"random_first_seat": True}])
async def test_a_lobby_with_one_seat_cannot_start(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    payload: dict[str, Any],
) -> None:
    table, _ = await lobby(db_session, client, api_app, 0)
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        answer = await reply(host, start_event(table, **payload))

    assert (answer["type"], answer["code"]) == ("reject", "not_enough_players")
    assert (await game_of(db_session, table)).status == "lobby"


async def test_a_non_host_cannot_start(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table, (guest,) = await lobby(db_session, client, api_app, 1)
    async with connect(api_app, f"/ws/games/{table.game_id}") as other:
        await enter(other, guest)
        answer = await reply(other, start_event(table, first_seat=1))

    assert (answer["type"], answer["code"]) == ("reject", "forbidden")
    assert (await game_of(db_session, table)).status == "lobby"


async def test_a_host_without_a_seat_starts_a_table_of_joined_players_with_no_decks(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client, take_seat=False)
    _, _, headers = await make_user(db_session)  # a signed-in non-member
    joined = await client.post("/api/v1/games/join", json={"code": table.code}, headers=headers)
    assert joined.status_code == 200, joined.text
    await fill(client, table, 1)
    use_test_sockets(api_app, db_session, PATIENT)
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        answer = await reply(host, start_event(table, first_seat=1))

    assert answer["type"] == "ack"
    state = (await game_of(db_session, table)).state
    assert [seat["deck_version_id"] for seat in state["seats"]] == [None, None]
    rejoined = await client.post(
        "/api/v1/games/join",
        json={"code": table.code},
        headers=bearer(headers["Authorization"].removeprefix("Bearer ")),
    )
    assert (rejoined.json()["status"], rejoined.json()["already_seated"]) == ("active", True)


async def test_the_settings_columns_hold_the_played_values_and_cannot_change_after_the_start(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table, _ = await lobby(db_session, client, api_app, 1)
    chosen = {
        "starting_life": 30,
        "commander_damage_threshold": 15,
        "poison_threshold": 12,
        "trust_mode": "strict",
    }
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        assert (await reply(host, event(table, "settings_changed", chosen)))["type"] == "ack"
        assert (await reply(host, start_event(table, first_seat=1)))["type"] == "ack"
        late = await reply(host, event(table, "settings_changed", {"starting_life": 99}))
        undo = await reply(host, event(table, "event_reverted", {"target_seq": 4}))

    assert (late["type"], late["code"]) == ("reject", "invalid_phase")
    assert undo["type"] == "reject"
    game = await game_of(db_session, table)
    assert {name: getattr(game, name) for name in chosen} == chosen


async def test_starting_marks_the_deck_version_of_each_seat_as_used(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table, _ = await lobby(db_session, client, api_app, 1)
    user_id, _, _ = await make_user(db_session)
    deck = await create(db_session, DeckFactory, owner_id=user_id)
    played = await create(db_session, DeckVersionFactory, deck_id=deck.id)
    other = await create(db_session, DeckVersionFactory, deck_id=deck.id)
    # ``deck_assigned`` is not accepted over the socket until S-6.2.4.
    assigned = await games_services.append_event(
        db_session,
        table.game_id,
        {
            **event(
                table,
                "deck_assigned",
                {
                    "seat": 1,
                    "deck_version_id": str(played.id),
                    "commanders": [{"card_id": None, "name": "Atraxa"}],
                },
            ),
            "game_id": str(table.game_id),
            "on_behalf_of_seat": None,
            "v": 1,
        },
        actor=games_services.Actor(kind="system", player_id=None),
    )
    assert isinstance(assigned, games_services.Appended), assigned
    await db_session.commit()

    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        assert (await reply(host, start_event(table, first_seat=1)))["type"] == "ack"

    flags = {}
    for version in (played, other):
        row = await db_session.get(DeckVersion, version.id, populate_existing=True)
        assert row is not None
        flags[version.id] = row.used_in_game
    assert flags == {played.id: True, other.id: False}
