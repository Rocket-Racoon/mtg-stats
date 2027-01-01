"""Delivery of ``stats.refresh_game_stats`` (S-7.1.1): queue expiry, retries and the game lock.

The lock test needs two real transactions, so it uses a throwaway migrated database.
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core import db
from app.core import jobs as core_jobs
from app.games.models import GameSeat
from app.stats import services as stats_services
from app.stats.models import GameSeatFact
from app.stats.services import facts as facts_module
from tests.factories import GameFactory, PlaygroupFactory, create
from tests.jobs import JobQueue
from tests.migration_support import alembic_config, temporary_database


async def test_a_queued_job_outlives_a_week_without_a_worker(job_queue: JobQueue) -> None:
    job_id = await core_jobs.enqueue(
        "stats.refresh_game_stats", _job_id=job_queue.job_id("ttl"), game_id=str(uuid4())
    )
    pool = await core_jobs.get_jobs_pool()

    ttl_ms = await pool.pttl(f"arq:job:{job_id}")

    week_ms = 7 * 24 * 3600 * 1000
    assert week_ms - 60_000 < ttl_ms <= week_ms


@pytest.mark.parametrize("error", [OperationalError, InterfaceError])
async def test_a_lost_database_connection_is_retried(
    error: type[OperationalError] | type[InterfaceError], monkeypatch: pytest.MonkeyPatch
) -> None:
    @asynccontextmanager
    async def unreachable() -> AsyncIterator[None]:
        raise error("SELECT 1", None, Exception("connection is closed"))
        yield

    monkeypatch.setattr(facts_module, "get_sessionmaker", lambda: unreachable)

    with pytest.raises(core_jobs.RetryableJobError):
        await facts_module.refresh_game_stats_job({}, str(uuid4()))


@pytest.fixture
def migrated_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A throwaway database at head, always dropped."""
    with temporary_database(monkeypatch) as url:
        db.get_sessionmaker.cache_clear()
        db.get_engine.cache_clear()
        command.upgrade(alembic_config(), "head")
        try:
            yield url
        finally:
            db.get_sessionmaker.cache_clear()
            db.get_engine.cache_clear()


async def _finished_game() -> UUID:
    async with db.get_sessionmaker()() as session:
        group = await create(session, PlaygroupFactory)
        game = await create(
            session,
            GameFactory,
            playgroup_id=group.id,
            status="finished",
            ended_at=datetime.now(UTC),
            round_count=3,
            duration_seconds=60,
        )
        session.add_all(
            GameSeat(game_id=game.id, seat=n, placement=n, result=result, seat_position=n)
            for n, result in ((1, "win"), (2, "loss"))
        )
        await session.commit()
    return game.id


async def test_a_second_refresh_of_a_game_waits_for_the_first(migrated_url: str) -> None:
    probe = create_async_engine(migrated_url, poolclass=NullPool)
    waiting = text(
        "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
        "WHERE l.locktype = 'advisory' AND NOT l.granted AND a.datname = current_database()"
    )
    try:
        game_id = await _finished_game()
        async with db.get_sessionmaker()() as first:
            assert await stats_services.refresh_game_facts(first, game_id) == 2
            second = asyncio.create_task(facts_module.refresh_game_stats_job({}, str(game_id)))
            async with asyncio.timeout(20):
                while True:
                    async with probe.connect() as connection:
                        if (await connection.execute(waiting)).scalar_one():
                            break
                    assert not second.done(), "the second refresh did not wait for the lock"
                    await asyncio.sleep(0.05)
            await first.commit()
        assert await asyncio.wait_for(second, 20) == 2
        async with db.get_sessionmaker()() as session:
            seats = (await session.scalars(select(GameSeatFact.seat))).all()
        assert sorted(seats) == [1, 2]
    finally:
        await probe.dispose()
        await db.dispose_engine()
