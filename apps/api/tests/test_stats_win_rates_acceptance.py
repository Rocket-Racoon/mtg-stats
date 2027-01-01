"""Acceptance tests of S-7.1.2 "Win-rate API by player, deck and commander".

Finished games are written as rows and their facts built by the real fact service.

Not covered because what they need does not exist yet: the caller's profile or playgroup time
zone (S-2.4.7, the ``tz`` parameter stands in) and deleted accounts (S-2.6.2).
"""

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import update

from app.core.db import AppSession
from app.stats import services as stats_services
from app.stats.models import GameSeatFact
from tests.factories import (
    CardFactory,
    DeckFactory,
    DeckVersionFactory,
    GuestPlayerFactory,
    create,
)
from tests.playgroup_support import join, make_user
from tests.statement_counter import StatementCounter
from tests.test_games_history_acceptance import (
    NOW,
    Counter,
    Group,
    finished,
    make_group,
    seat,
)

pytestmark = pytest.mark.usefixtures("app_schema")

URL = "/api/v1/stats/win-rates"


async def play(session: AppSession, group: Group, **values: Any) -> UUID:
    seats = values.pop("seats", None) or [seat(group.player_id)]
    seats = [{"seat_position": n, **s} for n, s in enumerate(seats, start=1)]
    game = await finished(session, group, seats=seats, **values)
    await stats_services.refresh_game_facts(session, game.id)
    await session.commit()
    return game.id


async def member(session: AppSession, group: Group, *, left: bool = False) -> UUID:
    _, player_id, _ = await make_user(session)
    await join(session, group.playgroup_id, player_id, left=left)
    return player_id


