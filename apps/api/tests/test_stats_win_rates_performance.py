"""S-7.1.2: with 10,000 games of 2-8 seats every grouping answers in under 300 ms at p95."""

import time
from datetime import timedelta
from random import Random
from uuid import UUID

import factory
import httpx
import pytest
from sqlalchemy import insert, text

from app.core.db import AppSession
from app.core.ids import uuid7
from app.games.models import Game
from app.stats.models import GameSeatFact
from tests.factories import (
    BaseFactory,
    CardFactory,
    DeckFactory,
    GuestPlayerFactory,
    create_batch,
)
from tests.test_games_history_acceptance import NOW, make_group

pytestmark = [pytest.mark.slow, pytest.mark.usefixtures("app_schema")]

GAMES = 10_000
RUNS = 20
LIMIT_SECONDS = 0.3


class SeatFactFactory(BaseFactory):
    """A losing seat of a finished game; pass the game's ids, seat and grouped values."""

    class Meta:
        model = dict

    id = factory.LazyFunction(uuid7)
    is_guest = True
    deck_version_id = None
    color_identity = "G"
    placement = 2
    result = "loss"
    won = False
    drew = False
    no_winner = False
    round_count = 9
    duration_seconds = 3600
    started_at = None
    starting_life = 40
    commander_damage_threshold = 21
    poison_threshold = 10
    seat_position = factory.SelfAttribute("seat")


async def _fill(session: AppSession, playgroup_id: UUID, owner_id: UUID) -> None:
    random = Random(712)  # noqa: S311
    players = [p.id for p in await create_batch(session, GuestPlayerFactory, 60)]
    decks = [d.id for d in await create_batch(session, DeckFactory, 200, owner_id=owner_id)]
    cards = [str(c.oracle_id) for c in await create_batch(session, CardFactory, 150)]
    games, facts = [], []
    for n in range(GAMES):
        game_id, ended_at = uuid7(), NOW - timedelta(hours=n)
        games.append(
            {"id": game_id, "playgroup_id": playgroup_id, "state": {}, "status": "finished"}
        )
        pod = random.randint(2, 8)
        for number, player_id in enumerate(random.sample(players, pod), start=1):
            winner = number == 1
            facts.append(
                SeatFactFactory.build(
                    game_id=game_id,
                    playgroup_id=playgroup_id,
                    ended_at=ended_at,
                    seat=number,
                    player_id=player_id,
                    deck_id=random.choice(decks),
                    commander_key=random.choice(cards),
                    pod_size=pod,
                    placement=1 if winner else 2,
                    result="win" if winner else "loss",
                    won=winner,
                )
            )
    await session.execute(insert(Game), games)
    await session.execute(insert(GameSeatFact), facts)
    await session.execute(text("ANALYZE game_seat_facts"))
    await session.commit()


async def test_p95_is_under_300_ms_for_every_grouping(
    client: httpx.AsyncClient, db_session: AppSession
) -> None:
    group = await make_group(db_session)
    await _fill(db_session, group.playgroup_id, group.user_id)

    for group_by in ("player", "deck", "commander"):
        params = {"group_by": group_by, "playgroup_id": str(group.playgroup_id)}
        timings = []
        for run in range(RUNS + 1):
            started = time.perf_counter()
            response = await client.get(
                "/api/v1/stats/win-rates", params=params, headers=group.headers
            )
            elapsed = time.perf_counter() - started
            assert response.status_code == 200, response.text
            assert response.json()["items"]
            if run:  # the first request warms the statement cache
                timings.append(elapsed)
        p95 = sorted(timings)[int(RUNS * 0.95) - 1]
        assert p95 < LIMIT_SECONDS, f"{group_by}: p95 {p95 * 1000:.0f} ms"
