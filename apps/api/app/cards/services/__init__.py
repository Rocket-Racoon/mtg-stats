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
from app.cards.services.queries import (
    CardInfo,
    PrintingInfo,
    find_cards_by_names,
    get_card,
    get_card_names,
    get_color_identities,
    get_printing,
    list_printings,
)

__all__ = [
    "BulkDownload",
    "BulkDownloadError",
    "BulkFileInfo",
    "BulkReadError",
    "CardInfo",
    "Mapper",
    "PrintingInfo",
    "StageResult",
    "fetch_bulk_index",
    "find_cards_by_names",
    "get_card",
    "get_card_names",
    "get_color_identities",
    "get_printing",
    "iter_bulk_objects",
    "list_printings",
    "open_bulk_file",
    "stage_file",
]
