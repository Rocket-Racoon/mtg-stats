"""Load the small sample card set (S-3.1.8) through the same parser and merge as the sync.

The files are rebuilt by ``app.scripts.build_sample_cards``. No sync run is recorded, so the next
real sync is not affected, and nothing is marked missing.
"""

from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.cards.services.bulk_sync import load_cards, load_printings

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


async def load_sample_cards(session: AsyncSession) -> tuple[int, int]:
    """Upsert the sample in the caller's transaction; never commits.

    Returns how many card and printing objects the sample holds.
    """
    cards = await load_cards(session, SAMPLE_DIR / "oracle_cards.jsonl.gz", mark_missing=False)
    printings = await load_printings(session, SAMPLE_DIR / "default_cards.jsonl.gz")
    return int(cards.counts["objects"]), printings["objects"]
