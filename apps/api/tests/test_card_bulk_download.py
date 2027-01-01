"""Unit tests of the bulk download step (S-3.1.3) over ``httpx.MockTransport``."""

import asyncio
import gzip
import tracemalloc
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cards.models import Card, CardSyncRun
from app.cards.scryfall_client import ScryfallClient
from app.cards.services import (
    BulkDownload,
    BulkDownloadError,
    BulkFileInfo,
    fetch_bulk_index,
    open_bulk_file,
)
from app.cards.services.bulk_download import CHUNK_SIZE, parse_bulk_index
from app.core.db import AppSession
from tests.factories import CardFactory, create

UPDATED = datetime(2026, 11, 20, 9, 5, 12, 123000, tzinfo=UTC)
BODY = b'[{"id": "x"}]' * 1000
Factory = async_sessionmaker[AppSession]


def entry(kind: str, updated: datetime = UPDATED, size: int = len(BODY)) -> dict[str, Any]:
    return {
        "object": "bulk_data",
        "type": kind,
        "download_uri": f"https://data.scryfall.io/{kind}/{kind}.json",
        "updated_at": updated.isoformat(),
        "size": size,
    }


def index(updated: datetime = UPDATED, size: int = len(BODY)) -> dict[str, Any]:
    kinds = ("unique_artwork", "oracle_cards", "default_cards", "all_cards")
    return {"object": "list", "data": [entry(k, updated, size) for k in kinds]}


def info(kind: str = "oracle_cards", updated: datetime = UPDATED, size: int = len(BODY)) -> Any:
    return BulkFileInfo(kind, f"https://data.scryfall.io/{kind}/f.json", updated, size)


class Server:
    """Scripted Scryfall: the index, then bulk bodies; records every request."""

    def __init__(
        self, *bodies: httpx.Response, index_response: httpx.Response | None = None
    ) -> None:
        self.bodies = list(bodies)
        self.index_response = index_response or httpx.Response(200, json=index())
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "api.scryfall.com":
            return self.index_response
        return self.bodies.pop(0) if self.bodies else streamed(BODY, declared=len(BODY))

    async def sleep(self, seconds: float) -> None:
        return None

    def client(self) -> ScryfallClient:
        return ScryfallClient(transport=httpx.MockTransport(self.handler), sleep=self.sleep)

    def downloads(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == "data.scryfall.io"]


@pytest.fixture
async def factory(app_schema: AppSession) -> Factory:
    connection = await app_schema.connection()
    return async_sessionmaker(
        connection,
        class_=AppSession,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )


async def confirm(factory: Factory, download: BulkDownload) -> None:
    """What a loader does: mark the run successful in its own session and commit."""
    async with factory() as session:
        await download.mark_success(session)
        await session.commit()


async def runs(session: AppSession) -> list[CardSyncRun]:
    result = await session.execute(select(CardSyncRun).order_by(CardSyncRun.started_at))
    return list(result.scalars())


async def seed_success(
    session: AppSession, kind: str = "oracle_cards", updated: datetime = UPDATED
) -> None:
    now = datetime.now(UTC)
    session.add(
        CardSyncRun(
            file_kind=kind,
            bulk_updated_at=updated,
            started_at=now,
            finished_at=now,
            status="success",
        )
    )
    await session.flush()


def test_parse_bulk_index_reads_the_two_entries() -> None:
    found = parse_bulk_index(index())
    assert set(found) == {"oracle_cards", "default_cards"}
    assert found["oracle_cards"] == BulkFileInfo(
        "oracle_cards",
        "https://data.scryfall.io/oracle_cards/oracle_cards.json",
        UPDATED,
        len(BODY),
    )


@pytest.mark.parametrize(
    "document",
    [
        [],
        {"data": "x"},
        {"data": [entry("oracle_cards")]},
        {"data": [{**entry("oracle_cards"), "size": 0}, entry("default_cards")]},
        {"data": [{**entry("oracle_cards"), "size": True}, entry("default_cards")]},
        {"data": [{**entry("oracle_cards"), "updated_at": "soon"}, entry("default_cards")]},
        {"data": [{**entry("oracle_cards"), "download_uri": ""}, entry("default_cards")]},
        {"data": [{**entry("oracle_cards"), "updated_at": None}, entry("default_cards")]},
    ],
)
def test_parse_bulk_index_rejects_malformed_documents(document: Any) -> None:
    with pytest.raises(BulkDownloadError):
        parse_bulk_index(document)


