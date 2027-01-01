"""S-3.1.8 acceptance: the sample card set, ``sync-cards --sample`` and no outgoing HTTP."""

import importlib
import io
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from app.cards.models import Card, CardSyncRun, Printing
from app.cards.services import iter_bulk_objects
from app.cards.services.sample import SAMPLE_DIR
from app.cli import run
from app.core.config import get_settings
from app.core.db import AppSession


async def invoke(session: AppSession) -> tuple[int, str, str]:
    @asynccontextmanager
    async def factory() -> AsyncIterator[AppSession]:
        yield session

    out, err = io.StringIO(), io.StringIO()
    code = await run(["sync-cards", "--sample"], session_factory=factory, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


async def test_the_sample_loads_in_under_ten_seconds_and_again_without_changes(
    app_schema: AppSession,
) -> None:
    await app_schema.commit()
    started = time.perf_counter()
    code, out, err = await invoke(app_schema)
    assert time.perf_counter() - started < 10
    assert (code, err) == (0, "")
    assert "Loaded the sample" in out

    async def totals() -> tuple[int, int, int]:
        found = [
            await app_schema.scalar(select(func.count()).select_from(model))
            for model in (Card, Printing, CardSyncRun)
        ]
        return found[0] or 0, found[1] or 0, found[2] or 0

    cards, printings, runs = await totals()
    assert 280 <= cards <= 350
    assert printings >= cards
    assert runs == 0
    assert (await invoke(app_schema))[0] == 0
    assert await totals() == (cards, printings, 0)


async def test_the_sample_holds_every_kind_of_card(app_schema: AppSession) -> None:
    await app_schema.commit()
    assert (await invoke(app_schema))[0] == 0
    cards = (await app_schema.scalars(select(Card))).all()
    layouts = {card.layout for card in cards}
    assert layouts >= {
        "transform",
        "split",
        "adventure",
        "reversible_card",
        "token",
        "emblem",
        "art_series",
    }
    assert any("Partner" in card.keywords for card in cards)
    assert any("Background" in card.type_line for card in cards)
    assert any("Choose a Background" in card.oracle_text for card in cards)
    assert any(card.commander_legality == "banned" for card in cards)
    assert any(card.game_changer for card in cards)
    assert any(card.name == "Relentless Rats" for card in cards)
    assert any(card.oversized for card in cards)
    assert {color for card in cards for color in card.colors} == set("WUBRG")
    assert any(not card.colors and "Land" not in card.type_line for card in cards)
    # every card's default printing was loaded with it
    stored = set((await app_schema.scalars(select(Printing.id))).all())
    assert all(card.default_printing_id in stored for card in cards)


def test_the_sample_files_are_scryfall_bulk_files() -> None:
    for name in ("oracle_cards", "default_cards"):
        first: dict[str, Any] = next(iter_bulk_objects(SAMPLE_DIR / f"{name}.jsonl.gz"))
        assert {"id", "name", "layout", "set", "legalities"} <= set(first)


async def test_the_sample_is_refused_in_prod(
    app_schema: AppSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings().model_copy(update={"app_env": "prod"})
    # ``app.cli.main`` also names the function the package exports, so import the module.
    module = importlib.import_module("app.cli.main")
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    code, _, err = await invoke(app_schema)
    assert code == 1
    assert "prod" in err


async def test_outgoing_http_is_blocked_in_tests() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(RuntimeError, match=r"api\.scryfall\.com"):
            await client.get("https://api.scryfall.com/bulk-data")
    with pytest.raises(RuntimeError, match="outgoing"):
        httpx.get("https://data.scryfall.io/x")  # noqa: ASYNC210  (the blocked call)
