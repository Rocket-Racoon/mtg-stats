"""Acceptance tests for S-3.1.3 "Download bulk files only when they change".

Written from the story's acceptance criteria, over ``httpx.MockTransport`` (never the network).
Bodies are always served as streams with an explicit ``Content-Length``: a response built from
plain ``bytes`` is already read, so httpx reports ``num_bytes_downloaded == 0`` for it. That is a
property of the mock, not of the completeness check: a real response is never pre-read, and its
raw bytes are counted as they arrive.
"""

import asyncio
import hashlib
import os
import tempfile
import tracemalloc
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, create_engine, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.cards.models import Card, CardSyncRun, Printing
from app.cards.scryfall_client import ScryfallClient
from app.cards.services import (
    BulkDownload,
    BulkDownloadError,
    BulkFileInfo,
    fetch_bulk_index,
    open_bulk_file,
)
from app.core.db import AppSession
from tests.factories import CardFactory, PrintingFactory, create
from tests.migration_support import alembic_config, temporary_database

SYNC_RUNS_REVISION = "877bfdae3982"
MIB = 1024 * 1024
UPDATED = datetime(2026, 11, 20, 9, 5, 12, 123000, tzinfo=UTC)
BODY = b'{"object":"card"}\n' * 500
Factory = async_sessionmaker[AppSession]


# ---------------------------------------------------------------- scripted Scryfall


def bulk_entry(kind: str, updated: str, size: int = len(BODY)) -> dict[str, Any]:
    """One entry in the shape acceptance criterion 1 describes (``download_uri``, ``size``).

    The live API now uses ``jsonl_download_uri`` and ``compressed_size``; until the product owner
    decides, this and ``index_document`` are the only place the shape is written down."""
    return {
        "object": "bulk_data",
        "id": f"00000000-0000-4000-8000-{abs(hash(kind)) % 10**12:012d}",
        "type": kind,
        "updated_at": updated,
        "uri": f"https://api.scryfall.com/bulk-data/{kind}",
        "name": kind.replace("_", " ").title(),
        "description": f"A JSON file of {kind}",
        "size": size,
        "download_uri": f"https://data.scryfall.io/{kind}/{kind}-20261120090512.json",
        "content_type": "application/json",
        "content_encoding": "gzip",
    }


def index_document(
    updated: str = "2026-11-20T09:05:12.123+00:00", size: int = len(BODY)
) -> dict[str, Any]:
    kinds = ("oracle_cards", "unique_artwork", "default_cards", "all_cards", "rulings")
    return {
        "object": "list",
        "has_more": False,
        "data": [bulk_entry(kind, updated, size) for kind in kinds],
    }


async def one_chunk(content: bytes) -> AsyncIterator[bytes]:
    yield content


def streamed(content: bytes, declared: int | None = None) -> httpx.Response:
    """A 200 whose body is a stream (so transferred bytes are counted, as for a real response)."""
    length = len(content) if declared is None else declared
    return httpx.Response(200, content=one_chunk(content), headers={"Content-Length": str(length)})


def good() -> httpx.Response:
    return streamed(BODY)


class Scryfall:
    """Scripted Scryfall: serves the index and calls ``download()`` for every bulk request."""

    def __init__(
        self,
        download: Callable[[], httpx.Response] = good,
        index: httpx.Response | None = None,
    ) -> None:
        self.download = download
        self.index = index or httpx.Response(200, json=index_document())
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "api.scryfall.com":
            return self.index
        return self.download()

    async def sleep(self, seconds: float) -> None:
        return None

    def client(self) -> ScryfallClient:
        return ScryfallClient(transport=httpx.MockTransport(self.handler), sleep=self.sleep)

    @property
    def downloads(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == "data.scryfall.io"]


def info(kind: str = "oracle_cards", updated: datetime = UPDATED, size: int = len(BODY)) -> Any:
    return BulkFileInfo(kind, f"https://data.scryfall.io/{kind}/{kind}.json", updated, size)


@pytest.fixture
async def sync_factory(app_schema: AppSession) -> Factory:
    """Session factory for the runs, bound to the test connection (each commit is a savepoint)."""
    connection = await app_schema.connection()
    return async_sessionmaker(
        connection,
        class_=AppSession,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )


async def runs(session: AppSession, kind: str | None = None) -> list[CardSyncRun]:
    query = select(CardSyncRun).order_by(CardSyncRun.started_at, CardSyncRun.id)
    if kind is not None:
        query = query.where(CardSyncRun.file_kind == kind)
    return list((await session.execute(query)).scalars())


async def seed_run(
    session: AppSession,
    status: str,
    *,
    kind: str = "oracle_cards",
    updated: datetime | None = UPDATED,
) -> None:
    now = datetime.now(UTC)
    session.add(
        CardSyncRun(
            file_kind=kind,
            bulk_updated_at=updated,
            started_at=now,
            finished_at=None if status == "running" else now,
            status=status,
        )
    )
    await session.flush()


async def snapshot(session: AppSession) -> dict[str, list[Any]]:
    """Every column of every row of ``cards`` and ``printings``."""
    out: dict[str, list[Any]] = {}
    for model in (Card, Printing):
        table = model.__table__
        rows = await session.execute(select(table).order_by(*table.primary_key.columns))
        out[table.name] = [tuple(row) for row in rows]
    return out


