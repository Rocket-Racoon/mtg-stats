"""Which loaded sync runs still owe their follow-up jobs.

The mark is committed with the data, so follow-ups that could not be enqueued (Redis down, a
killed worker) are found again by the next sync, even one that finds the files unchanged.
"""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.cards import repository

FOLLOW_UPS_PENDING = "follow_ups_pending"
"""Key in ``CardSyncRun.counts``."""


async def runs_awaiting_follow_ups(session: AsyncSession) -> list[UUID]:
    """Ids of the successful runs whose follow-ups were not enqueued yet, oldest first."""
    return [run.id for run in await repository.runs_with_flag(session, FOLLOW_UPS_PENDING)]


async def mark_follow_ups_enqueued(session: AsyncSession, run_ids: Collection[UUID]) -> None:
    """Record that the follow-ups of these runs are enqueued (never commits)."""
    for run_id in run_ids:
        run = await repository.get_sync_run(session, run_id)
        if run is not None:
            run.counts = {**run.counts, FOLLOW_UPS_PENDING: False}
