"""S-3.1.4 acceptance: streamed reading, batched staging and the single merge transaction."""

import gzip
import json
import os
import tracemalloc
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cards import staging
from app.cards.models import Card, CardSyncRun
from app.cards.services import (
    BulkFileInfo,
    BulkReadError,
    bulk_download,
    iter_bulk_objects,
    stage_file,
)
from app.core.db import AppSession

TARGET = staging.Target(Card.__table__, "oracle_id", ("oracle_id", "name", "cmc"))  # type: ignore[arg-type]
Factory = async_sessionmaker[AppSession]


def card(number: int, **extra: Any) -> dict[str, Any]:
    return {"id": str(UUID(int=number + 1)), "name": f"Card {number}", "cmc": 2.5, **extra}


def to_row(source: dict[str, Any]) -> dict[str, Any]:
    return {"oracle_id": UUID(source["id"]), "name": source["name"], "cmc": source["cmc"]}


def write(path: Path, objects: list[Any], *, shape: str, gzipped: bool = False) -> Path:
    if shape == "array":
        text = "[\n" + ",\n".join(json.dumps(o) for o in objects) + "\n]\n"
    else:
        text = "".join(json.dumps(o) + "\n" for o in objects)
    data = text.encode()
    path.write_bytes(gzip.compress(data) if gzipped else data)
    return path


@pytest.mark.parametrize("shape", ["array", "jsonl"])
@pytest.mark.parametrize("gzipped", [False, True])
def test_reader_yields_objects_one_at_a_time_in_every_shape(
    tmp_path: Path, shape: str, gzipped: bool
) -> None:
    objects = [card(0, name="Æther “Vial” \\u"), card(1)]
    path = write(tmp_path / "bulk", objects, shape=shape, gzipped=gzipped)
    stream = iter_bulk_objects(path)
    first = next(stream)
    assert first["name"] == "Æther “Vial” \\u"
    assert [o["id"] for o in stream] == [objects[1]["id"]]


@pytest.mark.parametrize("shape", ["array", "jsonl"])
def test_numbers_arrive_as_decimal_never_float(tmp_path: Path, shape: str) -> None:
    source = {"cmc": 0.5, "prices": {"usd": 1.25}, "name": "x"}
    (found,) = iter_bulk_objects(write(tmp_path / "f", [source], shape=shape))
    assert found["cmc"] == Decimal("0.5")
    assert type(found["cmc"]) is Decimal
    assert type(found["prices"]["usd"]) is Decimal


@pytest.mark.parametrize(
    ("content", "index"),
    [
        (b'{"a": 1}\n{"a": \n{"a": 3}\n', 1),
        (b'[{"a": 1}, {"a": 2}, {"a": ]', 2),
        (b'[{"a": 1}, {"a"', 1),
        (b'{"a": 1}\n5\n', 1),
        (b'{"a": NaN}\n', 0),
        (gzip.compress(b'{"a": 1}\n' * 100)[:-10], 100),
    ],
)
def test_malformed_content_reports_the_index_of_the_object(
    tmp_path: Path, content: bytes, index: int
) -> None:
    path = tmp_path / "f"
    path.write_bytes(content)
    with pytest.raises(BulkReadError) as caught:
        list(iter_bulk_objects(path))
    assert (
        caught.value.index <= index if content[:2] == b"\x1f\x8b" else caught.value.index == index
    )


@pytest.mark.slow
@pytest.mark.parametrize("shape", ["array", "jsonl"])
def test_parsing_a_200_mb_file_stays_under_200_mb_of_memory(tmp_path: Path, shape: str) -> None:
    path = tmp_path / "big.json"
    count = 20_000
    body = json.dumps(card(0, oracle_text="x" * 10_500))
    with path.open("w", encoding="utf-8") as out:
        out.write("[" if shape == "array" else "")
        for number in range(count):
            separator = "," if shape == "array" and number else ""
            out.write(f"{separator}{body}\n")
        out.write("]" if shape == "array" else "")
    assert path.stat().st_size > 200 * 1024 * 1024
    tracemalloc.start()
    try:
        seen = sum(1 for _ in iter_bulk_objects(path))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert seen == count
    assert peak < 200 * 1024 * 1024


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


async def card_names(factory: Factory) -> list[str]:
    async with factory() as session:
        return sorted((await session.scalars(select(Card.name))).all())


async def load(factory: Factory, path: Path, *, batch_size: int = 1000) -> staging.MergeCounts:
    async with factory() as session:
        await stage_file(session, TARGET, path, to_row, batch_size=batch_size)
        counts = await staging.merge(session, TARGET)
        await staging.drop(session, TARGET)
        await session.commit()
    return counts


