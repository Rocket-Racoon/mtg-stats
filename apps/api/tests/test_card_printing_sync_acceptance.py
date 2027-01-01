"""S-3.1.6 acceptance: printings, per-face images, default printing and one-transaction sync."""

import logging
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.cards.models import Card, CardSyncRun, Printing
from app.cards.services import BulkReadError, BulkSyncResult
from tests.test_card_sync_acceptance import (
    Factory,
    Scryfall,
    entry,
    factory,
    reversible,
    scryfall,
    sync,
    uid,
)

__all__ = ["factory", "scryfall"]  # fixtures shared with the oracle sync tests


def printing(number: int, card: int, **extra: Any) -> dict[str, Any]:
    return {
        **entry(card),
        "id": uid(number),
        "set": "tst",
        "set_name": "Test Set",
        "collector_number": str(number),
        "rarity": "rare",
        "lang": "en",
        "released_at": "2024-02-09",
        "finishes": ["nonfoil", "foil"],
        "image_uris": {"normal": f"https://cards.scryfall.io/{number}.jpg"},
        **extra,
    }


async def printings(factory: Factory) -> dict[str, Printing]:
    async with factory() as session:
        found = (await session.scalars(select(Printing))).all()
    return {str(p.id): p for p in found}


def counts(result: BulkSyncResult) -> dict[str, int]:
    assert result.printing_counts is not None
    return result.printing_counts


async def test_one_printing_per_id_linked_to_its_card_including_extras(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1, id=uid(12)), entry(2, layout="token")])
    back = printing(13, 1, oversized=True)
    scryfall.publish("default_cards", [printing(11, 1), printing(12, 1), back, printing(21, 2)])
    first = await sync(scryfall, factory)

    assert counts(first)["inserted"] == 4
    stored = await printings(factory)
    one = stored[uid(11)]
    assert (str(one.oracle_id), one.set_code, one.collector_number) == (uid(1), "tst", "11")
    assert str(one.released_at) == "2024-02-09"
    assert one.finishes == ["nonfoil", "foil"]
    assert one.image_uris == {"normal": "https://cards.scryfall.io/11.jpg"}
    assert stored[uid(13)].oversized
    async with factory() as session:
        card = await session.get_one(Card, UUID(uid(1)))
    assert str(card.default_printing_id) == uid(12)


async def test_a_double_faced_printing_holds_one_image_set_per_face(
    scryfall: Scryfall, factory: Factory
) -> None:
    faced = printing(
        31, 3, card_faces=[{"image_uris": {"normal": "a"}}, {"image_uris": {"normal": "b"}}]
    )
    del faced["image_uris"]
    mirrored = {**reversible(4), "id": uid(41), "set": "sld", "collector_number": "1"}
    scryfall.publish("oracle_cards", [entry(3), reversible(4)])
    scryfall.publish("default_cards", [faced, mirrored])
    await sync(scryfall, factory)
    stored = await printings(factory)
    assert stored[uid(31)].image_uris == {"faces": [{"normal": "a"}, {"normal": "b"}]}
    assert str(stored[uid(41)].oracle_id) == uid(4)


async def test_a_printing_without_its_card_is_skipped_counted_and_warned(
    scryfall: Scryfall, factory: Factory, caplog: pytest.LogCaptureFixture
) -> None:
    scryfall.publish("oracle_cards", [entry(1)])
    scryfall.publish("default_cards", [printing(11, 1), printing(99, 9)])
    with caplog.at_level(logging.WARNING, "app.cards.bulk_sync"):
        result = await sync(scryfall, factory)
    assert (counts(result)["skipped"], counts(result)["inserted"]) == (1, 1)
    assert "skipped 1 printings" in caplog.text


async def test_a_second_run_on_the_same_files_changes_no_printing(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1, id=uid(11))])
    scryfall.publish("default_cards", [printing(11, 1), printing(12, 1)])
    await sync(scryfall, factory)
    again = await sync(scryfall, factory, force=True)
    assert (counts(again)["inserted"], counts(again)["updated"]) == (0, 0)
    assert again.cards is not None
    assert again.cards.counts["updated"] == 0


async def test_swapped_and_reused_collector_numbers_do_not_break_the_sync(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1)])
    scryfall.publish("default_cards", [printing(1, 1), printing(2, 1), printing(3, 1)])
    await sync(scryfall, factory)
    # 1 and 2 swap numbers; a new id takes the number of 3, which leaves the file.
    swapped = [
        printing(1, 1, collector_number="2"),
        printing(2, 1, collector_number="1"),
        printing(4, 1, collector_number="3"),
    ]
    scryfall.publish("default_cards", swapped)
    result = await sync(scryfall, factory)
    stored = await printings(factory)
    assert (counts(result)["inserted"], counts(result)["updated"]) == (1, 2)
    assert [stored[uid(n)].collector_number for n in (1, 2, 4)] == ["2", "1", "3"]
    assert stored[uid(3)].collector_number.startswith("~")


async def test_a_bad_default_file_leaves_cards_and_printings_unchanged(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1)])
    scryfall.publish("default_cards", [printing(11, 1), {"id": "nope", "oracle_id": uid(1)}])
    with pytest.raises(BulkReadError, match="index 1"):
        await sync(scryfall, factory)
    assert await printings(factory) == {}
    async with factory() as session:
        assert (await session.scalars(select(Card))).all() == []
        runs = (await session.scalars(select(CardSyncRun))).all()
    assert {run.status for run in runs} == {"failed"}


async def test_only_a_changed_file_is_loaded(scryfall: Scryfall, factory: Factory) -> None:
    scryfall.publish("oracle_cards", [entry(1)])
    scryfall.publish("default_cards", [printing(11, 1)])
    await sync(scryfall, factory)
    # Only the default file gets a newer ``updated_at``.
    scryfall.updated["default_cards"] += 1
    result = await sync(scryfall, factory)
    assert (result.oracle_run_id, result.cards) == (None, None)
    assert counts(result)["updated"] == 0
