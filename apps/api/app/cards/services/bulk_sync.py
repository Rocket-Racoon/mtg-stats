"""The bulk sync: download what changed, load it and merge it in one transaction (S-3.1.5)."""

import logging
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.cards import repository, staging
from app.cards.models import Card
from app.cards.scryfall_client import ScryfallClient
from app.cards.services.bulk_download import SessionFactory, fetch_bulk_index, open_bulk_file
from app.cards.services.bulk_load import stage_file
from app.cards.services.bulk_reader import BulkReadError
from app.cards.services.card_mapping import CARD_COLUMNS, card_row
from app.cards.services.follow_ups import FOLLOW_UPS_PENDING
from app.core.config import get_settings
from app.core.db import get_sessionmaker

logger = logging.getLogger("app.cards.bulk_sync")

CARDS = staging.Target(Card.__table__, "oracle_id", CARD_COLUMNS)  # type: ignore[arg-type]


@dataclass(frozen=True)
class CardMergeResult:
    """What loading one ``oracle_cards`` file did."""

    counts: dict[str, Any]
    commander_legality_changed: tuple[UUID, ...]
    game_changer_changed: tuple[UUID, ...]


@dataclass(frozen=True)
class BulkSyncResult:
    """The outcome of one sync; ``oracle_run_id`` is None when the oracle file was unchanged."""

    oracle_run_id: UUID | None = None
    cards: CardMergeResult | None = field(default=None)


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


async def run_bulk_sync(
    *,
    tracked_printing_ids: Collection[UUID] = (),
    force: bool = False,
    client: ScryfallClient | None = None,
    session_factory: SessionFactory | None = None,
    temp_dir: str | Path | None = None,
) -> BulkSyncResult:
    """Download the changed bulk files and merge them, with one commit at the end.

    ``force`` loads an unchanged file too. ``tracked_printing_ids`` is for the price snapshots of
    S-3.4 and is not used yet. Any failure leaves ``cards`` unchanged and the run ``failed``.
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
    files = await fetch_bulk_index(client, kinds=("oracle_cards",), session_factory=factory)
    async with open_bulk_file(
        client, files["oracle_cards"], force=force, session_factory=factory, temp_dir=temp_dir
    ) as oracle:
        if oracle is None:
            return BulkSyncResult()
        async with factory() as session:
            result = await load_cards(session, oracle.path)
            await oracle.mark_success(session, {**result.counts, FOLLOW_UPS_PENDING: True})
            await repository.set_run_changes(
                session,
                oracle.run_id,
                commander_legality_changed=result.commander_legality_changed,
                game_changer_changed=result.game_changer_changed,
            )
            await session.commit()
    logger.info("card sync loaded oracle_cards: %s", result.counts)
    return BulkSyncResult(oracle.run_id, result)
