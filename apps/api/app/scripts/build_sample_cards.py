"""Rebuild the sample bulk files of ``sync-cards --sample`` (S-3.1.8) from Scryfall's API.

Run from ``apps/api`` with a dev environment (Redis is needed for the shared rate limiter):
``uv run python -m app.scripts.build_sample_cards``. It makes a few dozen search calls; it never
downloads a bulk file. The output is gzipped JSON Lines in the shape of Scryfall's
``oracle_cards`` and ``default_cards`` files, trimmed to the fields the sync reads.
"""

import asyncio
import gzip
import json
import logging
import sys
from pathlib import Path
from typing import Any

from app.cards.scryfall_client import ScryfallClient

logger = logging.getLogger("app.scripts.build_sample_cards")

OUTPUT_DIR = Path(__file__).resolve().parents[1] / "cards" / "sample_data"
SEARCH_PAUSE_SECONDS = 0.6  # Scryfall allows about two searches a second

NAMED = (
    "Sol Ring",
    "Arcane Signet",
    "Command Tower",
    "Relentless Rats",
    "Delver of Secrets",
    "Malakir Rebirth",
    "Fire // Ice",
    "Bonecrusher Giant",
    "Thrasios, Triton Hero",
    "Tymna the Weaver",
    "Wilson, Refined Grizzly",
    "Raised by Giants",
    "Black Lotus",
    "Rhystic Study",
)
QUERIES: tuple[tuple[str, int], ...] = (
    ("layout:reversible_card", 3),
    ("is:token layout:token", 6),
    ("layout:double_faced_token", 2),
    ("layout:emblem", 3),
    ("layout:art_series", 3),
    ("is:oversized", 3),
    ("banned:commander", 5),
    ("is:gamechanger", 8),
    ("c=w f:commander", 45),
    ("c=u f:commander", 45),
    ("c=b f:commander", 45),
    ("c=r f:commander", 45),
    ("c=g f:commander", 45),
    ("c=c f:commander -t:land", 25),
    ("c>=2 f:commander", 20),
)
EXTRA_PRINTINGS: tuple[tuple[str, int], ...] = (
    ("Sol Ring", 8),
    ("Relentless Rats", 5),
    ("Command Tower", 5),
)

CARD_KEYS = (
    "id", "oracle_id", "name", "mana_cost", "cmc", "type_line", "oracle_text", "colors",
    "color_identity", "color_indicator", "keywords", "layout", "legalities", "game_changer",
    "oversized", "reserved", "power", "toughness", "loyalty", "defense", "image_uris", "set",
    "set_name", "collector_number", "rarity", "lang", "released_at", "finishes", "digital",
)  # fmt: skip
FACE_KEYS = (
    "oracle_id", "name", "mana_cost", "cmc", "type_line", "oracle_text", "colors",
    "color_indicator", "power", "toughness", "loyalty", "defense", "image_uris",
)  # fmt: skip


def _trim(card: dict[str, Any]) -> dict[str, Any]:
    trimmed = {key: card[key] for key in CARD_KEYS if key in card}
    if "card_faces" in card:
        trimmed["card_faces"] = [
            {key: face[key] for key in FACE_KEYS if key in face} for face in card["card_faces"]
        ]
    return trimmed


def _oracle_id(card: dict[str, Any]) -> str:
    return str(card.get("oracle_id") or card["card_faces"][0]["oracle_id"])


async def _search(
    client: ScryfallClient, query: str, limit: int, *, unique: str = "cards"
) -> list[dict[str, Any]]:
    await asyncio.sleep(SEARCH_PAUSE_SECONDS)
    params = {"q": query, "unique": unique, "include_extras": "true", "order": "name"}
    page = await client.get_json("/cards/search", params)
    found: list[dict[str, Any]] = page["data"][:limit]
    logger.info("%s: %d", query, len(found))
    return found


async def collect() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(oracle_cards, default_cards)`` objects for the sample."""
    printings: dict[str, dict[str, Any]] = {}
    cards: dict[str, dict[str, Any]] = {}
    async with ScryfallClient() as client:
        queries = [(f'!"{name}"', 1) for name in NAMED] + list(QUERIES)
        for query, limit in queries:
            for card in await _search(client, query, limit):
                oracle_id = _oracle_id(card)
                # A reversible entry would lose to a plain one of the same card: keep it instead.
                if oracle_id not in cards or card["layout"] == "reversible_card":
                    cards[oracle_id] = card
        for card in cards.values():
            printings[card["id"]] = card
        for name, limit in EXTRA_PRINTINGS:
            for card in await _search(client, f'!"{name}" lang:en', limit, unique="prints"):
                printings[card["id"]] = card
    return (
        [_trim(card) for card in sorted(cards.values(), key=lambda c: c["id"])],
        [_trim(card) for card in sorted(printings.values(), key=lambda c: c["id"])],
    )


def write(path: Path, objects: list[dict[str, Any]]) -> None:
    """Write gzipped JSON Lines; the same objects always give the same bytes."""
    lines = "".join(
        json.dumps(o, ensure_ascii=False, separators=(",", ":")) + "\n" for o in objects
    )
    path.write_bytes(gzip.compress(lines.encode(), mtime=0))
    logger.info("%s: %d objects", path.name, len(objects))


def main() -> None:
    """Fetch the sample and replace the two files."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    oracle, default = asyncio.run(collect(), loop_factory=loop_factory)
    OUTPUT_DIR.mkdir(exist_ok=True)
    write(OUTPUT_DIR / "oracle_cards.jsonl.gz", oracle)
    write(OUTPUT_DIR / "default_cards.jsonl.gz", default)


if __name__ == "__main__":
    main()
