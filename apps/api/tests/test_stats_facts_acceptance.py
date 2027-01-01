"""Acceptance tests of S-7.1.1 "Per-seat stats facts refreshed after each saved game".

Games are played and confirmed over the socket, as clients do it. Amending (S-6.7.6), abandoning
(S-6.2.8, S-6.2.9) and resuming have no service yet, so those tests set the saved rows directly
and run the job.
"""

import asyncio
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cli import run
from app.core import jobs
from app.core.config import get_settings
from app.core.db import AppSession
from app.stats import services as stats_services
from app.stats.models import GameSeatFact
from app.stats.services import facts as facts_module
from app.system import services as system_services
from tests.factories import CardFactory, DeckFactory, DeckVersionFactory, create
from tests.jobs import JobQueue, make_drain_worker, run_job_in_process
from tests.playgroup_support import make_user
from tests.test_games_join_acceptance import Table, seats_of
from tests.test_games_results_acceptance import (
    append,
    confirmation,
    play,
    summary_url,
)
from tests.test_games_start_acceptance import (
    enter,
    game_of,
    lobby,
    reply,
    start_event,
    token_of,
)
from tests.ws_support import Socket, connect

pytestmark = pytest.mark.usefixtures("app_schema")

JOB = "stats.refresh_game_stats"