def test_parse_bulk_index_treats_a_naive_updated_at_as_utc() -> None:
    document = {"data": [{**entry("oracle_cards"), "updated_at": "2026-11-20T09:05:12"}]}
    assert parse_bulk_index(document, ("oracle_cards",))["oracle_cards"].updated_at.tzinfo == UTC


async def test_fetch_bulk_index_reads_the_index_once(factory: Factory) -> None:
    server = Server()
    async with server.client() as client:
        found = await fetch_bulk_index(client, session_factory=factory)
    assert [r.url.path for r in server.requests] == ["/bulk-data"]
    assert found["default_cards"].size == len(BODY)


async def test_fetch_bulk_index_records_failed_only_for_the_bad_entry(
    app_schema: AppSession, factory: Factory
) -> None:
    server = Server(index_response=httpx.Response(200, json={"data": [entry("oracle_cards")]}))
    async with server.client() as client:
        with pytest.raises(BulkDownloadError, match="default_cards"):
            await fetch_bulk_index(client, session_factory=factory)
    rows = await runs(app_schema)
    assert [(r.file_kind, r.status) for r in rows] == [("default_cards", "failed")]
    assert "default_cards" in rows[0].error
    assert rows[0].bulk_updated_at is None


async def test_fetch_bulk_index_records_failed_for_both_kinds_when_unreadable(
    app_schema: AppSession, factory: Factory
) -> None:
    server = Server(index_response=httpx.Response(200, json={"nope": 1}))
    async with server.client() as client:
        with pytest.raises(BulkDownloadError):
            await fetch_bulk_index(client, session_factory=factory)
    rows = await runs(app_schema)
    assert sorted(r.file_kind for r in rows) == ["default_cards", "oracle_cards"]
    assert {r.status for r in rows} == {"failed"}


def test_parse_bulk_index_rejects_duplicate_entries_of_a_requested_type() -> None:
    document = {"data": [entry("oracle_cards"), entry("oracle_cards"), entry("default_cards")]}
    with pytest.raises(BulkDownloadError, match="2 oracle_cards"):
        parse_bulk_index(document)


@pytest.mark.parametrize(("kind", "status"), [("oracle_cards", "bogus"), ("all_cards", "success")])
async def test_check_constraints_reject_an_unknown_status_and_file_kind(
    app_schema: AppSession, kind: str, status: str
) -> None:
    app_schema.add(CardSyncRun(file_kind=kind, status=status, started_at=datetime.now(UTC)))
    with pytest.raises(IntegrityError):
        await app_schema.flush()


