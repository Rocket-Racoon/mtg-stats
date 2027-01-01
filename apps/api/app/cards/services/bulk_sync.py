"""The bulk sync: download what changed, load it and merge it in one transaction.

Oracle cards first (S-3.1.5), then printings (S-3.1.6), so a printing always finds its card.
"""

import logging
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.cards import repository, staging
from app.cards.models import Card, Printing
from app.cards.scryfall_client import ScryfallClient
from app.cards.services.bulk_download import (
    BulkDownload,
    SessionFactory,
    fetch_bulk_index,
    open_bulk_file,
)
from app.cards.services.bulk_load import stage_file
from app.cards.services.bulk_reader import BulkReadError
from app.cards.services.card_mapping import CARD_COLUMNS, card_row
from app.cards.services.follow_ups import FOLLOW_UPS_PENDING
from app.cards.services.printing_mapping import PRINTING_COLUMNS, printing_row
from app.core.config import get_settings
from app.core.db import get_sessionmaker

logger = logging.getLogger("app.cards.bulk_sync")

CARDS = staging.Target(Card.__table__, "oracle_id", CARD_COLUMNS)  # type: ignore[arg-type]
PRINTINGS = staging.Target(Printing.__table__, "id", PRINTING_COLUMNS)  # type: ignore[arg-type]


@dataclass(frozen=True)
class CardMergeResult:
    """What loading one ``oracle_cards`` file did."""

    counts: dict[str, Any]
    commander_legality_changed: tuple[UUID, ...]
    game_changer_changed: tuple[UUID, ...]


@dataclass(frozen=True)
class BulkSyncResult:
    """The outcome of one sync; a run id is None when that file was unchanged."""

    oracle_run_id: UUID | None = None
    cards: CardMergeResult | None = None
    default_run_id: UUID | None = None
    printing_counts: dict[str, int] | None = None


async def load_cards(
    session: AsyncSession, path: Path, *, mark_missing: bool = True
) -> CardMergeResult:
    """Load an ``oracle_cards`` file into ``cards`` in the caller's transaction; never commits.

    ``mark_missing`` sets ``missing_since`` on cards the file no longer has; pass False for a
    partial file.

    Raises:
        BulkReadError: when the file cannot be read or holds no card.
    """
    staged = await stage_file(
        session, CARDS, path, card_row, batch_size=get_settings().card_sync_batch_size
    )
    distinct = await staging.count_keys(session, CARDS)
    if distinct == 0:
        raise BulkReadError(0, "the file holds no card")
    legality = await staging.changed_keys(
        session, CARDS, lambda columns: columns.legalities["commander"].astext
    )
    game_changer = await staging.changed_keys(session, CARDS, lambda columns: columns.game_changer)
    layouts = await staging.count_by(session, CARDS, "layout")
    merged = await staging.merge(session, CARDS)
    missing = await staging.mark_missing(session, CARDS) if mark_missing else 0
    await staging.drop(session, CARDS)
    counts = {
        "objects": staged.objects,
        "skipped": staged.skipped,
        "duplicates": staged.objects - staged.skipped - distinct,
        "inserted": merged.inserted,
        "updated": merged.updated,
        "missing": missing,
        "layouts": layouts,
    }
    return CardMergeResult(counts, tuple(legality), tuple(game_changer))


async def load_printings(session: AsyncSession, path: Path) -> dict[str, int]:
    """Load a ``default_cards`` file into ``printings`` in the caller's transaction.

    A printing whose card is not in ``cards`` is skipped, counted and logged. Never commits.
    """
    staged = await stage_file(
        session, PRINTINGS, path, printing_row, batch_size=get_settings().card_sync_batch_size
    )
    orphans = await staging.delete_orphans(
        session, PRINTINGS, "oracle_id", Card.oracle_id.expression
    )
    await staging.free_unique_values(
        session, PRINTINGS, ("set_code", "collector_number", "lang"), "collector_number"
    )
    merged = await staging.merge(session, PRINTINGS)
    await staging.drop(session, PRINTINGS)
    skipped = staged.skipped + orphans
    if skipped:
        logger.warning("card sync skipped %d printings whose card is not in cards", skipped)
    return {
        "objects": staged.objects,
        "skipped": skipped,
        "inserted": merged.inserted,
        "updated": merged.updated,
    }


async def _merge_files(
    session: AsyncSession, oracle: BulkDownload | None, default: BulkDownload | None
) -> BulkSyncResult:
    cards = printing_counts = None
    if oracle is not None:
        cards = await load_cards(session, oracle.path)
        await oracle.mark_success(session, {**cards.counts, FOLLOW_UPS_PENDING: True})
        await repository.set_run_changes(
            session,
            oracle.run_id,
            commander_legality_changed=cards.commander_legality_changed,
            game_changer_changed=cards.game_changer_changed,
        )
    if default is not None:
        printing_counts = await load_printings(session, default.path)
        await default.mark_success(session, printing_counts)
    return BulkSyncResult(
        oracle.run_id if oracle else None,
        cards,
        default.run_id if default else None,
        printing_counts,
    )


async def run_bulk_sync(
    *,
    tracked_printing_ids: Collection[UUID] = (),
    force: bool = False,
    client: ScryfallClient | None = None,
    session_factory: SessionFactory | None = None,
    temp_dir: str | Path | None = None,
) -> BulkSyncResult:
    """Download the changed bulk files and merge them, with one commit at the end.

    ``force`` loads unchanged files too. ``tracked_printing_ids`` is for the price snapshots of
    S-3.4 and is not used yet. Any failure leaves ``cards`` and ``printings`` unchanged and the
    runs ``failed``.
    """
    factory = session_factory or get_sessionmaker()
    if client is None:
        async with ScryfallClient() as own:
            return await run_bulk_sync(
                tracked_printing_ids=tracked_printing_ids,
                force=force,
                client=own,
                session_factory=factory,
                temp_dir=temp_dir,
            )
    files = await fetch_bulk_index(client, session_factory=factory)
    async with (
        open_bulk_file(
            client, files["oracle_cards"], force=force, session_factory=factory, temp_dir=temp_dir
        ) as oracle,
        open_bulk_file(
            client, files["default_cards"], force=force, session_factory=factory, temp_dir=temp_dir
        ) as default,
    ):
        if oracle is None and default is None:
            return BulkSyncResult()
        async with factory() as session:
            result = await _merge_files(session, oracle, default)
            await session.commit()
    logger.info(
        "card sync loaded: cards=%s printings=%s",
        result.cards.counts if result.cards else None,
        result.printing_counts,
    )
    return result
