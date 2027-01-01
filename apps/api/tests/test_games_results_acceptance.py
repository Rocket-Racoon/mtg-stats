"""Acceptance tests of S-6.7.3 (confirm results) and S-6.7.4 (save them), API parts.

The review screen, its drag and drop and the disabled button are the web and mobile tasks.
"""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.core import jobs
from app.core.db import AppSession
from app.games import services as games_services
from tests.playgroup_support import join, make_user
from tests.statement_counter import StatementCounter
from tests.test_games_join_acceptance import Table, bearer, post_join, seats_of
from tests.test_games_start_acceptance import (
    broadcast,
    enter,
    event,
    game_of,
    lobby,
    reply,
    start_event,
    token_of,
)
from tests.ws_support import Socket, connect

pytestmark = pytest.mark.usefixtures("app_schema")


@pytest.fixture
def enqueued(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def record(job_name: str, /, **kwargs: Any) -> str:
        kwargs.pop("_job_id", None)
        calls.append((job_name, kwargs))
        return "job"

    monkeypatch.setattr(jobs, "enqueue", record)
    return calls


def summary_url(table: Table) -> str:
    return f"/api/v1/games/{table.game_id}/summary"


def result_url(table: Table) -> str:
    return f"/api/v1/games/{table.game_id}/result"


def confirmation(summary: dict[str, Any], **changes: Any) -> dict[str, Any]:
    keys = ("no_winner", "win_condition", "win_condition_note", "round_count", "seats")
    return {"summary": {**{key: summary[key] for key in keys}, **changes}}


async def play(socket: Socket, table: Table, type_: str, payload: dict[str, Any]) -> None:
    answer = await reply(socket, event(table, type_, payload))
    assert answer["type"] == "ack", answer


async def to_ending(host: Socket, table: Table, loser: int = 2) -> None:
    answer = await reply(host, start_event(table, first_seat=2))
    assert answer["type"] == "ack", answer
    await play(host, table, "player_conceded", {"seat": loser})


async def to_ending_by_draw(host: Socket, table: Table) -> None:
    answer = await reply(host, start_event(table, first_seat=1))
    assert answer["type"] == "ack", answer
    await play(host, table, "player_conceded", {"seat": 3})
    await play(host, table, "game_end_requested", {"no_winner": True})


async def test_host_confirms_and_the_result_is_saved_and_read_back(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table, (guest,) = await lobby(db_session, client, api_app, 1)
    path = f"/ws/games/{table.game_id}"
    async with connect(api_app, path) as host, connect(api_app, path) as other:
        await enter(host, token_of(table))
        await enter(other, guest)
        await to_ending(host, table)
        shown = await client.get(summary_url(table), headers=bearer(guest))
        assert shown.status_code == 200, shown.text
        confirm = event(
            table, "game_ended", confirmation(shown.json(), win_condition="combo", round_count=7)
        )
        first = await reply(host, confirm)
        seen = [await broadcast(other) for _ in range(3)][-1]
        again = await reply(host, confirm)
        late = await reply(host, event(table, "turn_passed", {}))

    assert first["type"] == "ack"
    assert again == first
    assert seen["type"] == "game_ended"
    assert late["code"] == "game_closed"
    game = await game_of(db_session, table)
    assert (game.status, game.no_winner, game.win_condition, game.win_condition_note) == (
        "finished",
        False,
        "combo",
        "",
    )
    assert game.round_count == 7
    assert game.ended_at is not None
    assert game.duration_seconds is not None
    assert game.duration_seconds >= 0
    assert game.starting_life == 40
    rows = await seats_of(db_session, table.game_id)
    # Seat 2 went first, so it has turn position 1.
    assert [(r.seat, r.placement, r.result, r.seat_position) for r in rows] == [
        (1, 1, "win", 2),
        (2, 2, "loss", 1),
    ]
    assert (rows[1].elimination_reason, rows[1].eliminated_round) == ("concession", 1)
    assert enqueued == [
        ("stats.refresh_game_stats", {"game_id": str(table.game_id)}),
        ("leagues.recompute_for_game", {"game_id": str(table.game_id)}),
    ]
    for headers in (table.host_headers, bearer(guest)):
        saved = await client.get(result_url(table), headers=headers)
        assert saved.status_code == 200, saved.text
        assert [s["result"] for s in saved.json()["seats"]] == ["win", "loss"]
        assert saved.json()["seats"][1]["name"] == "Guest 0"


async def append(session: AppSession, table: Table, type_: str, payload: dict[str, Any]) -> None:
    """Append past the socket's permissions, which do not allow the deck events yet."""
    result = await games_services.append_event(
        session,
        table.game_id,
        {
            **event(table, type_, payload),
            "game_id": str(table.game_id),
            "v": 1,
            "on_behalf_of_seat": None,
        },
        actor=games_services.Actor(kind="system", player_id=None),
    )
    assert isinstance(result, games_services.Appended), result
    await session.commit()


async def test_a_full_draw_saves_shared_first_places_and_no_condition(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table, _ = await lobby(db_session, client, api_app, 2)
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        await to_ending_by_draw(host, table)
        summary = (await client.get(summary_url(table), headers=table.host_headers)).json()
        await play(host, table, "game_ended", confirmation(summary))

    result = await games_services.get_game_result(db_session, table.game_id)
    assert result is not None
    assert (result.no_winner, result.win_condition, result.win_condition_note) == (True, "", "")
    assert [(s.placement, s.result) for s in result.seats] == [
        (1, "draw"),
        (1, "draw"),
        (3, "loss"),
    ]


async def test_decks_commanders_and_an_other_condition_with_its_note_are_saved(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table, _ = await lobby(db_session, client, api_app, 1)
    deck, first, second = uuid4(), str(uuid4()), str(uuid4())
    atraxa = [{"card_id": first, "name": "Atraxa"}]
    partners = [{"card_id": second, "name": "Tymna"}, {"card_id": None, "name": "Thrasios"}]
    await append(
        db_session,
        table,
        "deck_assigned",
        {"seat": 1, "deck_version_id": str(deck), "commanders": atraxa},
    )
    await append(db_session, table, "commanders_set", {"seat": 2, "commanders": partners})
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        await to_ending(host, table)
        summary = (await client.get(summary_url(table), headers=table.host_headers)).json()
        changes = {"win_condition": "other", "win_condition_note": "Time ran out"}
        await play(host, table, "game_ended", confirmation(summary, **changes))

    rows = await seats_of(db_session, table.game_id)
    assert [(r.deck_version_id, r.commanders) for r in rows] == [(deck, atraxa), (None, partners)]
    saved = await client.get(result_url(table), headers=table.host_headers)
    body = saved.json()
    assert (body["win_condition"], body["win_condition_note"]) == ("other", "Time ran out")
    assert body["seats"][0]["deck_version_id"] == str(deck)
    assert body["seats"][1]["commanders"] == partners


async def test_only_the_host_confirms_and_an_invalid_summary_saves_nothing(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table, (guest,) = await lobby(db_session, client, api_app, 1)
    path = f"/ws/games/{table.game_id}"
    async with connect(api_app, path) as host, connect(api_app, path) as other:
        await enter(host, token_of(table))
        await enter(other, guest)
        await to_ending(host, table)
        summary = (await client.get(summary_url(table), headers=table.host_headers)).json()
        by_guest = await reply(other, event(table, "game_ended", confirmation(summary)))
        two_first = [{**s, "placement": 1} for s in summary["seats"]]
        invalid = [
            confirmation(summary, seats=two_first),
            confirmation(summary, win_condition="other"),
            confirmation(summary, no_winner=True),
            confirmation(summary, win_condition="combo", round_count=2**31),
        ]
        answers = [await reply(host, event(table, "game_ended", p)) for p in invalid]

    assert by_guest["code"] == "forbidden"
    assert [a["code"] for a in answers] == ["invalid_payload"] * 4
    assert (await game_of(db_session, table)).status == "ending"
    assert [r.result for r in await seats_of(db_session, table.game_id)] == ["", ""]
    assert enqueued == []


async def test_summary_and_result_are_refused_at_the_wrong_time_or_to_strangers(
    api_app: FastAPI, client: httpx.AsyncClient, db_session: AppSession
) -> None:
    table, _ = await lobby(db_session, client, api_app, 1)
    _, member_id, member = await make_user(db_session)
    await join(db_session, table.playgroup_id, member_id, "member")
    _, _, stranger = await make_user(db_session)

    early = await client.get(summary_url(table), headers=table.host_headers)
    unsaved = await client.get(result_url(table), headers=member)
    hidden = [
        await client.get(url, headers=headers)
        for url, headers in (
            (summary_url(table), stranger),
            (result_url(table), stranger),
            (summary_url(table), member),
        )
    ]

    assert (early.status_code, early.json()["error"]["code"]) == (409, "game_not_ending")
    assert (unsaved.status_code, unsaved.json()["error"]["code"]) == (409, "game_not_finished")
    assert [r.status_code for r in hidden] == [404, 404, 404]


async def test_list_results_has_guests_and_non_members_and_only_finished_games(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
    count_statements: Callable[[], AbstractContextManager[StatementCounter]],
) -> None:
    table, _ = await lobby(db_session, client, api_app, 1)
    _, outsider_id, outsider = await make_user(db_session)
    joined = await post_join(client, table.code, headers=outsider)
    assert joined.status_code == 200, joined.text
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        await to_ending(host, table, loser=3)
        assert await games_services.list_results(db_session, table.playgroup_id) == []
        assert await games_services.get_game_result(db_session, table.game_id) is None
        await play(host, table, "player_conceded", {"seat": 1})
        summary = (await client.get(summary_url(table), headers=table.host_headers)).json()
        await play(host, table, "game_ended", confirmation(summary))

    with count_statements() as counter:
        (result,) = await games_services.list_results(db_session, table.playgroup_id)

    assert len([q for q in counter.statements if q.lstrip().startswith("SELECT")]) == 2
    assert [(s.seat, s.result, s.non_member) for s in result.seats] == [
        (1, "loss", False),
        (2, "win", False),
        (3, "loss", True),
    ]
    assert result == await games_services.get_game_result(db_session, table.game_id)
    for filters, found in (
        (games_services.ResultFilters(player_id=outsider_id), 1),
        (games_services.ResultFilters(player_id=uuid4()), 0),
        (games_services.ResultFilters(ended_before=result.ended_at), 0),
        (games_services.ResultFilters(ended_from=result.ended_at), 1),
    ):
        listed = await games_services.list_results(db_session, table.playgroup_id, filters)
        assert len(listed) == found, filters
    game = await game_of(db_session, table)
    game.status = "abandoned"
    await db_session.flush()
    assert await games_services.list_results(db_session, table.playgroup_id) == []


async def test_unknown_game_has_no_result(db_session: AppSession) -> None:
    assert await games_services.get_game_result(db_session, UUID(int=1)) is None
