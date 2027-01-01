"""``workflows.scryfall_daily_sync``: sync the card data, then enqueue the follow-ups.

The follow-ups are enqueued by name after the sync has committed (architecture §4.3).
"""

from typing import Any

from app.cards.services import run_bulk_sync
from app.core.jobs import enqueue


async def scryfall_daily_sync_job(ctx: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Run the bulk sync; when oracle cards were loaded, ask for decks and brackets to re-check."""
    result = await run_bulk_sync(force=force)
    if result.oracle_run_id is None and result.default_run_id is None:
        return {"status": "unchanged"}
    if result.oracle_run_id is not None:
        await enqueue("decks.revalidate_all", sync_run_id=str(result.oracle_run_id))
        await enqueue("brackets.check_game_changers")
    return {
        "status": "loaded",
        "sync_run_id": str(result.oracle_run_id) if result.oracle_run_id else None,
        "cards": result.cards.counts if result.cards else None,
        "printings": result.printing_counts,
    }
