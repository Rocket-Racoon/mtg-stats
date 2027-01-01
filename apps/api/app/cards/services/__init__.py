"""Public interface of the ``cards`` domain; other code imports only from here."""

from app.cards.services.bulk_download import (
    BulkDownload,
    BulkDownloadError,
    BulkFileInfo,
    fetch_bulk_index,
    open_bulk_file,
)
from app.cards.services.bulk_load import Mapper, StageResult, stage_file
from app.cards.services.bulk_reader import BulkReadError, iter_bulk_objects
from app.cards.services.bulk_sync import (
    BulkSyncResult,
    CardMergeResult,
    load_cards,
    load_printings,
    run_bulk_sync,
)
from app.cards.services.follow_ups import mark_follow_ups_enqueued, runs_awaiting_follow_ups
from app.cards.services.queries import (
    CardInfo,
    PrintingInfo,
    find_cards_by_names,
    game_changer_oracle_ids,
    get_card,
    get_card_names,
    get_color_identities,
    get_printing,
    legality_changes_since,
    list_printings,
)
from app.cards.services.sample import load_sample_cards

__all__ = [
    "BulkDownload",
    "BulkDownloadError",
    "BulkFileInfo",
    "BulkReadError",
    "BulkSyncResult",
    "CardInfo",
    "CardMergeResult",
    "Mapper",
    "PrintingInfo",
    "StageResult",
    "fetch_bulk_index",
    "find_cards_by_names",
    "game_changer_oracle_ids",
    "get_card",
    "get_card_names",
    "get_color_identities",
    "get_printing",
    "iter_bulk_objects",
    "legality_changes_since",
    "list_printings",
    "load_cards",
    "load_printings",
    "load_sample_cards",
    "mark_follow_ups_enqueued",
    "open_bulk_file",
    "run_bulk_sync",
    "runs_awaiting_follow_ups",
    "stage_file",
]