async def test_rows_are_staged_in_batches_of_the_given_size(
    factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes: list[int] = []
    real = staging.insert_rows

    async def spy(session: AppSession, target: staging.Target, rows: Any) -> None:
        sizes.append(len(rows))
        async with factory() as other:
            assert await other.scalar(select(func.count()).select_from(Card)) == 0
        await real(session, target, rows)

    monkeypatch.setattr(staging, "insert_rows", spy)
    path = write(tmp_path / "f", [card(n) for n in range(25)], shape="jsonl", gzipped=True)
    counts = await load(factory, path, batch_size=10)
    assert sizes == [10, 10, 5]
    assert counts == staging.MergeCounts(25, 0)


async def test_merge_updates_only_changed_rows_and_takes_one_row_per_key(
    factory: Factory, tmp_path: Path
) -> None:
    await load(factory, write(tmp_path / "a", [card(0), card(1)], shape="array"))
    second = [card(0), card(1, name="Renamed"), card(2), card(2, name="Duplicate")]
    counts = await load(factory, write(tmp_path / "b", second, shape="array"))
    assert counts == staging.MergeCounts(1, 1)
    assert await card_names(factory) == ["Card 0", "Card 2", "Renamed"]


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ({"id": "not-a-uuid", "name": "x", "cmc": 1}, "ValueError"),
        ({"name": "no id"}, "KeyError"),
        (card(9, name="n" * 256), "name is longer than 255"),
    ],
)
async def test_a_failed_run_changes_no_cards_and_records_the_object_index(
    factory: Factory, tmp_path: Path, bad: dict[str, Any], message: str
) -> None:
    await load(factory, write(tmp_path / "a", [card(0)], shape="jsonl"))
    objects = [card(n, name=f"New {n}") for n in range(5)] + [bad]
    source = write(tmp_path / "b", objects, shape="jsonl")
    info = BulkFileInfo("oracle_cards", "https://data.scryfall.io/x.jsonl", datetime.now(UTC), 1)

    class Client:
        """Stands in for the download: ``_download`` is replaced below."""

    async def fake_download(client: object, info: BulkFileInfo, fd: int) -> int:
        data = source.read_bytes()
        os.write(fd, data)
        os.close(fd)
        return len(data)

    async def run_sync() -> None:
        async with bulk_download.open_bulk_file(
            Client(),  # type: ignore[arg-type]
            info,
            session_factory=factory,
        ) as download:
            assert download is not None
            await load(factory, download.path, batch_size=2)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bulk_download, "_download", fake_download)
        with pytest.raises(BulkReadError) as caught:
            await run_sync()

    assert caught.value.index == 5
    assert await card_names(factory) == ["Card 0"]
    async with factory() as session:
        run = (await session.scalars(select(CardSyncRun))).one()
    assert run.status == "failed"
    assert "object at index 5" in run.error
    assert message in run.error


async def test_a_database_rejection_records_the_index_of_the_object(
    factory: Factory, tmp_path: Path
) -> None:
    objects = [card(0), card(1), card(2), card(3, cmc=10**12, id=str(uuid4())), card(4)]
    with pytest.raises(BulkReadError, match="index 3: rejected by the database"):
        await load(factory, write(tmp_path / "f", objects, shape="jsonl"), batch_size=2)
    assert await card_names(factory) == []


@pytest.mark.parametrize("column", ["name", "cmc"])
async def test_a_null_in_a_non_null_column_records_the_index_of_the_object(
    factory: Factory, tmp_path: Path, column: str
) -> None:
    objects = [card(0), card(1), card(2, **{column: None})]
    with pytest.raises(BulkReadError, match=f"index 2: {column} is null"):
        await load(factory, write(tmp_path / "f", objects, shape="jsonl"))
    assert await card_names(factory) == []


@pytest.mark.parametrize("bad", [{"name": None}, {"cmc": 10**12}, {"id": "x"}])
async def test_a_failed_load_closes_the_file(
    factory: Factory, tmp_path: Path, bad: dict[str, Any]
) -> None:
    objects = [card(0, **bad)] + [card(n) for n in range(1, 5)]
    path = write(tmp_path / "f", objects, shape="jsonl", gzipped=True)
    with pytest.raises(BulkReadError) as caught:
        await load(factory, path, batch_size=2)
    assert caught.value.index == 0
    path.unlink()  # Windows refuses while the reader still holds the file open
