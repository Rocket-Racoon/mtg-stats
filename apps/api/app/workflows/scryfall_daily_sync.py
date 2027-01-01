"""``workflows.scryfall_daily_sync``: sync the card data, then enqueue the follow-ups.

The follow-ups are enqueued by name after the sync has committed (architecture §4.3). A loaded
run stays marked until they are enqueued, so a retry or a later sync sends them.
"""

from typing import Any

from app.cards.services import (
    mark_follow_ups_enqueued,
    run_bulk_sync,
    runs_awaiting_follow_ups,
)
from app.core.db import get_sessionmaker
from app.core.jobs import RetryableJobError, enqueue


async def _enqueue_follow_ups() -> None:
    async with get_sessionmaker()() as session:
        pending = await runs_awaiting_follow_ups(session)
    if not pending:
        return
    try:
        # The oldest pending run: legality changes are read from it onwards.
        await enqueue("decks.revalidate_all", sync_run_id=str(pending[0]))
        await enqueue("brackets.check_game_changers")
    except Exception as exc:
        raise RetryableJobError(f"could not enqueue the follow-ups: {type(exc).__name__}") from exc
    async with get_sessionmaker()() as session:
        await mark_follow_ups_enqueued(session, pending)
        await session.commit()


async def scryfall_daily_sync_job(ctx: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Run the bulk sync, then ask decks and brackets to re-check what any loaded run changed."""
    result = await run_bulk_sync(force=force)
    await _enqueue_follow_ups()
    if result.oracle_run_id is None and result.default_run_id is None:
        return {"status": "unchanged"}
    return {
        "status": "loaded",
        "sync_run_id": str(result.oracle_run_id) if result.oracle_run_id else None,
        "cards": result.cards.counts if result.cards else None,
        "printings": result.printing_counts,
    }
