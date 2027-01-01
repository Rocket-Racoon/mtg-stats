"""Acceptance tests of S-6.2.2 "Join a game by short code" (API part).

The guest token's lifetime (24 h after the game closes, 7-day cap) is S-2.3.2's rule and is
tested in ``test_games_guest_access.py``. Spectating itself is S-6.8.1.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.core.auth import decode_guest_token
from app.core.db import AppSession
from app.games import repository
from app.games import services as games_services
from app.games.models import Game, GameSeat
from app.games.services.create import SHORT_CODE_ALPHABET
from app.identity import services as identity_services
from app.playgroups import services as playgroup_services
from tests.factories import PlaygroupFactory, create
from tests.playgroup_support import join, make_user
from tests.rate_limit_support import client_from
from tests.ws_support import PATIENT, connect, use_test_sockets

pytestmark = pytest.mark.usefixtures("app_schema")

JOIN = "/api/v1/games/join"


class Table:
    """A lobby with its host in seat 1."""

    playgroup_id: UUID
    game_id: UUID
    code: str
    host_headers: dict[str, str]


async def make_table(
    session: AppSession, client: httpx.AsyncClient, *, take_seat: bool = True
) -> Table:
    table = Table()
    table.playgroup_id = (await create(session, PlaygroupFactory)).id
    _, host_id, table.host_headers = await make_user(session)
    await join(session, table.playgroup_id, host_id, "owner")
    response = await client.post(
        f"/api/v1/playgroups/{table.playgroup_id}/games",
        headers=table.host_headers,
        json={"take_seat": take_seat},
    )
    assert response.status_code == 201, response.text
    table.game_id = UUID(response.json()["id"])
    table.code = response.json()["short_code"]
    return table


async def post_join(
    client: httpx.AsyncClient,
    code: str,
    *,
    headers: dict[str, str] | None = None,
    name: str | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"code": code}
    if name is not None:
        body["display_name"] = name
    return await client.post(JOIN, json=body, headers=headers or {})


async def seats_of(session: AppSession, game_id: UUID) -> list[GameSeat]:
    rows = await session.execute(
        select(GameSeat).where(GameSeat.game_id == game_id).order_by(GameSeat.seat)
    )
    return list(rows.scalars())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def error_code(response: httpx.Response) -> str:
    return str(response.json()["error"]["code"])


async def fill(client: httpx.AsyncClient, table: Table, guests: int) -> list[str]:
    """Seat ``guests`` guests and return their tokens."""
    tokens = []
    for number in range(guests):
        response = await post_join(client, table.code, name=f"Guest {number}")
        assert response.status_code == 200, response.text
        tokens.append(response.json()["guest_token"])
    return tokens


async def start(session: AppSession, table: Table) -> None:
    result = await games_services.append_event(
        session,
        table.game_id,
        {
            "event_id": str(uuid4()),
            "game_id": str(table.game_id),
            "type": "game_started",
            "payload": {"first_seat": 1},
            "on_behalf_of_seat": None,
            "v": 1,
        },
        actor=games_services.Actor(kind="system", player_id=None),
    )
    assert isinstance(result, games_services.Appended), result
    await session.commit()


async def test_a_new_code_has_six_unambiguous_characters_and_is_case_insensitive(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    assert len(table.code) == 6
    assert set(table.code) <= set(SHORT_CODE_ALPHABET)
    assert not set(SHORT_CODE_ALPHABET) & set("0O1IL")

    response = await post_join(client, f"  {table.code.lower()} ", name="Bo")

    assert response.status_code == 200, response.text


async def test_a_member_takes_the_next_free_seat_and_joining_again_returns_it(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    _, player_id, headers = await make_user(db_session)
    await join(db_session, table.playgroup_id, player_id)

    first = await post_join(client, table.code, headers=headers)
    again = await post_join(client, table.code, headers=headers)

    assert first.status_code == 200, first.text
    assert first.json()["seat"] == 2
    assert first.json()["guest_token"] is None
    assert not first.json()["already_seated"]
    assert again.json()["seat"] == 2
    assert again.json()["already_seated"]
    assert again.json()["last_seq"] == first.json()["last_seq"]
    seats = await seats_of(db_session, table.game_id)
    assert [(s.seat, s.non_member) for s in seats] == [(1, False), (2, False)]
    assert seats[1].player_id == player_id
    events = await games_services.read_events_since(db_session, table.game_id, 0)
    assert events[-1].type == "seat_joined"
    assert events[-1].actor == {"kind": "player", "player_id": str(player_id)}


async def test_the_lobby_hears_of_the_new_seat_at_once(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    use_test_sockets(api_app, db_session, PATIENT)
    token = table.host_headers["Authorization"].removeprefix("Bearer ")
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await host.send({"type": "auth", "token": token})
        assert (await host.receive())["type"] == "welcome"

        response = await post_join(client, table.code, name="Bo")
        message = await host.receive()  # ws_support waits at most 5 s

    assert message["type"] == "event"
    assert message["event"]["type"] == "seat_joined"
    assert message["event"]["payload"]["player_id"] == response.json()["player_id"]


async def test_someone_without_an_account_is_seated_as_a_guest_with_a_game_token(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)

    response = await post_join(client, table.code, name="  Bo ")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["seat"] == 2
    claims = decode_guest_token(body["guest_token"])
    assert (claims.game_id, claims.player_id) == (table.game_id, UUID(body["player_id"]))
    assert body["guest_token_expires_at"]
    guest = await identity_services.get_player(db_session, claims.player_id)
    assert guest is not None
    assert guest.is_guest
    assert guest.display_name == "Bo"
    assert guest.home_playgroup_id == table.playgroup_id
    game = await repository.get_game(db_session, table.game_id)
    assert game is not None
    assert game.state["seats"][1]["name"] == "Bo"


async def test_a_guest_rejoins_with_their_token_and_gets_the_same_seat_also_once_started(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    [token] = await fill(client, table, 1)
    await start(db_session, table)

    response = await post_join(client, table.code, headers=bearer(token))

    assert response.status_code == 200, response.text
    assert response.json()["seat"] == 2
    assert response.json()["already_seated"]
    assert response.json()["status"] == "active"
    assert response.json()["guest_token"] is None


async def test_a_guest_token_only_works_for_its_own_game(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    other = await make_table(db_session, client)
    [token] = await fill(client, table, 1)

    response = await post_join(client, other.code, headers=bearer(token))

    assert response.status_code == 403


async def test_a_bad_token_is_401_and_creates_no_guest(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)

    response = await post_join(client, table.code, headers=bearer("nonsense"), name="Bo")

    assert response.status_code == 401
    assert len(await seats_of(db_session, table.game_id)) == 1


@pytest.mark.parametrize(
    ("name", "status", "code"),
    [
        (None, 422, "display_name_required"),
        ("   ", 422, "invalid_display_name"),
    ],
)
async def test_a_guest_needs_a_valid_name(
    client: httpx.AsyncClient,
    db_session: AppSession,
    name: str | None,
    status: int,
    code: str,
) -> None:
    table = await make_table(db_session, client)

    response = await post_join(client, table.code, name=name)

    assert response.status_code == status, response.text
    assert error_code(response) == code


async def test_a_name_already_in_the_playgroup_is_refused(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    await fill(client, table, 1)

    response = await post_join(client, table.code, name="guest 0")

    assert response.status_code == 409
    assert error_code(response) == "player_name_taken"


async def test_a_non_member_is_seated_for_this_game_only_and_marked(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    user_id, player_id, headers = await make_user(db_session)

    response = await post_join(client, table.code, headers=headers)

    assert response.status_code == 200, response.text
    seats = await seats_of(db_session, table.game_id)
    assert (seats[1].player_id, seats[1].non_member) == (player_id, True)
    assert (
        await playgroup_services.get_membership(
            db_session, playgroup_id=table.playgroup_id, user_id=user_id
        )
        is None
    )
    other = await client.get(f"/api/v1/playgroups/{table.playgroup_id}", headers=headers)
    assert other.status_code == 404


@pytest.mark.parametrize("status", ["finished", "abandoned"])
async def test_the_code_of_a_closed_game_is_not_valid(
    client: httpx.AsyncClient, db_session: AppSession, status: str
) -> None:
    table = await make_table(db_session, client)
    game = await db_session.get(Game, table.game_id)
    assert game is not None
    game.status = status
    await db_session.commit()

    response = await post_join(client, table.code, name="Bo")

    assert response.status_code == 404
    assert error_code(response) == "invalid_code"
    assert response.json()["error"]["message"] == "Code not valid"


async def test_ten_failed_codes_from_one_ip_within_a_minute_give_429(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    async with client_from(api_app, "203.0.113.5") as guesser:
        assert (await post_join(guesser, table.code, name="Early")).status_code == 200
        for _ in range(10):
            response = await post_join(guesser, "000000", name="Bo")
            assert response.status_code == 404, response.text

        blocked = await post_join(guesser, table.code, name="Bo")

    assert blocked.status_code == 429
    assert error_code(blocked) == "rate_limited"
    assert 0 < int(blocked.headers["Retry-After"]) <= 60
    async with client_from(api_app, "203.0.113.6") as other:
        assert (await post_join(other, table.code, name="Cy")).status_code == 200


async def test_successful_joins_do_not_count_as_failures(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    _, _, headers = await make_user(db_session)
    async with client_from(api_app, "203.0.113.7") as pod:
        for _ in range(15):
            response = await post_join(pod, table.code, headers=headers)
            assert response.status_code == 200, response.text


async def test_a_full_table_offers_spectating(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    await fill(client, table, 7)
    _, _, headers = await make_user(db_session)

    for response in (
        await post_join(client, table.code, headers=headers),
        await post_join(client, table.code, name="Ninth"),
    ):
        assert response.status_code == 409, response.text
        assert error_code(response) == "spectate_only"
        assert response.json()["error"]["details"] == {
            "game_id": str(table.game_id),
            "reason": "table_full",
        }
    assert len(await seats_of(db_session, table.game_id)) == 8
    guests = await identity_services.list_guest_players(db_session, table.playgroup_id)
    assert len(guests) == 7


async def test_a_started_game_offers_spectating_to_someone_without_a_seat(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    await fill(client, table, 1)
    await start(db_session, table)

    response = await post_join(client, table.code, name="Late")

    assert response.status_code == 409
    assert response.json()["error"]["details"]["reason"] == "game_started"


async def test_leaving_the_lobby_over_the_socket_frees_the_seat_row(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    [token] = await fill(client, table, 1)
    use_test_sockets(api_app, db_session, PATIENT)
    async with connect(api_app, f"/ws/games/{table.game_id}") as guest:
        await guest.send({"type": "auth", "token": token})
        assert (await guest.receive())["seat"] == 2
        for seat, expected in ((1, "reject"), (2, "ack")):
            await guest.send(
                {
                    "type": "submit",
                    "event": {
                        "event_id": str(uuid4()),
                        "type": "seat_left",
                        "payload": {"seat": seat},
                    },
                }
            )
            assert (await guest.receive(skip=("ping", "presence", "event")))["type"] == expected

    assert [s.seat for s in await seats_of(db_session, table.game_id)] == [1]
    back = await post_join(client, table.code, headers=bearer(token))
    assert back.json()["seat"] == 2
    assert [s.seat for s in await seats_of(db_session, table.game_id)] == [1, 2]


@pytest.mark.parametrize("code", ["AB\u0000CDE", "\u0000", "", "ABCDEFG", "ABC DE", "222222"])
async def test_text_that_opens_no_game_is_an_invalid_code(
    client: httpx.AsyncClient, db_session: AppSession, code: str
) -> None:
    await make_table(db_session, client)

    response = await post_join(client, code, name="Bo")

    assert response.status_code == 404, response.text
    assert error_code(response) == "invalid_code"


async def test_a_code_with_a_nul_counts_as_a_failed_attempt(
    api_app: FastAPI, client: httpx.AsyncClient
) -> None:
    async with client_from(api_app, "203.0.113.8") as guesser:
        for _ in range(10):
            assert (await post_join(guesser, "AB\u0000CDE", name="Bo")).status_code == 404

        assert (await post_join(guesser, "AB\u0000CDE", name="Bo")).status_code == 429


async def test_leaving_and_rejoining_cannot_create_guests_without_limit(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table = await make_table(db_session, client)
    async with client_from(api_app, "203.0.113.9") as wifi:
        for number in range(20):  # a full pod of 7 guests, and then some
            response = await post_join(wifi, table.code, name=f"Guest {number}")
            assert response.status_code == 200, response.text
            token = response.json()["guest_token"]
            left = await games_services.append_event(
                db_session,
                table.game_id,
                {
                    "event_id": str(uuid4()),
                    "game_id": str(table.game_id),
                    "type": "seat_left",
                    "payload": {"seat": 2},
                    "on_behalf_of_seat": None,
                    "v": 1,
                },
                actor=games_services.Actor(kind="system", player_id=None),
            )
            assert isinstance(left, games_services.Appended), left
            await repository.remove_seat(db_session, table.game_id, 2)
            await db_session.commit()

        blocked = await post_join(wifi, table.code, name="One too many")
        rejoined = await post_join(wifi, table.code, headers=bearer(token))

    assert blocked.status_code == 429, blocked.text
    assert error_code(blocked) == "rate_limited"
    assert 60 < int(blocked.headers["Retry-After"]) <= 3600
    assert rejoined.status_code == 200, rejoined.text
    guests = await identity_services.list_guest_players(db_session, table.playgroup_id)
    assert len(guests) == 20