async def seed_catalogue(session: AppSession) -> None:
    for _ in range(2):
        card = await create(session, CardFactory)
        await create(session, PrintingFactory, oracle_id=card.oracle_id)


async def confirm(factory: Factory, download: BulkDownload) -> None:
    """What a loader does: mark the run successful in its own session and commit."""
    async with factory() as session:
        await download.mark_success(session)
        await session.commit()


def leftovers(directory: Path) -> list[Path]:
    return list(directory.iterdir())


async def run_once(
    scryfall: Scryfall,
    factory: Factory,
    directory: Path,
    *,
    force: bool = False,
    inside: Callable[[BulkDownload], None] | None = None,
) -> BaseException | None:
    """Download oracle_cards once; return the exception that came out, if any."""
    try:
        async with (
            scryfall.client() as client,
            open_bulk_file(
                client, info(), force=force, session_factory=factory, temp_dir=directory
            ) as download,
        ):
            assert download is not None
            if inside is not None:
                inside(download)
            await confirm(factory, download)
    except Exception as exc:
        return exc
    return None


# ---------------------------------------------------------------- criterion 1: read the index


async def test_index_is_read_with_one_get_to_api_scryfall_com_bulk_data(
    sync_factory: Factory,
) -> None:
    scryfall = Scryfall()
    async with scryfall.client() as client:
        await fetch_bulk_index(client, session_factory=sync_factory)
    assert [(r.method, r.url.host, r.url.path) for r in scryfall.requests] == [
        ("GET", "api.scryfall.com", "/bulk-data")
    ]


async def test_index_reads_exactly_the_oracle_cards_and_default_cards_entries(
    sync_factory: Factory,
) -> None:
    scryfall = Scryfall()
    async with scryfall.client() as client:
        found = await fetch_bulk_index(client, session_factory=sync_factory)
    assert set(found) == {"oracle_cards", "default_cards"}


async def test_index_entries_carry_download_uri_updated_at_and_size(
    sync_factory: Factory,
) -> None:
    document = index_document("2026-11-20T09:05:12.123+00:00", size=123_456_789)
    scryfall = Scryfall(index=httpx.Response(200, json=document))
    async with scryfall.client() as client:
        found = await fetch_bulk_index(client, session_factory=sync_factory)
    for kind in ("oracle_cards", "default_cards"):
        assert found[kind].download_uri == (
            f"https://data.scryfall.io/{kind}/{kind}-20261120090512.json"
        )
        assert found[kind].updated_at == datetime(2026, 11, 20, 9, 5, 12, 123000, tzinfo=UTC)
        assert found[kind].updated_at.tzinfo is not None
        assert found[kind].updated_at.utcoffset() == timedelta(0)
        assert found[kind].size == 123_456_789


@pytest.mark.parametrize(
    "stamp",
    ["2026-11-20T09:05:12.123+00:00", "2026-11-20T09:05:12.123Z", "2026-11-20T11:05:12.123+02:00"],
)
async def test_index_updated_at_is_timezone_aware_whatever_offset_scryfall_writes(
    sync_factory: Factory, stamp: str
) -> None:
    scryfall = Scryfall(index=httpx.Response(200, json=index_document(stamp)))
    async with scryfall.client() as client:
        found = await fetch_bulk_index(client, session_factory=sync_factory)
    assert found["oracle_cards"].updated_at.utcoffset() is not None
    assert found["oracle_cards"].updated_at == UPDATED


async def test_index_other_bulk_types_never_leak_into_the_result(sync_factory: Factory) -> None:
    scryfall = Scryfall()
    async with scryfall.client() as client:
        found = await fetch_bulk_index(client, session_factory=sync_factory)
    uris = {i.download_uri for i in found.values()}
    assert not any(
        part in uri for uri in uris for part in ("unique_artwork", "all_cards", "rulings")
    )


@pytest.mark.parametrize("missing", ["oracle_cards", "default_cards"])
async def test_index_without_an_entry_for_a_kind_is_an_error_not_a_skip(
    app_schema: AppSession, sync_factory: Factory, missing: str
) -> None:
    document = index_document()
    document["data"] = [e for e in document["data"] if e["type"] != missing]
    scryfall = Scryfall(index=httpx.Response(200, json=document))
    async with scryfall.client() as client:
        with pytest.raises(BulkDownloadError):
            await fetch_bulk_index(client, session_factory=sync_factory)
    assert {r.status for r in await runs(app_schema)} <= {"failed"}
    assert scryfall.downloads == []


@pytest.mark.parametrize("kind", ["oracle_cards", "default_cards"])
@pytest.mark.parametrize("field", ["download_uri", "updated_at", "size"])
async def test_index_entry_lacking_a_field_is_an_error_not_a_skip(
    app_schema: AppSession, sync_factory: Factory, kind: str, field: str
) -> None:
    document = index_document()
    for entry in document["data"]:
        if entry["type"] == kind:
            del entry[field]
    scryfall = Scryfall(index=httpx.Response(200, json=document))
    async with scryfall.client() as client:
        with pytest.raises(BulkDownloadError):
            await fetch_bulk_index(client, session_factory=sync_factory)
    assert {r.status for r in await runs(app_schema)} <= {"failed"}
    assert scryfall.downloads == []


# ---------------------------------------------------------------- criterion 2: unchanged skip