async def test_unchanged_file_is_skipped_without_a_request(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    await seed_success(app_schema)
    server = Server()
    async with (
        server.client() as client,
        open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as download,
    ):
        assert download is None
    assert server.requests == []
    assert [r.status for r in await runs(app_schema)] == ["success", "unchanged"]


async def test_only_a_success_run_counts_for_the_change_check(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    for status in ("failed", "running", "unchanged"):
        app_schema.add(
            CardSyncRun(
                file_kind="oracle_cards", bulk_updated_at=UPDATED, started_at=now, status=status
            )
        )
    await seed_success(app_schema, "default_cards")
    server = Server()
    async with (
        server.client() as client,
        open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        await confirm(factory, download)
    assert len(server.downloads()) == 1


async def test_force_downloads_an_unchanged_file(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    await seed_success(app_schema)
    server = Server()
    async with (
        server.client() as client,
        open_bulk_file(
            client, info(), force=True, session_factory=factory, temp_dir=tmp_path
        ) as download,
    ):
        assert download is not None
        await confirm(factory, download)
    assert len(server.downloads()) == 1


async def attempt(
    server: Server,
    factory: Factory,
    tmp_path: Path,
    *,
    body_error: Exception | None = None,
    body: Callable[[BulkDownload], Awaitable[None]] | None = None,
) -> BaseException | None:
    """Run one download; return the exception that came out of it, if any."""
    try:
        async with (
            server.client() as client,
            open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            if body is not None:
                await body(download)
            if body_error is not None:
                raise body_error
    except Exception as exc:
        return exc
    return None


def leftovers(directory: Path) -> list[Path]:
    return list(directory.iterdir())


async def test_changed_file_is_downloaded_and_a_marked_committed_run_is_success(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    await seed_success(app_schema, updated=UPDATED - timedelta(days=1))
    server = Server()
    async with (
        server.client() as client,
        open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        assert download.path.parent == tmp_path
        assert download.path.read_bytes() == BODY
        assert download.bytes_written == len(BODY)
        assert (await runs(app_schema))[-1].status == "running"
        download.counts["cards"] = 7
        async with factory() as session:
            await download.mark_success(session, {"updated": 2})
            await session.commit()
    assert leftovers(tmp_path) == []
    last = (await runs(app_schema))[-1]
    assert last.status == "success"
    assert last.finished_at is not None
    assert last.bulk_updated_at == UPDATED
    assert last.counts == {
        "cards": 7,
        "updated": 2,
        "bytes_downloaded": len(BODY),
        "bulk_size": len(BODY),
    }
    assert server.downloads()[0].headers["User-Agent"].startswith("MTGStats/")
    async with (
        server.client() as client,
        open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as again,
    ):
        assert again is None


async def test_marked_but_rolled_back_run_is_failed_and_the_next_sync_downloads_again(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    server = Server()

    async def rolled_back(download: BulkDownload) -> None:
        async with factory() as session:
            await download.mark_success(session)
            await session.rollback()

    caught = await attempt(server, factory, tmp_path, body=rolled_back)
    assert isinstance(caught, BulkDownloadError)
    assert "load not confirmed" in str(caught)
    assert leftovers(tmp_path) == []
    last = (await runs(app_schema))[-1]
    assert last.status == "failed"
    assert "load not confirmed" in last.error
    async with (
        server.client() as client,
        open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as again,
    ):
        assert again is not None
        await confirm(factory, again)
    assert len(server.downloads()) == 2


async def test_clean_exit_without_marking_success_is_failed(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    server = Server()
    with pytest.raises(BulkDownloadError, match="load not confirmed"):
        async with (
            server.client() as client,
            open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path),
        ):
            pass
    assert leftovers(tmp_path) == []
    assert (await runs(app_schema))[-1].status == "failed"


async def test_cancellation_after_the_callers_commit_keeps_the_success(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    server = Server()
    committed = asyncio.Event()

    async def work() -> None:
        async with (
            server.client() as client,
            open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path) as download,
        ):
            assert download is not None
            await confirm(factory, download)
            committed.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await committed.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert leftovers(tmp_path) == []
    assert (await runs(app_schema))[-1].status == "success"


async def test_missing_temp_dir_fails_the_run_instead_of_leaving_it_running(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    caught = await attempt(Server(), factory, tmp_path / "does-not-exist")
    assert isinstance(caught, OSError)
    last = (await runs(app_schema))[-1]
    assert last.status == "failed"
    assert "FileNotFoundError" in last.error


async def test_body_error_records_failed_and_removes_the_temp_file(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    caught = await attempt(Server(), factory, tmp_path, body_error=ValueError("bad object"))
    assert isinstance(caught, ValueError)
    assert leftovers(tmp_path) == []
    last = (await runs(app_schema))[-1]
    assert last.status == "failed"
    assert "bad object" in last.error


async def test_cancellation_records_failed_and_removes_the_temp_file(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    server = Server()
    entered = asyncio.Event()

    async def work() -> None:
        async with (
            server.client() as client,
            open_bulk_file(client, info(), session_factory=factory, temp_dir=tmp_path),
        ):
            entered.set()
            await asyncio.sleep(60)

    task = asyncio.create_task(work())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert leftovers(tmp_path) == []
    assert (await runs(app_schema))[-1].status == "failed"


async def broken_stream() -> AsyncIterator[bytes]:
    yield BODY[:100]
    raise httpx.ReadError("connection lost")


async def test_interrupted_download_fails_the_run_and_leaves_cards_untouched(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    card = await create(app_schema, CardFactory)
    before = (await app_schema.execute(select(func.count()).select_from(Card))).scalar_one()
    caught = await attempt(Server(httpx.Response(200, content=broken_stream())), factory, tmp_path)
    assert isinstance(caught, httpx.ReadError)
    assert leftovers(tmp_path) == []
    last = (await runs(app_schema))[-1]
    assert last.status == "failed"
    assert "ReadError" in last.error
    assert last.finished_at is not None
    after = (await app_schema.execute(select(func.count()).select_from(Card))).scalar_one()
    assert after == before
    assert (await app_schema.get(Card, card.oracle_id)) is not None


async def chunks(content: bytes) -> AsyncIterator[bytes]:
    yield content


def streamed(content: bytes, declared: int | None = None, **headers: str) -> httpx.Response:
    """A response whose body is a stream, as a real one is (so bytes are counted)."""
    if declared is not None:
        headers["Content-Length"] = str(declared)
    return httpx.Response(200, content=chunks(content), headers=headers)


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (streamed(BODY[:-5]), "index size"),
        (streamed(BODY, declared=5), "Content-Length"),
        (streamed(BODY[:-5], declared=len(BODY)), "Content-Length"),
        (streamed(b""), "index size"),
    ],
)
async def test_incomplete_body_is_a_failed_run(
    app_schema: AppSession,
    factory: Factory,
    tmp_path: Path,
    response: httpx.Response,
    message: str,
) -> None:
    caught = await attempt(Server(response), factory, tmp_path)
    assert isinstance(caught, BulkDownloadError)
    assert message in str(caught)
    assert leftovers(tmp_path) == []
    assert (await runs(app_schema))[-1].status == "failed"


async def test_gzip_body_is_checked_against_content_length_not_index_size(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    packed = gzip.compress(BODY)
    server = Server(streamed(packed, declared=len(packed), **{"Content-Encoding": "gzip"}))
    async with (
        server.client() as client,
        open_bulk_file(
            client, info(size=len(packed)), session_factory=factory, temp_dir=tmp_path
        ) as download,
    ):
        assert download is not None
        await confirm(factory, download)
        assert download.path.read_bytes() == BODY
    assert (await runs(app_schema))[-1].status == "success"


async def counting_stream(total: int, chunk: int) -> AsyncIterator[bytes]:
    block = b"x" * chunk
    for _ in range(total // chunk):
        yield block


async def test_large_download_streams_with_flat_memory(
    app_schema: AppSession, factory: Factory, tmp_path: Path
) -> None:
    total = 32 * CHUNK_SIZE
    server = Server(httpx.Response(200, content=counting_stream(total, 256 * 1024)))
    tracemalloc.start()
    try:
        async with (
            server.client() as client,
            open_bulk_file(
                client, info(size=total), session_factory=factory, temp_dir=tmp_path
            ) as download,
        ):
            assert download is not None
            await confirm(factory, download)
            assert download.path.stat().st_size == total
            _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 8 * CHUNK_SIZE


def live_entry(kind: str, body: bytes) -> dict[str, Any]:
    """An entry as the live API publishes it today (gzipped JSON Lines)."""
    return {
        "object": "bulk_data",
        "type": kind,
        "updated_at": UPDATED.isoformat(),
        "jsonl_download_uri": f"https://data.scryfall.io/{kind}/{kind}.jsonl.gz",
        "compressed_size": len(body),
    }


async def test_live_index_shape_is_read_and_the_gzip_file_is_kept_as_served(
    factory: Factory, tmp_path: Path
) -> None:
    body = gzip.compress(b'{"object": "card"}\n' * 100)
    info = parse_bulk_index({"data": [live_entry("oracle_cards", body)]}, ("oracle_cards",))[
        "oracle_cards"
    ]
    assert info.size == len(body)
    server = Server(
        httpx.Response(
            200,
            content=chunks(body),
            headers={"Content-Length": str(len(body)), "Content-Type": "application/gzip"},
        )
    )
    sessions = factory
    async with (
        server.client() as client,
        open_bulk_file(client, info, session_factory=sessions, temp_dir=tmp_path) as download,
    ):
        assert download is not None
        assert download.path.name.endswith(".jsonl.gz")
        assert download.path.read_bytes() == body
        async with sessions() as session:
            await download.mark_success(session)
            await session.commit()
    assert list(tmp_path.iterdir()) == []  # noqa: ASYNC240


@pytest.mark.parametrize("field", ["jsonl_download_uri", "compressed_size"])
def test_live_index_entry_lacking_a_field_is_rejected(field: str) -> None:
    broken = live_entry("oracle_cards", b"x")
    del broken[field]
    with pytest.raises(BulkDownloadError):
        parse_bulk_index({"data": [broken]}, ("oracle_cards",))
