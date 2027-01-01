"""S-3.1.5 acceptance: oracle cards, legalities, Game Changer flags and missing cards."""

import gzip
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cards.models import Card, CardSyncRun
from app.cards.scryfall_client import ScryfallClient
from app.cards.services import (
    BulkReadError,
    BulkSyncResult,
    game_changer_oracle_ids,
    legality_changes_since,
    run_bulk_sync,
    runs_awaiting_follow_ups,
)
from app.core.db import AppSession
from app.core.jobs import RetryableJobError
from app.workflows import scryfall_daily_sync

Factory = async_sessionmaker[AppSession]
START = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


def uid(number: int) -> str:
    return str(UUID(int=number))


def entry(number: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": uid(number + 1000),
        "oracle_id": uid(number),
        "name": f"Card {number}",
        "mana_cost": "{1}{G}",
        "cmc": 2.0,
        "type_line": "Creature",
        "oracle_text": "Trample",
        "colors": ["G"],
        "color_identity": ["G"],
        "keywords": ["Trample"],
        "layout": "normal",
        "legalities": {"commander": "legal"},
        "game_changer": False,
        **extra,
    }


def reversible(number: int) -> dict[str, Any]:
    face = {
        "oracle_id": uid(number),
        "name": "Mirror",
        "mana_cost": "{U}",
        "cmc": 1.0,
        "type_line": "Instant",
        "oracle_text": "Draw.",
        "colors": ["U"],
        "image_uris": {"normal": "x"},
    }
    return {
        "id": uid(number + 1000),
        "name": "Mirror // Mirror",
        "layout": "reversible_card",
        "color_identity": ["U"],
        "legalities": {"commander": "legal"},
        "card_faces": [face, face],
    }


def transform(number: int) -> dict[str, Any]:
    source = entry(number, layout="transform", name="Day // Night")
    for key in ("mana_cost", "oracle_text", "colors", "type_line"):
        del source[key]
    source["card_faces"] = [
        {
            "name": "Day",
            "mana_cost": "{W}",
            "type_line": "Creature",
            "oracle_text": "A",
            "colors": ["W"],
        },
        {
            "name": "Night",
            "mana_cost": "",
            "type_line": "Land",
            "oracle_text": "B",
            "colors": ["B"],
        },
    ]
    return source


