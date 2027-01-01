"""Acceptance tests of S-7.3.1 "Game history list API" (``GET /games/history``)."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.core import jobs
from app.core.db import AppSession
from app.core.ids import uuid7
from app.decks import services as deck_services
from app.games import services as games_services
from app.games.core import initial_state
from app.games.models import Game, GameSeat
from app.playgroups.models import Membership
from tests.factories import GuestPlayerFactory, PlaygroupFactory, create
from tests.playgroup_support import join, make_user
from tests.statement_counter import StatementCounter
from tests.test_games_join_acceptance import seats_of
from tests.test_games_results_acceptance import confirmation, summary_url, to_ending
from tests.test_games_start_acceptance import enter, event, lobby, reply, token_of
from tests.ws_support import connect

pytestmark = pytest.mark.usefixtures("app_schema")

URL = "/api/v1/games/history"
NOW = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
Counter = Callable[[], AbstractContextManager[StatementCounter]]


@dataclass
class Group:
    playgroup_id: UUID
    user_id: UUID
    player_id: UUID
    headers: dict[str, str]


async def make_group(session: AppSession) -> Group:
    playgroup_id = (await create(session, PlaygroupFactory)).id
    user_id, player_id, headers = await make_user(session)
    await join(session, playgroup_id, player_id, "owner")
    return Group(playgroup_id, user_id, player_id, headers)


def seat(player_id: UUID | None, placement: int = 1, result: str = "win", **extra: Any) -> Any:
    return {"player_id": player_id, "placement": placement, "result": result, **extra}


async def finished(
    session: AppSession,
    group: Group,
    *,
    ended_at: datetime = NOW,
    status: str = "finished",
    seats: list[dict[str, Any]] | None = None,
    no_winner: bool = False,
    settings: dict[str, Any] | None = None,
) -> Game:
    seats = seats or [seat(group.player_id)]
    game_id = uuid7()
    state = initial_state(str(game_id)).to_json_value()
    state["settings"].update(settings or {})
    state["seats"] = [{"seat": n, "name": f"Snapshot {n}"} for n in range(1, len(seats) + 1)]
    game = Game(
        id=game_id,
        playgroup_id=group.playgroup_id,
        state=state,
        status=status,
        ended_at=ended_at,
        round_count=9,
        duration_seconds=3600,
        no_winner=no_winner,
        win_condition="" if no_winner else "combo",
        win_condition_note="" if no_winner else "Thoracle",
    )
    session.add(game)
    await session.flush()
    for number, values in enumerate(seats, start=1):
        session.add(GameSeat(game_id=game_id, seat=number, **values))
    await session.flush()
    return game


async def history(client: httpx.AsyncClient, group: Group, **params: Any) -> dict[str, Any]:
    response = await client.get(
        URL, params={"playgroup_id": str(group.playgroup_id), **params}, headers=group.headers
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def ids(body: dict[str, Any]) -> list[str]:
    return [item["game_id"] for item in body["items"]]


# --- paging --------------------------------------------------------------------------------------


async def test_sixty_games_come_in_pages_of_25_newest_first(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    # Pairs share an ``ended_at``, so the id tie-breaker is exercised across page boundaries.
    games = [
        await finished(db_session, group, ended_at=NOW + timedelta(hours=n // 2)) for n in range(60)
    ]
    expected = [str(g.id) for g in sorted(games, key=lambda g: (g.ended_at, g.id), reverse=True)]

    first = await history(client, group)
    second = await history(client, group, cursor=first["next_cursor"])
    third = await history(client, group, cursor=second["next_cursor"])

    assert [len(page["items"]) for page in (first, second, third)] == [25, 25, 10]
    assert ids(first) + ids(second) + ids(third) == expected
    assert third["next_cursor"] is None


async def test_limit_is_at_most_100_and_there_is_no_offset(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    await finished(db_session, group)
    await finished(db_session, group, ended_at=NOW - timedelta(days=1))

    assert len((await history(client, group, limit=100))["items"]) == 2
    assert len((await history(client, group, offset=1))["items"]) == 2
    for params in ({"limit": 101}, {"limit": 0}, {"tz": "Mars/Olympus"}, {"cursor": "nope"}):
        response = await client.get(
            URL, params={"playgroup_id": str(group.playgroup_id), **params}, headers=group.headers
        )
        assert response.status_code == 422, params


@pytest.mark.parametrize("commander", ["\x00", "a\x00b", "a\nb", "\x7f"])
async def test_a_commander_with_control_characters_is_a_422(
    client: httpx.AsyncClient, db_session: AppSession, commander: str
) -> None:
    group = await make_group(db_session)
    await finished(db_session, group)

    response = await client.get(
        URL,
        params={"playgroup_id": str(group.playgroup_id), "commander": commander},
        headers=group.headers,
    )

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"


# --- item fields ---------------------------------------------------------------------------------


async def test_each_item_carries_the_game_and_every_seat(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    _, left_id, _ = await make_user(db_session)
    db_session.add(
        Membership(
            playgroup_id=group.playgroup_id,
            player_id=left_id,
            role="member",
            joined_at=NOW,
            left_at=NOW,
        )
    )
    guest = await create(db_session, GuestPlayerFactory, display_name="Gus")
    deck = await deck_services.create_deck(db_session, owner_id=group.user_id, name="Atraxa")
    version = await deck_services.save_version(db_session, deck_id=deck.id, cards=[])
    partners = [{"card_id": "c1", "name": "Tymna"}, {"card_id": "c2", "name": "Thrasios"}]
    await finished(
        db_session,
        group,
        ended_at=datetime(2026, 12, 2, 2, 0, tzinfo=UTC),
        settings={"starting_life": 30, "commander_damage_threshold": 15, "poison_threshold": 8},
        seats=[
            seat(
                group.player_id,
                commanders=partners,
                deck_id=deck.id,
                deck_version_id=version.id,
            ),
            seat(guest.id, 2, "loss"),
            seat(left_id, 2, "loss"),
            seat(None, 4, "loss"),
        ],
    )

    (item,) = (await history(client, group, tz="America/New_York"))["items"]

    assert item["date"] == "2026-12-01"
    assert item["ended_at"] == "2026-12-02T02:00:00Z"
    assert (item["duration_seconds"], item["rounds"], item["pod_size"]) == (3600, 9, 4)
    assert (item["no_winner"], item["win_condition"], item["win_condition_note"]) == (
        False,
        "combo",
        "Thoracle",
    )
    assert (
        item["starting_life"],
        item["commander_damage_threshold"],
        item["poison_threshold"],
    ) == (30, 15, 8)
    assert item["amended"] is False
    assert [(s["placement"], s["result"]) for s in item["seats"]] == [
        (1, "win"),
        (2, "loss"),
        (2, "loss"),
        (4, "loss"),
    ]
    players = [s["player"] for s in item["seats"]]
    assert [(p["is_guest"], p["is_former_member"]) for p in players] == [
        (False, False),
        (True, False),
        (False, True),
        (False, False),
    ]
    assert players[1]["display_name"] == "Gus"
    assert (players[3]["player_id"], players[3]["display_name"]) == (None, "Snapshot 4")
    assert item["seats"][0]["deck"] == {
        "deck_id": str(deck.id),
        "version_id": str(version.id),
        "name": "Atraxa",
    }
    assert item["seats"][0]["commanders"] == partners
    assert item["seats"][1]["deck"] is None


async def test_a_draw_has_no_note_and_shared_first_placements(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    _, other_id, _ = await make_user(db_session)
    await finished(
        db_session,
        group,
        no_winner=True,
        seats=[seat(group.player_id, 1, "draw"), seat(other_id, 1, "draw")],
    )

    (item,) = (await history(client, group))["items"]

    assert item["no_winner"] is True
    assert item["win_condition_note"] is None
    assert [(s["placement"], s["result"]) for s in item["seats"]] == [(1, "draw"), (1, "draw")]
    assert item["date"] == "2026-12-01"


async def test_abandoned_open_and_other_playgroups_games_are_not_listed(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    other = await make_group(db_session)
    kept = await finished(db_session, group)
    for status in ("abandoned", "lobby", "active", "ending"):
        await finished(db_session, group, status=status)
    await finished(db_session, other)

    assert ids(await history(client, group)) == [str(kept.id)]


# --- filters -------------------------------------------------------------------------------------


async def test_filters_by_player_deck_commander_and_date_range(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    _, other_id, _ = await make_user(db_session)
    deck_id, version_id = uuid4(), uuid4()
    plain = await finished(db_session, group, ended_at=datetime(2026, 11, 1, 12, tzinfo=UTC))
    with_player = await finished(
        db_session,
        group,
        ended_at=datetime(2026, 11, 10, 23, 30, tzinfo=UTC),
        seats=[seat(group.player_id), seat(other_id, 2, "loss")],
    )
    with_deck = await finished(
        db_session,
        group,
        ended_at=datetime(2026, 11, 20, 12, tzinfo=UTC),
        seats=[
            seat(
                group.player_id,
                deck_id=deck_id,
                deck_version_id=version_id,
                commanders=[{"card_id": "atraxa", "name": "Atraxa"}],
            )
        ],
    )

    async def matching(**params: Any) -> list[str]:
        return ids(await history(client, group, **params))

    assert await matching(player_id=str(other_id)) == [str(with_player.id)]
    assert await matching(deck_id=str(deck_id)) == [str(with_deck.id)]
    assert await matching(commander="atraxa") == [str(with_deck.id)]
    assert await matching(commander="nobody") == []
    assert await matching(date_from="2026-11-10", date_to="2026-11-10") == [str(with_player.id)]
    assert await matching(date_from="2026-11-11") == [str(with_deck.id)]
    assert await matching(date_to="2026-11-09") == [str(plain.id)]
    # 23:30 UTC on the 10th is already the 11th in Tokyo.
    assert await matching(date_from="2026-11-11", date_to="2026-11-11", tz="Asia/Tokyo") == [
        str(with_player.id)
    ]
    assert await matching(player_id=str(other_id), deck_id=str(deck_id)) == []


# --- queries -------------------------------------------------------------------------------------


@pytest.mark.parametrize("filtered", [False, True])
async def test_the_number_of_queries_is_constant_and_at_most_four(
    client: httpx.AsyncClient,
    db_session: AppSession,
    count_statements: Counter,
    filtered: bool,
) -> None:
    group = await make_group(db_session)
    deck = await deck_services.create_deck(db_session, owner_id=group.user_id, name="Deck")
    version = await deck_services.save_version(db_session, deck_id=deck.id, cards=[])
    params: dict[str, Any] = {"limit": 100}
    if filtered:
        params.update(
            player_id=str(group.player_id),
            deck_id=str(deck.id),
            commander="c",
            date_from="2026-01-01",
        )

    async def queries(games: int) -> int:
        for n in range(games):
            guest = await create(db_session, GuestPlayerFactory)
            await finished(
                db_session,
                group,
                ended_at=NOW + timedelta(minutes=n),
                seats=[
                    seat(
                        group.player_id,
                        deck_id=deck.id,
                        deck_version_id=version.id,
                        commanders=[{"card_id": "c", "name": "C"}],
                    ),
                    seat(guest.id, 2, "loss"),
                ],
            )
        db_session.expunge_all()
        with count_statements() as counter:
            body = await history(client, group, **params)
        assert body["items"]
        return sum(s.lstrip().upper().startswith("SELECT") for s in counter.statements)

    one = await queries(1)
    many = await queries(99)

    assert one == many == 4


# --- access --------------------------------------------------------------------------------------


async def test_a_non_member_a_former_member_and_an_unknown_playgroup_get_403(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    await finished(db_session, group)
    _, _, outsider = await make_user(db_session)
    _, former_id, former = await make_user(db_session)
    db_session.add(
        Membership(
            playgroup_id=group.playgroup_id,
            player_id=former_id,
            role="member",
            joined_at=NOW,
            left_at=NOW,
        )
    )
    await db_session.flush()

    for playgroup_id, headers in (
        (group.playgroup_id, outsider),
        (group.playgroup_id, former),
        (uuid4(), group.headers),
    ):
        response = await client.get(
            URL, params={"playgroup_id": str(playgroup_id)}, headers=headers
        )
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "forbidden"

    response = await client.get(URL, params={"playgroup_id": str(group.playgroup_id)})
    assert response.status_code == 401


# --- the saved deck ------------------------------------------------------------------------------


async def test_a_game_ended_at_the_table_is_listed_and_filterable_by_its_deck(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def record(job_name: str, /, **kwargs: Any) -> str:
        return "job"

    monkeypatch.setattr(jobs, "enqueue", record)
    table, (guest,) = await lobby(db_session, client, api_app, 1)
    owner_id, _, _ = await make_user(db_session)
    deck = await deck_services.create_deck(db_session, owner_id=owner_id, name="Krenko")
    version = await deck_services.save_version(db_session, deck_id=deck.id, cards=[])
    assigned = await games_services.append_event(
        db_session,
        table.game_id,
        {
            "event_id": str(uuid4()),
            "game_id": str(table.game_id),
            "type": "deck_assigned",
            "payload": {
                "seat": 1,
                "deck_version_id": str(version.id),
                "commanders": [{"card_id": "k", "name": "Krenko"}],
            },
            "on_behalf_of_seat": None,
            "v": 1,
        },
        actor=games_services.Actor(kind="system", player_id=None),
    )
    assert isinstance(assigned, games_services.Appended), assigned
    await db_session.commit()

    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        await to_ending(host, table)
        shown = await client.get(summary_url(table), headers={"Authorization": f"Bearer {guest}"})
        answer = await reply(
            host,
            event(table, "game_ended", confirmation(shown.json(), win_condition="combo")),
        )
    assert answer["type"] == "ack", answer
    assert (await seats_of(db_session, table.game_id))[0].deck_id == deck.id

    response = await client.get(
        URL,
        params={"playgroup_id": str(table.playgroup_id), "deck_id": str(deck.id)},
        headers=table.host_headers,
    )

    (item,) = response.json()["items"]
    assert item["game_id"] == str(table.game_id)
    assert item["seats"][0]["deck"]["name"] == "Krenko"