async def test_matching_last_success_is_skipped_as_unchanged_without_any_request(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    await seed_run(app_schema, "success")
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=sync_factory, temp_dir=tmp_path) as download,
    ):
        assert download is None
    assert scryfall.requests == []
    assert leftovers(tmp_path) == []
    rows = await runs(app_schema, "oracle_cards")
    assert [r.status for r in rows] == ["success", "unchanged"]
    assert rows[-1].bulk_updated_at == UPDATED
    assert rows[-1].finished_at is not None


async def test_same_instant_written_with_another_offset_still_counts_as_unchanged(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    await seed_run(app_schema, "success")
    plus_two = timezone_offset(UPDATED, hours=2)
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(
            client, info(updated=plus_two), session_factory=sync_factory, temp_dir=tmp_path
        ) as download,
    ):
        assert download is None
    assert scryfall.requests == []


def timezone_offset(moment: datetime, hours: int) -> datetime:
    from datetime import timezone  # noqa: PLC0415

    return moment.astimezone(timezone(timedelta(hours=hours)))


async def test_force_downloads_a_file_that_would_be_unchanged(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    await seed_run(app_schema, "success")
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(
            client, info(), force=True, session_factory=sync_factory, temp_dir=tmp_path
        ) as download,
    ):
        assert download is not None
        assert download.path.read_bytes() == BODY
        await confirm(sync_factory, download)
    assert len(scryfall.downloads) == 1
    assert [r.status for r in await runs(app_schema)] == ["success", "success"]


@pytest.mark.parametrize("status", ["failed", "unchanged", "running"])
async def test_a_run_that_did_not_succeed_does_not_make_the_file_unchanged(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path, status: str
) -> None:
    await seed_run(app_schema, status)
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=sync_factory, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        await confirm(sync_factory, download)
    assert len(scryfall.downloads) == 1


@pytest.mark.parametrize("delta", [timedelta(days=1), timedelta(milliseconds=1)])
async def test_newer_updated_at_than_the_last_success_downloads(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path, delta: timedelta
) -> None:
    await seed_run(app_schema, "success", updated=UPDATED - delta)
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=sync_factory, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        await confirm(sync_factory, download)
    assert len(scryfall.downloads) == 1


