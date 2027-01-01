"""Public interface of the ``decks`` domain; other code imports only from here."""

# ``decks.models`` has foreign keys to tables of ``cards`` and ``identity``.
import app.cards.services
import app.identity.services  # noqa: F401
from app.decks.models import DeckBoard, DeckSource
from app.decks.services.deck_sites import (
    ArchidektUrlError,
    DeckFetched,
    DeckFetchFailed,
    DeckFetchFailure,
    DeckFetchResult,
    DeckSiteClient,
    DeckSiteHostError,
    SiteConfig,
    archidekt_deck_url,
    default_sites,
    fetch_archidekt_deck,
    parse_archidekt_url,
)
from app.decks.services.text_parser import (
    Board,
    ParsedDecklist,
    ParsedLine,
    UnparsedLine,
    parse_decklist,
)
from app.decks.services.versions import (
    CardInput,
    VersionImmutableError,
    create_deck,
    deck_ids_for_versions,
    deck_names,
    mark_version_used,
    replace_version_cards,
    save_version,
)

__all__ = [
    "ArchidektUrlError",
    "Board",
    "CardInput",
    "DeckBoard",
    "DeckFetchFailed",
    "DeckFetchFailure",
    "DeckFetchResult",
    "DeckFetched",
    "DeckSiteClient",
    "DeckSiteHostError",
    "DeckSource",
    "ParsedDecklist",
    "ParsedLine",
    "SiteConfig",
    "UnparsedLine",
    "VersionImmutableError",
    "archidekt_deck_url",
    "create_deck",
    "deck_ids_for_versions",
    "deck_names",
    "default_sites",
    "fetch_archidekt_deck",
    "mark_version_used",
    "parse_archidekt_url",
    "parse_decklist",
    "replace_version_cards",
    "save_version",
]