async def get(
    client: httpx.AsyncClient, group: Group, group_by: str = "player", **params: Any
) -> dict[str, Any]:
    query = {"group_by": group_by, "playgroup_id": str(group.playgroup_id), **params}
    response = await client.get(URL, params=query, headers=group.headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def row_of(body: dict[str, Any], row_id: UUID) -> dict[str, Any]:
    (row,) = [item for item in body["items"] if item["id"] == str(row_id)]
    found: dict[str, Any] = row
    return found


def duel(winner: UUID, loser: UUID) -> list[dict[str, Any]]:
    return [seat(winner), seat(loser, 2, "loss")]


async def test_ten_games_with_three_wins_and_then_a_draw(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    a, b = group.player_id, await member(db_session, group)
    for n in range(10):
        await play(db_session, group, seats=duel(a, b) if n < 3 else duel(b, a))

    row = row_of(await get(client, group), a)
    assert (row["games"], row["wins"], row["draws"], row["win_rate"]) == (10, 3, 0, 0.30)

    draw = [seat(a, 1, "draw"), seat(b, 1, "draw")]
    await play(db_session, group, seats=draw, no_winner=True)

    row = row_of(await get(client, group), a)
    assert (row["games"], row["wins"], row["draws"]) == (11, 3, 1)
    assert row["win_rate"] == pytest.approx(3 / 11)


async def test_guests_and_former_members_keep_their_own_named_rows(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    guest = await create(db_session, GuestPlayerFactory, display_name="Gus")
    guest_id = guest.id
    left = await member(db_session, group, left=True)
    for _ in range(4):
        await play(
            db_session,
            group,
            seats=[seat(group.player_id), seat(guest_id, 2, "loss"), seat(left, 3, "loss")],
        )

    body = await get(client, group)

    gus = row_of(body, guest_id)
    assert (gus["name"], gus["games"], gus["is_guest"], gus["is_former_member"]) == (
        "Gus",
        4,
        True,
        False,
    )
    x = row_of(body, left)
    assert (x["games"], x["is_guest"], x["is_former_member"]) == (4, False, True)
    assert x["name"].startswith("Player ")
    assert row_of(body, group.player_id)["is_former_member"] is False


async def test_a_deck_has_one_row_over_its_versions_and_partners_one_commander_row(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    deck = await create(db_session, DeckFactory, owner_id=group.user_id, name="Partners")
    deck_id = deck.id
    versions = [
        (await create(db_session, DeckVersionFactory, deck_id=deck_id)).id for _ in range(2)
    ]
    tymna = await create(db_session, CardFactory, name="Tymna")
    kraum = await create(db_session, CardFactory, name="Kraum")
    pair = [
        {"card_id": str(tymna.oracle_id), "name": "Tymna"},
        {"card_id": str(kraum.oracle_id), "name": "Kraum"},
    ]
    for n in range(6):
        played = seat(
            group.player_id,
            deck_id=deck_id,
            deck_version_id=versions[n % 2],
            commanders=pair if n % 2 else pair[::-1],
        )
        await play(db_session, group, seats=[played])

    (by_deck,) = (await get(client, group, "deck"))["items"]
    assert (by_deck["deck_id"], by_deck["name"], by_deck["games"]) == (str(deck_id), "Partners", 6)
    (by_commander,) = (await get(client, group, "commander"))["items"]
    assert (by_commander["name"], by_commander["games"]) == ("Kraum + Tymna", 6)
    assert [c["name"] for c in by_commander["commanders"]] == ["Kraum", "Tymna"]


async def test_commanders_known_only_by_name_may_contain_a_plus(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    commanders = [{"card_id": None, "name": "+2 Mace"}, {"card_id": None, "name": "A+B"}]
    await play(db_session, group, seats=[seat(group.player_id, commanders=commanders)])

    (row,) = (await get(client, group, "commander"))["items"]

    assert sorted(c["name"] for c in row["commanders"]) == ["+2 mace", "a+b"]


@pytest.mark.parametrize(
    "name", ["Foo+12345678-1234-oops", "12345678-1234-1234-1234-123456789abc oops"]
)
async def test_a_name_that_looks_like_the_start_of_a_card_id_is_still_a_name(
    client: httpx.AsyncClient, db_session: AppSession, name: str
) -> None:
    group = await make_group(db_session)
    commanders = [{"card_id": None, "name": name}]
    await play(db_session, group, seats=[seat(group.player_id, commanders=commanders)])

    (row,) = (await get(client, group, "commander"))["items"]

    assert row["commanders"] == [{"card_id": None, "name": name.casefold()}]


async def test_a_fact_whose_player_does_not_exist_is_a_deleted_player(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    game_id = await play(db_session, group)
    gone = uuid4()
    await db_session.execute(
        update(GameSeatFact).where(GameSeatFact.game_id == game_id).values(player_id=gone)
    )
    await db_session.commit()

    row = row_of(await get(client, group), gone)

    assert (row["name"], row["games"], row["is_guest"], row["is_former_member"]) == (
        "Deleted player",
        1,
        False,
        False,
    )


def cursor_of(payload: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    ("sort", "payload"),
    [
        ("win_rate", ["player:win_rate", 0, 0, "x"]),
        ("win_rate", ["player:win_rate", 1, 0, "x"]),
        ("win_rate", ["player:win_rate", 2, 1, "x"]),
        ("games", ["player:games", 0, "x"]),
        ("games", ["player:games", "1", "x"]),
        ("games", ["player:games", True, "x"]),
        ("games", ["player:games", 1]),
        ("games", {"sort": "player:games"}),
        ("games", []),
        ("games", ["player:games", 1, "x\x00"]),
        ("name", ["player:name", "a\x00", "x"]),
    ],
)
async def test_a_malformed_cursor_is_422(
    client: httpx.AsyncClient, db_session: AppSession, sort: str, payload: Any
) -> None:
    group = await make_group(db_session)
    query = {"group_by": "player", "sort": sort, "cursor": cursor_of(payload)}

    response = await client.get(URL, params=query, headers=group.headers)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "invalid_cursor"


@pytest.mark.parametrize(
    "params",
    [
        {"tz": "UTC\x00"},
        {"from": "1969-12-31"},
        {"to": "9999-01-01"},
        {"from": "0001-01-01"},
        {"to": "2026-02-30"},
    ],
)
async def test_a_nul_time_zone_or_an_out_of_range_date_is_422(
    client: httpx.AsyncClient, db_session: AppSession, params: dict[str, str]
) -> None:
    group = await make_group(db_session)

    response = await client.get(URL, params={"group_by": "player", **params}, headers=group.headers)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"


async def test_dates_are_inclusive_end_dates_in_the_stated_time_zone(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    for ended_at in (
        datetime(2026, 2, 28, 23, 59, tzinfo=UTC),
        datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
        datetime(2026, 3, 31, 23, 59, tzinfo=UTC),
        datetime(2026, 4, 1, 0, 0, tzinfo=UTC),
    ):
        await play(db_session, group, ended_at=ended_at)
    march = {"from": "2026-03-01", "to": "2026-03-31"}

    utc = await get(client, group, **march)
    assert (utc["time_zone"], row_of(utc, group.player_id)["games"]) == ("UTC", 2)
    # In Tokyo (+9) the 28 February game is on 1 March and the 31 March game is on 1 April.
    tokyo = await get(client, group, tz="Asia/Tokyo", **march)
    assert (tokyo["time_zone"], row_of(tokyo, group.player_id)["games"]) == ("Asia/Tokyo", 2)
    one_day = await get(client, group, tz="Asia/Tokyo", **{"from": "2026-04-01"})
    assert row_of(one_day, group.player_id)["games"] == 2


async def test_without_a_playgroup_only_the_callers_playgroups_count(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    mine, other, left = [await make_group(db_session) for _ in range(3)]
    await join(db_session, left.playgroup_id, mine.player_id, left=True)
    for group in (mine, other, left):
        await play(db_session, group, seats=[seat(mine.player_id)])

    response = await client.get(URL, params={"group_by": "player"}, headers=mine.headers)

    assert row_of(response.json(), mine.player_id)["games"] == 1


async def test_a_playgroup_of_others_or_unknown_is_403(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group, other = await make_group(db_session), await make_group(db_session)
    await join(db_session, other.playgroup_id, group.player_id, left=True)

    for playgroup_id in (other.playgroup_id, uuid4()):
        response = await client.get(
            URL,
            params={"group_by": "player", "playgroup_id": str(playgroup_id)},
            headers=group.headers,
        )
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "forbidden"
    anonymous = await client.get(URL, params={"group_by": "player"})
    assert anonymous.status_code == 401


@pytest.mark.parametrize("sort", ["win_rate", "games", "name"])
async def test_pages_follow_the_sort_value_and_row_id_through_ties(
    client: httpx.AsyncClient, db_session: AppSession, sort: str
) -> None:
    group = await make_group(db_session)
    players = [group.player_id]
    for n in range(6):
        guest = await create(db_session, GuestPlayerFactory, display_name=f"Same {n // 3}")
        players.append(guest.id)
    # Everybody plays once and loses, except the host, who wins: six rows tie.
    await play(
        db_session,
        group,
        seats=[seat(players[0]), *(seat(p, 2, "loss") for p in players[1:])],
    )
    whole = await get(client, group, sort=sort)
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = await get(
            client, group, sort=sort, limit=2, **({} if cursor is None else {"cursor": cursor})
        )
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == [item["id"] for item in whole["items"]]
    assert len(set(seen)) == 7
    assert whole["next_cursor"] is None
    if sort == "name":
        names = [item["name"] for item in whole["items"]]
        assert names == sorted(names, key=str.casefold)
    else:
        assert seen[0] == str(group.player_id)
        assert seen[1:] == sorted(seen[1:])


async def test_limits_offsets_and_bad_parameters(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    seats = [seat(group.player_id)]
    for _ in range(50):
        guest = await create(db_session, GuestPlayerFactory)
        seats.append(seat(guest.id, 2, "loss"))
    for start in range(0, 51, 8):  # a game holds at most 8 seats
        await play(db_session, group, seats=seats[start : start + 8])

    first = await get(client, group)
    assert len(first["items"]) == 50
    assert first["next_cursor"]
    assert len((await get(client, group, limit=200))["items"]) == 51
    assert (await get(client, group, offset=50))["items"] == first["items"]
    for params in (
        {"limit": 201},
        {"tz": "Mars/Olympus"},
        {"cursor": "nope"},
        {"cursor": first["next_cursor"], "sort": "games"},
        {"group_by": "colour"},
    ):
        query = {"group_by": "player", "playgroup_id": str(group.playgroup_id), **params}
        response = await client.get(URL, params=query, headers=group.headers)
        assert response.status_code == 422, params


@pytest.mark.parametrize("group_by", ["player", "deck", "commander"])
async def test_the_query_count_does_not_grow_with_the_rows(
    client: httpx.AsyncClient,
    db_session: AppSession,
    count_statements: Counter,
    group_by: str,
) -> None:
    group = await make_group(db_session)

    async def add() -> None:
        deck = await create(db_session, DeckFactory, owner_id=group.user_id)
        version = await create(db_session, DeckVersionFactory, deck_id=deck.id)
        card = await create(db_session, CardFactory)
        player = await create(db_session, GuestPlayerFactory)
        await play(
            db_session,
            group,
            ended_at=NOW + timedelta(hours=1),
            seats=[
                seat(
                    player.id,
                    deck_id=deck.id,
                    deck_version_id=version.id,
                    commanders=[{"card_id": str(card.oracle_id), "name": card.name}],
                )
            ],
        )

    async def counted() -> StatementCounter:
        with count_statements() as counter:
            await get(client, group, group_by)
        return counter

    await add()
    one = await counted()
    for _ in range(3):
        await add()
    four = await counted()

    assert four.count == one.count