async def test_older_updated_at_than_the_last_success_is_not_treated_as_unchanged(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    """The criterion says "matches": equality. Scryfall rolling a file back is downloaded."""
    await seed_run(app_schema, "success", updated=UPDATED + timedelta(days=1))
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=sync_factory, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        await confirm(sync_factory, download)
    assert len(scryfall.downloads) == 1


async def test_a_success_of_the_other_kind_does_not_make_this_kind_unchanged(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    await seed_run(app_schema, "success", kind="default_cards")
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(
            client, info("oracle_cards"), session_factory=sync_factory, temp_dir=tmp_path
        ) as download,
    ):
        assert download is not None
        await confirm(sync_factory, download)
    assert len(scryfall.downloads) == 1


async def test_kinds_are_independent_oracle_unchanged_while_default_changed(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    await seed_run(app_schema, "success", kind="oracle_cards", updated=UPDATED)
    await seed_run(app_schema, "success", kind="default_cards", updated=UPDATED - timedelta(days=1))
    scryfall = Scryfall()
    results: dict[str, bool] = {}
    async with scryfall.client() as client:
        for kind in ("oracle_cards", "default_cards"):
            async with open_bulk_file(
                client, info(kind), session_factory=sync_factory, temp_dir=tmp_path
            ) as download:
                results[kind] = download is not None
                if download is not None:
                    await confirm(sync_factory, download)
    assert results == {"oracle_cards": False, "default_cards": True}
    assert [str(r.url) for r in scryfall.downloads] == [
        "https://data.scryfall.io/default_cards/default_cards.json"
    ]
    assert [r.status for r in await runs(app_schema, "oracle_cards")] == ["success", "unchanged"]
    assert [r.status for r in await runs(app_schema, "default_cards")] == ["success", "success"]


async def test_second_sync_of_an_unchanged_index_downloads_nothing(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    scryfall = Scryfall()

    async def sync() -> list[bool]:
        got: list[bool] = []
        async with scryfall.client() as client:
            found = await fetch_bulk_index(client, session_factory=sync_factory)
            for kind in ("oracle_cards", "default_cards"):
                async with open_bulk_file(
                    client, found[kind], session_factory=sync_factory, temp_dir=tmp_path
                ) as download:
                    got.append(download is not None)
                    if download is not None:
                        await confirm(sync_factory, download)
        return got

    assert await sync() == [True, True]
    first_downloads = [str(r.url) for r in scryfall.downloads]
    assert first_downloads == [
        "https://data.scryfall.io/oracle_cards/oracle_cards-20261120090512.json",
        "https://data.scryfall.io/default_cards/default_cards-20261120090512.json",
    ]
    assert await sync() == [False, False]
    assert len(scryfall.downloads) == 2
    assert len([r for r in scryfall.requests if r.url.host == "api.scryfall.com"]) == 2
    statuses = sorted((r.file_kind, r.status) for r in await runs(app_schema))
    assert statuses == [
        ("default_cards", "success"),
        ("default_cards", "unchanged"),
        ("oracle_cards", "success"),
        ("oracle_cards", "unchanged"),
    ]


# ---------------------------------------------------------------- criterion 3: streaming


async def test_download_is_written_to_a_temporary_file_equal_to_the_served_bytes(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    seen: list[bytes] = []
    caught = await run_once(
        Scryfall(), sync_factory, tmp_path, inside=lambda d: seen.append(d.path.read_bytes())
    )
    assert caught is None
    assert seen == [BODY]


async def test_default_temporary_directory_is_the_system_temp_dir_and_is_cleaned_up(
    app_schema: AppSession, sync_factory: Factory
) -> None:
    scryfall = Scryfall()
    paths: list[Path] = []
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=sync_factory) as download,
    ):
        assert download is not None
        paths.append(download.path)
        assert download.path.is_file()
        await confirm(sync_factory, download)
    assert in_system_temp_dir(paths[0])
    assert not paths[0].exists()


def in_system_temp_dir(path: Path) -> bool:
    return path.resolve().parent == Path(tempfile.gettempdir()).resolve()


class RecordingFile:
    """Wraps the file object the download writes to and records the size of every write."""

    def __init__(self, inner: Any, sizes: list[int]) -> None:
        self._inner = inner
        self._sizes = sizes

    def __enter__(self) -> "RecordingFile":
        self._inner.__enter__()
        return self

    def __exit__(self, *exc: object) -> Any:
        return self._inner.__exit__(*exc)

    def write(self, data: bytes) -> int:
        self._sizes.append(len(data))
        return int(self._inner.write(data))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


async def three_mib_pieces(total: int) -> AsyncIterator[bytes]:
    sent = 0
    while sent < total:
        piece = min(3 * MIB, total - sent)
        yield b"p" * piece
        sent += piece


async def test_body_is_written_in_chunks_of_at_most_one_megabyte(
    app_schema: AppSession,
    sync_factory: Factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    total = 8 * MIB + 123
    sizes: list[int] = []
    real_fdopen = os.fdopen

    def recording_fdopen(fd: int, *args: Any, **kwargs: Any) -> RecordingFile:
        return RecordingFile(real_fdopen(fd, *args, **kwargs), sizes)

    monkeypatch.setattr(os, "fdopen", recording_fdopen)
    scryfall = Scryfall(
        lambda: httpx.Response(
            200, content=three_mib_pieces(total), headers={"Content-Length": str(total)}
        )
    )
    async with (
        scryfall.client() as client,
        open_bulk_file(
            client, info(size=total), session_factory=sync_factory, temp_dir=tmp_path
        ) as download,
    ):
        assert download is not None
        assert download.path.stat().st_size == total
        await confirm(sync_factory, download)
    assert sizes, "no write to the temporary file was observed through os.fdopen"
    assert max(sizes) <= MIB
    assert sum(sizes) == total
    assert len(sizes) >= 9


def block(index: int) -> bytes:
    return bytes([index % 251]) * MIB


async def lazy_body(blocks: int) -> AsyncIterator[bytes]:
    """A body generated block by block; it never exists in memory as a whole."""
    for i in range(blocks):
        yield block(i)
        await asyncio.sleep(0)


async def test_download_memory_stays_under_50_mb_for_a_body_well_above_50_mb(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    blocks = 96  # 96 MiB, nearly twice the bound
    total = blocks * MIB
    scryfall = Scryfall(
        lambda: httpx.Response(
            200, content=lazy_body(blocks), headers={"Content-Length": str(total)}
        )
    )
    tracemalloc.start()
    try:
        async with (
            scryfall.client() as client,
            open_bulk_file(
                client, info(size=total), session_factory=sync_factory, temp_dir=tmp_path
            ) as download,
        ):
            assert download is not None
            _, peak = tracemalloc.get_traced_memory()
            size_on_disk = download.path.stat().st_size
            digest = hashlib.sha256()
            with download.path.open("rb") as handle:
                while piece := handle.read(MIB):
                    digest.update(piece)
            await confirm(sync_factory, download)
    finally:
        tracemalloc.stop()
    expected = hashlib.sha256()
    for i in range(blocks):
        expected.update(block(i))
    assert size_on_disk == total
    assert digest.hexdigest() == expected.hexdigest()
    assert peak < 50 * MIB
    assert leftovers(tmp_path) == []


async def test_temporary_file_is_deleted_after_success(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    paths: list[Path] = []
    caught = await run_once(
        Scryfall(), sync_factory, tmp_path, inside=lambda d: paths.append(d.path)
    )
    assert caught is None
    assert paths
    assert not paths[0].exists()
    assert leftovers(tmp_path) == []


async def test_temporary_file_is_deleted_after_a_failure_inside_the_block(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    paths: list[Path] = []

    def explode(download: BulkDownload) -> None:
        paths.append(download.path)
        assert download.path.exists()
        raise ValueError("loader blew up")

    caught = await run_once(Scryfall(), sync_factory, tmp_path, inside=explode)
    assert isinstance(caught, ValueError)
    assert not paths[0].exists()
    assert leftovers(tmp_path) == []


async def failing_after_first_chunk() -> AsyncIterator[bytes]:
    yield BODY[:200]
    raise httpx.ReadError("connection reset")


@pytest.mark.parametrize(
    "download",
    [
        lambda: httpx.Response(
            200, content=failing_after_first_chunk(), headers={"Content-Length": str(len(BODY))}
        ),
        lambda: streamed(BODY[:-7], declared=len(BODY)),
        lambda: httpx.Response(404, json={"object": "error"}),
        lambda: httpx.Response(500, text="boom"),
    ],
    ids=["stream-raises", "short-body", "http-404", "http-500"],
)
async def test_temporary_file_is_deleted_after_a_failed_download(
    app_schema: AppSession,
    sync_factory: Factory,
    tmp_path: Path,
    download: Callable[[], httpx.Response],
) -> None:
    caught = await run_once(Scryfall(download), sync_factory, tmp_path)
    assert caught is not None
    assert leftovers(tmp_path) == []


async def test_temporary_file_is_deleted_after_cancellation_in_the_block(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    scryfall = Scryfall()
    entered = asyncio.Event()

    async def work() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=sync_factory, temp_dir=tmp_path),
        ):
            assert leftovers(tmp_path)
            entered.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await asyncio.wait_for(entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert leftovers(tmp_path) == []
    assert (await runs(app_schema))[-1].status == "failed"


async def test_temporary_file_is_deleted_after_cancellation_during_the_download(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    streaming = asyncio.Event()

    async def stalls() -> AsyncIterator[bytes]:
        yield BODY[:100]
        streaming.set()
        await asyncio.sleep(60)
        yield BODY[100:]

    scryfall = Scryfall(
        lambda: httpx.Response(200, content=stalls(), headers={"Content-Length": str(len(BODY))})
    )

    async def work() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=sync_factory, temp_dir=tmp_path),
        ):
            raise AssertionError("the download should never complete")

    task = asyncio.create_task(work())
    await asyncio.wait_for(streaming.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert leftovers(tmp_path) == []
    last = (await runs(app_schema))[-1]
    assert last.status == "failed"


# ---------------------------------------------------------------- criterion 4: interrupted


def interruptions() -> list[Any]:
    return [
        pytest.param(
            lambda: httpx.Response(
                200, content=failing_after_first_chunk(), headers={"Content-Length": str(len(BODY))}
            ),
            id="stream-raises-mid-body",
        ),
        pytest.param(
            lambda: streamed(BODY[:-7], declared=len(BODY)), id="body-shorter-than-length"
        ),
        pytest.param(lambda: httpx.Response(404, json={"object": "error"}), id="http-404"),
        pytest.param(lambda: httpx.Response(500, text="boom"), id="http-500"),
    ]


@pytest.mark.parametrize("download", interruptions())
async def test_interrupted_download_records_a_failed_run_with_an_error_and_raises(
    app_schema: AppSession,
    sync_factory: Factory,
    tmp_path: Path,
    download: Callable[[], httpx.Response],
) -> None:
    caught = await run_once(Scryfall(download), sync_factory, tmp_path)
    assert caught is not None
    rows = await runs(app_schema, "oracle_cards")
    assert [r.status for r in rows] == ["failed"]
    assert rows[0].error.strip() != ""
    assert rows[0].bulk_updated_at == UPDATED
    assert rows[0].finished_at is not None


@pytest.mark.parametrize("download", interruptions())
async def test_interrupted_download_leaves_cards_and_printings_exactly_as_they_were(
    app_schema: AppSession,
    sync_factory: Factory,
    tmp_path: Path,
    download: Callable[[], httpx.Response],
) -> None:
    await seed_catalogue(app_schema)
    before = await snapshot(app_schema)
    assert len(before["cards"]) == 2
    assert len(before["printings"]) == 2
    caught = await run_once(Scryfall(download), sync_factory, tmp_path)
    assert caught is not None
    assert await snapshot(app_schema) == before


@pytest.mark.parametrize("download", interruptions())
async def test_interrupted_download_is_retried_by_the_next_sync_not_treated_as_unchanged(
    app_schema: AppSession,
    sync_factory: Factory,
    tmp_path: Path,
    download: Callable[[], httpx.Response],
) -> None:
    assert await run_once(Scryfall(download), sync_factory, tmp_path) is not None
    assert "success" not in {r.status for r in await runs(app_schema)}
    retry = Scryfall()
    assert await run_once(retry, sync_factory, tmp_path) is None
    assert len(retry.downloads) == 1
    assert [r.status for r in await runs(app_schema, "oracle_cards")] == ["failed", "success"]


async def test_interrupted_download_after_an_earlier_success_keeps_that_success_the_last_one(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    await seed_run(app_schema, "success", updated=UPDATED - timedelta(days=1))
    caught = await run_once(Scryfall(lambda: httpx.Response(404)), sync_factory, tmp_path)
    assert caught is not None
    again = Scryfall()
    assert await run_once(again, sync_factory, tmp_path) is None
    assert len(again.downloads) == 1


async def test_failed_index_read_records_failed_and_downloads_nothing(
    app_schema: AppSession, sync_factory: Factory
) -> None:
    scryfall = Scryfall(index=httpx.Response(404, json={"object": "error"}))
    async with scryfall.client() as client:
        with pytest.raises(httpx.HTTPStatusError):
            await fetch_bulk_index(client, session_factory=sync_factory)
    assert {r.status for r in await runs(app_schema)} == {"failed"}
    assert scryfall.downloads == []


# ---------------------------------------------------------------- real commits (durability)


@pytest.fixture(scope="module")
def migrated_url() -> Iterator[str]:
    """A throwaway database that Alembic upgraded to head."""
    with pytest.MonkeyPatch.context() as mp, temporary_database(mp) as url:
        command.upgrade(alembic_config(), "head")
        yield url


@pytest.mark.parametrize(
    "fail_inside_block", [False, True], ids=["failed-download", "failed-block"]
)
async def test_failed_record_is_committed_for_real_and_the_catalogue_is_untouched(
    migrated_url: str, tmp_path: Path, fail_inside_block: bool
) -> None:
    """No surrounding transaction exists: a second connection must see the ``failed`` row."""
    writer = create_async_engine(migrated_url)
    reader = create_async_engine(migrated_url)
    try:
        write_factory = async_sessionmaker(writer, class_=AppSession, expire_on_commit=False)
        read_factory = async_sessionmaker(reader, class_=AppSession, expire_on_commit=False)
        async with write_factory() as session:
            await seed_catalogue(session)
            await session.commit()
        async with read_factory() as session:
            before = await snapshot(session)
        download: Callable[[], httpx.Response] = (
            good if fail_inside_block else (lambda: httpx.Response(404))
        )
        scryfall = Scryfall(download)
        caught: BaseException | None = None
        try:
            async with (
                scryfall.client() as client,
                open_bulk_file(
                    client, info(), session_factory=write_factory, temp_dir=tmp_path
                ) as opened,
            ):
                assert opened is not None
                raise ValueError("work around the download failed")
        except (ValueError, httpx.HTTPStatusError) as exc:
            caught = exc
        assert caught is not None
        async with read_factory() as session:
            rows = await runs(session, "oracle_cards")
            assert await snapshot(session) == before
        assert [r.status for r in rows] == ["failed"]
        assert rows[0].error.strip() != ""
        assert leftovers(tmp_path) == []
    finally:
        await writer.dispose()
        await reader.dispose()
        cleanup = create_engine(migrated_url)
        with cleanup.begin() as connection:
            connection.execute(text("TRUNCATE card_sync_runs, printings, cards CASCADE"))
        cleanup.dispose()


# ---------------------------------------------------------------- success commits with the data


@pytest.fixture
async def real(migrated_url: str) -> AsyncIterator[tuple[Factory, Factory]]:
    """(writer, reader) session factories on separate engines of a migrated database.

    Nothing is wrapped in an outer transaction, so only a real commit is visible to the reader.
    """
    writer = create_async_engine(migrated_url)
    reader = create_async_engine(migrated_url)
    try:
        yield (
            async_sessionmaker(writer, class_=AppSession, expire_on_commit=False),
            async_sessionmaker(reader, class_=AppSession, expire_on_commit=False),
        )
    finally:
        await writer.dispose()
        await reader.dispose()
        cleanup = create_engine(migrated_url)
        with cleanup.begin() as connection:
            connection.execute(text("TRUNCATE card_sync_runs, printings, cards CASCADE"))
        cleanup.dispose()


async def committed_runs(reader: Factory) -> list[CardSyncRun]:
    async with reader() as session:
        return await runs(session, "oracle_cards")


async def card_count(reader: Factory) -> int:
    async with reader() as session:
        return (await session.execute(select(func.count()).select_from(Card))).scalar_one()


async def next_sync(
    writer: Factory, directory: Path, scryfall: Scryfall | None = None
) -> tuple[bool, Scryfall]:
    """Open oracle_cards again, committing success if it downloads; True when it downloaded."""
    scryfall = scryfall or Scryfall()
    downloaded = False
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=writer, temp_dir=directory) as download,
    ):
        if download is not None:
            downloaded = True
            await confirm(writer, download)
    return downloaded, scryfall


async def test_marked_and_committed_run_is_success_and_the_next_sync_is_unchanged(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    first = Scryfall()
    async with (
        first.client() as client,
        open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        async with writer() as session:
            await download.mark_success(session, counts={"cards": 7})
            await session.commit()
    assert leftovers(tmp_path) == []
    rows = await committed_runs(reader)
    assert [r.status for r in rows] == ["success"]
    assert rows[0].finished_at is not None
    assert rows[0].error == ""
    assert rows[0].counts == {"cards": 7, "bytes_downloaded": len(BODY), "bulk_size": len(BODY)}
    again = Scryfall()
    downloaded, _ = await next_sync(writer, tmp_path, again)
    assert downloaded is False
    assert again.requests == []
    assert [r.status for r in await committed_runs(reader)] == ["success", "unchanged"]


async def test_run_is_still_running_until_the_caller_commits(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        async with writer() as session:
            await download.mark_success(session)
            await session.flush()
            assert [r.status for r in await committed_runs(reader)] == ["running"]
            await session.commit()
        assert [r.status for r in await committed_runs(reader)] == ["success"]


async def test_marked_but_rolled_back_run_is_failed_raises_and_the_next_sync_downloads(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()

    async def body() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            async with writer() as session:
                await download.mark_success(session)
                await session.flush()
                await session.rollback()

    with pytest.raises(BulkDownloadError):
        await body()
    assert leftovers(tmp_path) == []
    rows = await committed_runs(reader)
    assert [r.status for r in rows] == ["failed"]
    assert "load not confirmed" in rows[0].error
    assert rows[0].finished_at is not None
    downloaded, retry = await next_sync(writer, tmp_path)
    assert downloaded is True
    assert len(retry.downloads) == 1
    assert [r.status for r in await committed_runs(reader)] == ["failed", "success"]


async def test_clean_exit_without_marking_is_failed_raises_and_the_next_sync_downloads(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()

    async def body() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
        ):
            assert download is not None

    with pytest.raises(BulkDownloadError):
        await body()
    assert leftovers(tmp_path) == []
    rows = await committed_runs(reader)
    assert [r.status for r in rows] == ["failed"]
    assert "load not confirmed" in rows[0].error
    downloaded, retry = await next_sync(writer, tmp_path)
    assert downloaded is True
    assert len(retry.downloads) == 1


async def test_success_row_and_the_callers_data_commit_together(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()
    async with (
        scryfall.client() as client,
        open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        async with writer() as session:
            session.add(CardFactory.build())
            await download.mark_success(session)
            await session.commit()
    assert await card_count(reader) == 1
    assert [r.status for r in await committed_runs(reader)] == ["success"]
    assert leftovers(tmp_path) == []


async def test_rolling_back_the_callers_transaction_loses_both_the_data_and_the_success(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()

    async def body() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            async with writer() as session:
                session.add(CardFactory.build())
                await download.mark_success(session)
                await session.flush()
                await session.rollback()

    with pytest.raises(BulkDownloadError):
        await body()
    assert await card_count(reader) == 0
    assert [r.status for r in await committed_runs(reader)] == ["failed"]
    assert leftovers(tmp_path) == []


async def test_failing_commit_of_the_callers_data_leaves_a_failed_run_and_no_new_data(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    """A loader whose commit raises: the exception wins, the run is failed, nothing is loaded."""
    writer, reader = real
    scryfall = Scryfall()
    existing = CardFactory.build()
    async with writer() as session:
        session.add(existing)
        await session.commit()

    async def body() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            async with writer() as session:
                session.add(CardFactory.build(oracle_id=existing.oracle_id))
                await download.mark_success(session)
                await session.commit()

    with pytest.raises(Exception, match=r"(?i)duplicate|unique"):
        await body()
    assert await card_count(reader) == 1
    assert [r.status for r in await committed_runs(reader)] == ["failed"]
    assert leftovers(tmp_path) == []
    downloaded, _ = await next_sync(writer, tmp_path)
    assert downloaded is True


async def test_cancellation_after_the_callers_commit_keeps_the_run_success(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()
    committed = asyncio.Event()

    async def work() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            await confirm(writer, download)
            committed.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await asyncio.wait_for(committed.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert [r.status for r in await committed_runs(reader)] == ["success"]
    assert leftovers(tmp_path) == []
    downloaded, _ = await next_sync(writer, tmp_path)
    assert downloaded is False


async def test_exception_after_the_callers_commit_does_not_overwrite_the_success(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()

    async def body() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            await confirm(writer, download)
            raise ValueError("late problem after the commit")

    with pytest.raises(ValueError, match="late"):
        await body()
    assert [r.status for r in await committed_runs(reader)] == ["success"]
    assert leftovers(tmp_path) == []


async def test_cancellation_before_the_callers_commit_records_failed(
    real: tuple[Factory, Factory], tmp_path: Path
) -> None:
    writer, reader = real
    scryfall = Scryfall()
    entered = asyncio.Event()

    async def work() -> None:
        async with (
            scryfall.client() as client,
            open_bulk_file(client, info(), session_factory=writer, temp_dir=tmp_path),
        ):
            entered.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await asyncio.wait_for(entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    rows = await committed_runs(reader)
    assert [r.status for r in rows] == ["failed"]
    assert rows[0].error.strip() != ""
    assert leftovers(tmp_path) == []


async def test_missing_temp_directory_ends_the_run_failed_not_running(
    app_schema: AppSession, sync_factory: Factory, tmp_path: Path
) -> None:
    scryfall = Scryfall()
    caught: BaseException | None = None
    try:
        async with (
            scryfall.client() as client,
            open_bulk_file(
                client, info(), session_factory=sync_factory, temp_dir=tmp_path / "does-not-exist"
            ),
        ):
            pytest.fail("the block must not be entered")
    except OSError as exc:
        caught = exc
    assert caught is not None
    rows = await runs(app_schema, "oracle_cards")
    assert [r.status for r in rows] == ["failed"]
    assert rows[0].error.strip() != ""
    assert rows[0].finished_at is not None
    assert scryfall.downloads == []
    assert leftovers(tmp_path) == []


async def test_index_entry_missing_for_one_kind_records_failed_for_that_kind_only(
    app_schema: AppSession, sync_factory: Factory
) -> None:
    document = index_document()
    document["data"] = [e for e in document["data"] if e["type"] != "default_cards"]
    scryfall = Scryfall(index=httpx.Response(200, json=document))
    async with scryfall.client() as client:
        with pytest.raises(BulkDownloadError):
            await fetch_bulk_index(client, session_factory=sync_factory)
    rows = await runs(app_schema)
    assert [(r.file_kind, r.status) for r in rows] == [("default_cards", "failed")]
    assert rows[0].error.strip() != ""


async def test_unreadable_index_records_failed_for_both_kinds(
    app_schema: AppSession, sync_factory: Factory
) -> None:
    scryfall = Scryfall(index=httpx.Response(404, json={"object": "error"}))
    async with scryfall.client() as client:
        with pytest.raises(httpx.HTTPStatusError):
            await fetch_bulk_index(client, session_factory=sync_factory)
    rows = await runs(app_schema)
    assert sorted((r.file_kind, r.status) for r in rows) == [
        ("default_cards", "failed"),
        ("oracle_cards", "failed"),
    ]


@pytest.mark.parametrize("kind", ["oracle_cards", "default_cards"])
async def test_duplicate_entries_of_a_requested_type_are_an_error(
    app_schema: AppSession, sync_factory: Factory, kind: str
) -> None:
    document = index_document()
    document["data"].append(bulk_entry(kind, "2026-11-21T09:00:00.000+00:00"))
    scryfall = Scryfall(index=httpx.Response(200, json=document))
    async with scryfall.client() as client:
        with pytest.raises(BulkDownloadError):
            await fetch_bulk_index(client, session_factory=sync_factory)
    assert {r.status for r in await runs(app_schema)} == {"failed"}
    assert scryfall.downloads == []


# ---------------------------------------------------------------- T-3.1.3.1: the model


@pytest.fixture(scope="module")
def migrated_engine(migrated_url: str) -> Iterator[Engine]:
    engine = create_engine(migrated_url)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def conn(migrated_engine: Engine) -> Iterator[Connection]:
    with migrated_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def columns(connection: Connection) -> dict[str, tuple[str, str]]:
    rows = connection.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'card_sync_runs'"
        )
    )
    return {name: (data_type, nullable) for name, data_type, nullable in rows}


def test_migration_creates_card_sync_runs_with_the_columns_the_task_names(
    conn: Connection,
) -> None:
    found = columns(conn)
    assert {
        "file_kind",
        "bulk_updated_at",
        "started_at",
        "finished_at",
        "status",
        "counts",
        "error",
    } <= set(found)
    assert found["bulk_updated_at"][0] == "timestamp with time zone"
    assert found["started_at"][0] == "timestamp with time zone"
    assert found["finished_at"][0] == "timestamp with time zone"
    assert found["counts"][0] == "jsonb"
    assert found["file_kind"][0] == "character varying"
    assert found["status"][0] == "character varying"
    assert found["error"][0] == "text"
    assert found["id"][0] == "uuid"


def test_migration_string_and_json_columns_and_started_at_are_not_nullable(
    conn: Connection,
) -> None:
    found = columns(conn)
    for name in ("file_kind", "status", "error", "counts", "started_at"):
        assert found[name][1] == "NO", name


def test_migration_defaults_counts_to_an_empty_object_and_error_to_an_empty_string(
    conn: Connection,
) -> None:
    row = conn.execute(
        text(
            "INSERT INTO card_sync_runs (id, file_kind, started_at, status) "
            "VALUES (:id, 'oracle_cards', now(), 'running') RETURNING counts, error, finished_at"
        ),
        {"id": "00000000-0000-7000-8000-000000000001"},
    ).one()
    assert row.counts == {}
    assert row.error == ""
    assert row.finished_at is None


@pytest.mark.parametrize("status", ["running", "success", "unchanged", "failed"])
def test_migration_accepts_every_status_the_story_uses(conn: Connection, status: str) -> None:
    conn.execute(
        text(
            "INSERT INTO card_sync_runs (id, file_kind, started_at, status) "
            "VALUES (:id, 'default_cards', now(), :status)"
        ),
        {"id": "00000000-0000-7000-8000-000000000002", "status": status},
    )


def test_migration_rejects_a_run_without_a_status(conn: Connection) -> None:
    with pytest.raises(IntegrityError):
        conn.execute(
            text(
                "INSERT INTO card_sync_runs (id, file_kind, started_at, status) "
                "VALUES (:id, 'oracle_cards', now(), NULL)"
            ),
            {"id": "00000000-0000-7000-8000-000000000003"},
        )


def test_migration_stores_counts_as_queryable_json(conn: Connection) -> None:
    conn.execute(
        text(
            "INSERT INTO card_sync_runs (id, file_kind, started_at, status, counts) "
            "VALUES (:id, 'oracle_cards', now(), 'success', CAST(:counts AS jsonb))"
        ),
        {"id": "00000000-0000-7000-8000-000000000004", "counts": '{"cards": 7}'},
    )
    value = conn.execute(
        text("SELECT counts ->> 'cards' FROM card_sync_runs WHERE id = :id"),
        {"id": "00000000-0000-7000-8000-000000000004"},
    ).scalar_one()
    assert value == "7"


def test_card_sync_runs_migration_upgrades_downgrades_and_upgrades_again_without_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    revision = ScriptDirectory.from_config(alembic_config()).get_revision(SYNC_RUNS_REVISION)
    assert revision is not None
    parent = revision.down_revision
    assert isinstance(parent, str)
    with temporary_database(monkeypatch) as url:
        config = alembic_config()
        engine = create_engine(url)
        try:

            def tables() -> set[str]:
                with engine.connect() as connection:
                    rows = connection.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                    return {row[0] for row in rows}

            command.upgrade(config, SYNC_RUNS_REVISION)
            assert "card_sync_runs" in tables()
            command.downgrade(config, parent)
            assert "card_sync_runs" not in tables()
            assert {"cards", "printings"} <= tables()
            command.upgrade(config, "head")
            assert "card_sync_runs" in tables()
            command.check(config)  # raises when the models and the migrations drift
        finally:
            engine.dispose()