class Scryfall:
    """Serves the index and gzipped JSON Lines files; ``publish`` replaces a file."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.version = 0
        self.updated: dict[str, int] = {}

    def publish(self, kind: str, objects: Sequence[dict[str, Any]]) -> None:
        self.version += 1
        self.updated[kind] = self.version
        lines = "".join(json.dumps(o) + "\n" for o in objects)
        self.files[kind] = gzip.compress(lines.encode(), mtime=0)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.scryfall.com":
            data = [
                {
                    "type": kind,
                    "updated_at": (START + timedelta(days=self.updated[kind])).isoformat(),
                    "jsonl_download_uri": f"https://data.scryfall.io/{kind}.jsonl.gz",
                    "compressed_size": len(body),
                }
                for kind, body in self.files.items()
            ]
            return httpx.Response(200, json={"data": data})
        body = self.files[request.url.path.removeprefix("/").removesuffix(".jsonl.gz")]

        async def chunks() -> Any:
            yield body

        return httpx.Response(200, content=chunks(), headers={"Content-Length": str(len(body))})

    def client(self) -> ScryfallClient:
        async def sleep(seconds: float) -> None:
            return None

        return ScryfallClient(transport=httpx.MockTransport(self.handler), sleep=sleep)


@pytest.fixture
async def factory(app_schema: AppSession) -> Factory:
    await app_schema.commit()
    connection = await app_schema.connection()
    return async_sessionmaker(
        connection,
        class_=AppSession,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )


@pytest.fixture
def scryfall() -> Scryfall:
    return Scryfall()


async def sync(scryfall: Scryfall, factory: Factory, **kwargs: Any) -> BulkSyncResult:
    if "default_cards" not in scryfall.files:
        scryfall.publish("default_cards", [])
    async with scryfall.client() as client:
        return await run_bulk_sync(client=client, session_factory=factory, **kwargs)


async def cards(factory: Factory) -> dict[str, Card]:
    async with factory() as session:
        found = (await session.scalars(select(Card))).all()
    return {str(card.oracle_id): card for card in found}


def counts(result: BulkSyncResult) -> dict[str, Any]:
    assert result.cards is not None
    return result.cards.counts


async def test_one_card_per_oracle_id_and_a_second_run_changes_nothing(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1), entry(2), entry(1), reversible(2)])
    first = await sync(scryfall, factory)
    assert (counts(first)["inserted"], counts(first)["duplicates"]) == (2, 2)
    assert (await cards(factory))[uid(2)].name == "Card 2"

    second = await sync(scryfall, factory, force=True)
    assert (counts(second)["inserted"], counts(second)["updated"]) == (0, 0)


async def test_an_unchanged_file_is_not_loaded_again(scryfall: Scryfall, factory: Factory) -> None:
    scryfall.publish("oracle_cards", [entry(1)])
    await sync(scryfall, factory)
    assert await sync(scryfall, factory) == BulkSyncResult()


async def test_a_reversible_card_takes_oracle_id_and_face_data_from_its_first_face(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [reversible(7)])
    await sync(scryfall, factory)
    card = (await cards(factory))[uid(7)]
    assert (card.name, card.mana_cost, card.cmc, card.type_line) == ("Mirror", "{U}", 1, "Instant")
    assert (card.colors, card.color_identity, card.card_faces) == (["U"], ["U"], [])


async def test_a_multi_faced_card_keeps_its_faces(scryfall: Scryfall, factory: Factory) -> None:
    scryfall.publish("oracle_cards", [transform(3)])
    await sync(scryfall, factory)
    card = (await cards(factory))[uid(3)]
    assert (card.mana_cost, card.oracle_text, card.colors) == ("{W}", "A\n//\nB", ["W", "B"])
    assert card.type_line == "Creature // Land"
    assert [face["name"] for face in card.card_faces] == ["Day", "Night"]


async def test_extra_layouts_are_stored_flagged_and_counted(
    scryfall: Scryfall, factory: Factory
) -> None:
    layouts = ["token", "double_faced_token", "emblem", "art_series"]
    objects = [entry(n, layout=layout) for n, layout in enumerate(layouts, 1)]
    objects.append(entry(9, oversized=True))
    scryfall.publish("oracle_cards", objects)
    result = await sync(scryfall, factory)
    stored = await cards(factory)
    assert counts(result)["layouts"] == dict.fromkeys([*layouts, "normal"], 1)
    assert [stored[uid(n)].is_extra for n in (1, 2, 3, 4, 9)] == [False, False, False, True, True]


async def test_legality_and_game_changer_changes_are_listed_on_the_run(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1), entry(2), entry(3)])
    first = await sync(scryfall, factory)
    assert first.cards is not None
    assert first.cards.commander_legality_changed == ()

    banned = entry(1, legalities={"commander": "banned"})
    scryfall.publish("oracle_cards", [banned, entry(2, game_changer=True), entry(3)])
    second = await sync(scryfall, factory)
    assert second.cards is not None
    assert second.oracle_run_id is not None
    assert second.cards.commander_legality_changed == (UUID(uid(1)),)
    assert second.cards.game_changer_changed == (UUID(uid(2)),)

    async with factory() as session:
        run = await session.get_one(CardSyncRun, second.oracle_run_id)
        assert run.commander_legality_changed == [UUID(uid(1))]
        assert run.game_changer_changed == [UUID(uid(2))]
        assert run.counts["updated"] == 2
        assert await legality_changes_since(session, second.oracle_run_id) == [UUID(uid(1))]
        assert first.oracle_run_id is not None
        assert await legality_changes_since(session, first.oracle_run_id) == [UUID(uid(1))]
        assert await game_changer_oracle_ids(session) == {UUID(uid(2))}
        with pytest.raises(LookupError):
            await legality_changes_since(session, UUID(int=0))


async def test_a_card_gone_from_the_file_is_kept_and_marked_missing(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1), entry(2)])
    await sync(scryfall, factory)
    scryfall.publish("oracle_cards", [entry(1)])
    gone = await sync(scryfall, factory)
    marked = (await cards(factory))[uid(2)].missing_since
    assert (counts(gone)["missing"], marked is not None) == (1, True)

    scryfall.publish("oracle_cards", [entry(1), entry(3)])
    await sync(scryfall, factory)
    assert (await cards(factory))[uid(2)].missing_since == marked

    scryfall.publish("oracle_cards", [entry(1), entry(2), entry(3)])
    await sync(scryfall, factory)
    assert (await cards(factory))[uid(2)].missing_since is None


async def test_a_file_without_cards_fails_and_marks_nothing_missing(
    scryfall: Scryfall, factory: Factory
) -> None:
    scryfall.publish("oracle_cards", [entry(1)])
    await sync(scryfall, factory)
    scryfall.publish("oracle_cards", [{"name": "no oracle id"}])
    with pytest.raises(BulkReadError, match="holds no card"):
        await sync(scryfall, factory)
    assert (await cards(factory))[uid(1)].missing_since is None


async def test_the_workflow_enqueues_the_follow_ups_and_keeps_them_until_they_are_sent(
    scryfall: Scryfall, factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    enqueued: list[tuple[str, dict[str, Any]]] = []
    redis_down = True

    async def fake_enqueue(name: str, **kwargs: Any) -> str:
        if redis_down:
            raise ConnectionError("redis is down")
        enqueued.append((name, kwargs))
        return name

    async def run_sync(*, force: bool) -> BulkSyncResult:
        return await sync(scryfall, factory, force=force)

    monkeypatch.setattr(scryfall_daily_sync, "run_bulk_sync", run_sync)
    monkeypatch.setattr(scryfall_daily_sync, "enqueue", fake_enqueue)
    monkeypatch.setattr(scryfall_daily_sync, "get_sessionmaker", lambda: factory)
    scryfall.publish("oracle_cards", [entry(1)])

    with pytest.raises(RetryableJobError):
        await scryfall_daily_sync.scryfall_daily_sync_job({})
    async with factory() as session:
        (pending,) = await runs_awaiting_follow_ups(session)

    redis_down = False
    again = await scryfall_daily_sync.scryfall_daily_sync_job({})
    assert again == {"status": "unchanged"}
    assert enqueued == [
        ("decks.revalidate_all", {"sync_run_id": str(pending)}),
        ("brackets.check_game_changers", {}),
    ]

    await scryfall_daily_sync.scryfall_daily_sync_job({})
    assert len(enqueued) == 2