@pytest.fixture
def enqueued(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def record(job_name: str, /, **kwargs: Any) -> str:
        kwargs.pop("_job_id", None)
        calls.append((job_name, kwargs))
        return "job"

    monkeypatch.setattr(jobs, "enqueue", record)
    return calls


@pytest.fixture(autouse=True)
def job_sessions(monkeypatch: pytest.MonkeyPatch, db_session: AppSession) -> None:
    """Give the job the rolled-back test session instead of the app's engine."""

    @asynccontextmanager
    async def factory() -> AsyncIterator[AppSession]:
        yield db_session

    monkeypatch.setattr(facts_module, "get_sessionmaker", lambda: factory)


async def facts(session: AppSession, table: Table) -> list[dict[str, Any]]:
    """The game's facts by seat, without the surrogate id."""
    rows = await session.execute(
        select(GameSeatFact)
        .where(GameSeatFact.game_id == table.game_id)
        .order_by(GameSeatFact.seat)
        .execution_options(populate_existing=True)
    )
    columns = [c.key for c in GameSeatFact.__table__.columns if c.key != "id"]
    return [{key: getattr(row, key) for key in columns} for row in rows.scalars()]


async def refresh(table: Table) -> int:
    count: int = await run_job_in_process(JOB, game_id=str(table.game_id))
    return count


async def confirm(
    host: Socket,
    client: httpx.AsyncClient,
    table: Table,
    *,
    places: dict[int, int] | None = None,
) -> None:
    summary = (await client.get(summary_url(table), headers=table.host_headers)).json()
    if places:
        summary["seats"] = [{**s, "placement": places[s["seat"]]} for s in summary["seats"]]
    changes = {} if summary["no_winner"] else {"win_condition": "combo"}
    await play(host, table, "game_ended", confirmation(summary, **changes))


async def play_game(
    session: AppSession,
    client: httpx.AsyncClient,
    app: FastAPI,
    *,
    concede: tuple[int, ...],
    draw: bool = False,
    places: dict[int, int] | None = None,
) -> Table:
    """A finished 4-player game: a registered host in seat 1 and three guests."""
    table, _ = await lobby(session, client, app, 3)
    async with connect(app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        assert (await reply(host, start_event(table, first_seat=2)))["type"] == "ack"
        for seat in concede:
            await play(host, table, "player_conceded", {"seat": seat})
        if draw:
            await play(host, table, "game_end_requested", {"no_winner": True})
        await confirm(host, client, table, places=places)
    return table


async def test_a_saved_4_player_game_has_4_complete_rows_with_the_final_seat_order(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table, _ = await lobby(db_session, client, api_app, 3)
    owner_id, _, _ = await make_user(db_session)
    deck = await create(db_session, DeckFactory, owner_id=owner_id)
    version = await create(db_session, DeckVersionFactory, deck_id=deck.id)
    tymna = await create(db_session, CardFactory, color_identity=["B", "W"])
    kraum = await create(db_session, CardFactory, color_identity=["U", "R"])
    golem = await create(db_session, CardFactory, color_identity=[])
    partners = [
        {"card_id": str(kraum.oracle_id), "name": kraum.name},
        {"card_id": str(tymna.oracle_id), "name": tymna.name},
    ]
    await append(
        db_session,
        table,
        "deck_assigned",
        {"seat": 1, "deck_version_id": str(version.id), "commanders": partners},
    )
    colorless = [{"card_id": str(golem.oracle_id), "name": golem.name}]
    await append(db_session, table, "commanders_set", {"seat": 2, "commanders": colorless})
    named = [{"card_id": None, "name": "Home Brew"}]
    await append(db_session, table, "commanders_set", {"seat": 3, "commanders": named})
    async with connect(api_app, f"/ws/games/{table.game_id}") as host:
        await enter(host, token_of(table))
        assert (await reply(host, start_event(table, first_seat=1)))["type"] == "ack"
        await play(host, table, "seat_moved", {"from": 2, "to": 4, "correction": True})
        for seat in (2, 3, 4):
            await play(host, table, "player_conceded", {"seat": seat})
        await confirm(host, client, table)

    assert await refresh(table) == 4

    rows = await facts(db_session, table)
    game = await game_of(db_session, table)
    taken = await seats_of(db_session, table.game_id)
    assert [r["seat"] for r in rows] == [1, 2, 3, 4]
    assert [r["player_id"] for r in rows] == [s.player_id for s in taken]
    assert [r["is_guest"] for r in rows] == [False, True, True, True]
    assert [r["seat_position"] for r in rows] == [1, 4, 3, 2]  # after the correction
    assert [r["placement"] for r in rows] == [1, 4, 3, 2]
    assert [(r["result"], r["won"], r["drew"]) for r in rows] == [
        ("win", True, False),
        *[("loss", False, False)] * 3,
    ]
    assert (rows[0]["deck_id"], rows[0]["deck_version_id"]) == (deck.id, version.id)
    assert (rows[1]["deck_id"], rows[1]["deck_version_id"]) == (None, None)
    assert rows[0]["commander_key"] == "+".join(
        sorted([str(kraum.oracle_id), str(tymna.oracle_id)])
    )
    assert rows[2]["commander_key"] == "name:home brew"
    assert [r["color_identity"] for r in rows] == ["WUBR", "C", "", ""]
    for row in rows:
        assert row["playgroup_id"] == table.playgroup_id
        assert (row["pod_size"], row["no_winner"]) == (4, False)
        assert (row["round_count"], row["duration_seconds"]) == (
            game.round_count,
            game.duration_seconds,
        )
        assert row["started_at"] is not None
        assert row["started_at"] <= row["ended_at"] == game.ended_at
        assert (
            row["starting_life"],
            row["commander_damage_threshold"],
            row["poison_threshold"],
        ) == (40, 21, 10)


async def test_a_full_draw_ranks_survivors_first_and_keeps_the_eliminated_as_losses(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table = await play_game(db_session, client, api_app, concede=(3, 4), draw=True)
    await refresh(table)
    assert [
        (r["placement"], r["result"], r["won"], r["drew"], r["no_winner"])
        for r in await facts(db_session, table)
    ] == [
        (1, "draw", False, True, True),
        (1, "draw", False, True, True),
        (4, "loss", False, False, True),
        (3, "loss", False, False, True),
    ]


async def test_shared_placements_give_one_winner_and_no_draw(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    places = {1: 1, 2: 2, 3: 3, 4: 3}
    table = await play_game(db_session, client, api_app, concede=(3, 4, 2), places=places)
    await refresh(table)
    rows = await facts(db_session, table)
    assert [r["placement"] for r in rows] == [1, 2, 3, 3]
    assert [r["won"] for r in rows] == [True, False, False, False]
    assert not any(r["drew"] for r in rows)


async def test_running_again_and_rebuilding_give_the_same_rows_without_duplicates(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    first = await play_game(db_session, client, api_app, concede=(2, 3, 4))
    second = await play_game(db_session, client, api_app, concede=(3, 4), draw=True)
    for table in (first, second):
        await refresh(table)
    incremental = [await facts(db_session, t) for t in (first, second)]
    await refresh(first)
    assert await facts(db_session, first) == incremental[0]

    @asynccontextmanager
    async def factory() -> AsyncIterator[AppSession]:
        yield db_session

    out = io.StringIO()
    code = await run(["rebuild-stats"], session_factory=factory, stdout=out)
    assert (code, out.getvalue()) == (0, "Rebuilt 8 seat facts from 2 games.\n")
    assert [await facts(db_session, t) for t in (first, second)] == incremental
    report = await stats_services.rebuild_stats(factory, batch_size=1)
    assert (report.games, report.rows, report.failed) == (2, 8, ())
    assert [await facts(db_session, t) for t in (first, second)] == incremental


async def test_changed_results_replace_the_rows(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    table = await play_game(db_session, client, api_app, concede=(2, 3, 4))
    await refresh(table)
    rows = await seats_of(db_session, table.game_id)
    rows[0].placement, rows[0].result = 2, "loss"
    rows[1].placement, rows[1].result = 1, "win"
    await db_session.commit()
    await refresh(table)
    assert [(r["seat"], r["won"]) for r in await facts(db_session, table)] == [
        (1, False),
        (2, True),
        (3, False),
        (4, False),
    ]


async def test_abandoned_and_unfinished_games_have_no_rows_until_they_finish(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    enqueued: list[tuple[str, dict[str, Any]]],
) -> None:
    unfinished, _ = await lobby(db_session, client, api_app, 1)
    assert await refresh(unfinished) == 0
    assert await facts(db_session, unfinished) == []

    table = await play_game(db_session, client, api_app, concede=(2, 3, 4))
    await refresh(table)
    game = await game_of(db_session, table)
    game.status = "abandoned"
    await db_session.commit()
    # The rebuild also removes the rows of a game that no longer counts.
    report = await stats_services.rebuild_stats(facts_module.get_sessionmaker())
    assert report.rows == 0
    assert await facts(db_session, table) == []
    game.status = "finished"  # resumed and finished
    await db_session.commit()
    assert await refresh(table) == 4


async def test_unknown_game_is_a_no_op(db_session: AppSession) -> None:
    assert await run_job_in_process(JOB, game_id=str(uuid4())) == 0


async def test_a_save_without_a_worker_succeeds_and_the_job_runs_when_one_starts(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    db_session: AppSession,
    job_queue: JobQueue,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def skip(**_: Any) -> None:
        return None

    monkeypatch.setattr(system_services, "record_job_run", skip)
    table = await play_game(db_session, client, api_app, concede=(2, 3, 4))
    assert (await game_of(db_session, table)).status == "finished"
    assert await facts(db_session, table) == []
    pool = await jobs.get_jobs_pool()
    assert await pool.zcard(job_queue.name) == 2  # stats and leagues, both waiting

    worker = make_drain_worker(job_queue.name, get_settings())
    try:
        await asyncio.wait_for(worker.async_run(), 30)
    finally:
        await worker.pool.aclose()
    rows = await facts(db_session, table)
    assert [UUID(str(r["game_id"])) for r in rows] == [table.game_id] * 4
