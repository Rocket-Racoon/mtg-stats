"""Download Scryfall bulk files only when they changed (S-3.1.3).

This is the first step of the bulk sync: read the ``GET /bulk-data`` index, decide per file
whether Scryfall published something new, and stream a changed file to a temporary file. Parsing
and merging belong to S-3.1.4 to S-3.1.6, scheduling and ``--force`` to S-3.1.7.

Every attempt leaves one ``CardSyncRun`` row per file kind (statuses in
``app.cards.models.SYNC_RUN_STATUSES``). These functions own their transactions: each row is
written and committed in a short session of its own, so a ``failed`` row survives whatever the
surrounding work does and the download never holds a database transaction open.

Completeness: the body is counted as it is written. Scryfall sends the files compressed and
``httpx`` decodes them, so the bytes written are not necessarily the index ``size``. What is
checked is (1) the transport-level byte count (``num_bytes_downloaded``) against
``Content-Length``, and (2) for a body served without ``Content-Encoding``, the bytes written
against the index ``size``. Truncated chunked bodies are rejected by the HTTP layer itself. Any
mismatch is a failed run.
"""

import asyncio
import contextlib
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.cards import repository
from app.cards.models import BULK_FILE_KINDS, CardSyncRun
from app.cards.scryfall_client import ScryfallClient
from app.core.db import AppSession, get_sessionmaker

logger = logging.getLogger("app.cards.bulk_download")

CHUNK_SIZE = 1024 * 1024
"""Download chunk size in bytes (1 MB), so memory stays flat whatever the file size."""
BULK_INDEX_PATH = "/bulk-data"
MAX_ERROR_LENGTH = 2000

SessionFactory = async_sessionmaker[AppSession]


class BulkDownloadError(RuntimeError):
    """The bulk index or a downloaded file is not usable (missing entry, incomplete body)."""


@dataclass(frozen=True)
class BulkFileInfo:
    """One entry of Scryfall's ``GET /bulk-data`` index."""

    kind: str
    download_uri: str
    updated_at: datetime
    size: int


@dataclass
class BulkDownload:
    """A bulk file on disk, valid inside :func:`open_bulk_file`'s ``async with`` block only.

    The caller reads ``path``, then may put its run summary in ``counts``; a clean exit of the
    block records the run as ``success`` with those counts, an exception records ``failed``.
    """

    run_id: UUID
    info: BulkFileInfo
    path: Path
    bytes_written: int
    counts: dict[str, Any] = field(default_factory=dict)


def _parse_updated_at(value: object) -> datetime:
    if not isinstance(value, str):
        raise BulkDownloadError("bulk-data entry has no updated_at")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise BulkDownloadError(f"bulk-data updated_at is not a date: {value!r}") from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def parse_bulk_index(
    document: Any, kinds: tuple[str, ...] = BULK_FILE_KINDS
) -> dict[str, BulkFileInfo]:
    """Pick the ``kinds`` entries out of a ``GET /bulk-data`` document.

    Raises:
        BulkDownloadError: if the document is malformed or a requested entry is missing.
    """
    entries = document.get("data") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise BulkDownloadError("bulk-data response has no data list")
    by_type = {e["type"]: e for e in entries if isinstance(e, dict) and "type" in e}
    found: dict[str, BulkFileInfo] = {}
    for kind in kinds:
        entry = by_type.get(kind)
        if entry is None:
            raise BulkDownloadError(f"bulk-data has no {kind} entry")
        uri, size = entry.get("download_uri"), entry.get("size")
        if not isinstance(uri, str) or not uri:
            raise BulkDownloadError(f"{kind} entry has no download_uri")
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise BulkDownloadError(f"{kind} entry has no valid size")
        found[kind] = BulkFileInfo(kind, uri, _parse_updated_at(entry.get("updated_at")), size)
    return found


def _now() -> datetime:
    return datetime.now(UTC)


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]


async def _record(
    session_factory: SessionFactory,
    *,
    kind: str,
    status: str,
    bulk_updated_at: datetime | None,
    error: str = "",
    finished: bool = True,
) -> UUID:
    now = _now()
    async with session_factory() as session:
        run = repository.add_sync_run(
            session,
            CardSyncRun(
                file_kind=kind,
                bulk_updated_at=bulk_updated_at,
                started_at=now,
                finished_at=now if finished else None,
                status=status,
                error=error,
            ),
        )
        await session.flush()
        run_id = run.id
        await session.commit()
    return run_id


async def _finish(
    session_factory: SessionFactory,
    run_id: UUID,
    *,
    status: str,
    counts: dict[str, Any] | None = None,
    error: str = "",
) -> None:
    async with session_factory() as session:
        run = await repository.get_sync_run(session, run_id)
        if run is not None:
            run.status = status
            run.finished_at = _now()
            run.error = error
            if counts is not None:
                run.counts = counts
        await session.commit()


async def _guarded(coro: Coroutine[Any, Any, Any]) -> None:
    """Run a bookkeeping write to completion even when the task is being cancelled."""
    task = asyncio.ensure_future(coro)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})
        raise


async def fetch_bulk_index(
    client: ScryfallClient,
    *,
    kinds: tuple[str, ...] = BULK_FILE_KINDS,
    session_factory: SessionFactory | None = None,
) -> dict[str, BulkFileInfo]:
    """Read the ``oracle_cards`` and ``default_cards`` entries of ``GET /bulk-data``.

    If the index cannot be read, a ``failed`` run is recorded for every kind and the error
    is re-raised.
    """
    factory = session_factory or get_sessionmaker()
    try:
        return parse_bulk_index(await client.get_json(BULK_INDEX_PATH), kinds)
    except BaseException as exc:
        for kind in kinds:
            await _guarded(
                _record(
                    factory, kind=kind, status="failed", bulk_updated_at=None, error=_describe(exc)
                )
            )
        raise


async def is_unchanged(
    session_factory: SessionFactory, info: BulkFileInfo, *, force: bool = False
) -> bool:
    """True when ``info.updated_at`` equals that of the last successful run of its kind.

    ``force`` makes the answer always False.
    """
    if force:
        return False
    async with session_factory() as session:
        last = await repository.last_successful_bulk_updated_at(session, info.kind)
    return last is not None and last == info.updated_at


def _unlink(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        Path(path).unlink()


async def _download(client: ScryfallClient, info: BulkFileInfo, fd: int) -> int:
    """Stream ``info.download_uri`` into the open descriptor ``fd``; return bytes written."""
    written = 0
    with os.fdopen(fd, "wb") as out:
        async with client.stream_bulk(info.download_uri) as response:
            async for chunk in response.aiter_bytes(CHUNK_SIZE):
                await asyncio.to_thread(out.write, chunk)
                written += len(chunk)
            transferred = response.num_bytes_downloaded
            declared = response.headers.get("Content-Length")
            encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if declared is not None and declared.isdigit() and int(declared) != transferred:
        raise BulkDownloadError(
            f"{info.kind}: received {transferred} bytes, Content-Length said {declared}"
        )
    if encoding in ("", "identity") and written != info.size:
        raise BulkDownloadError(f"{info.kind}: received {written} bytes, index size is {info.size}")
    if written == 0:
        raise BulkDownloadError(f"{info.kind}: empty download")
    return written


@asynccontextmanager
async def open_bulk_file(
    client: ScryfallClient,
    info: BulkFileInfo,
    *,
    force: bool = False,
    session_factory: SessionFactory | None = None,
    temp_dir: str | Path | None = None,
) -> AsyncIterator[BulkDownload | None]:
    """Yield the downloaded bulk file, or None when it is unchanged and ``force`` is False.

    - Unchanged: an ``unchanged`` run is recorded and nothing is downloaded.
    - Changed: a ``running`` run is recorded, the file is streamed (1 MB chunks) into a
      temporary file in ``temp_dir`` (default: the system temp dir, which honours ``TMPDIR``)
      and yielded. The block's clean exit records ``success`` with ``counts`` (plus
      ``bytes_downloaded`` and ``bulk_size``); any exception, including a failed or incomplete
      download and cancellation, records ``failed`` with the error and is re-raised.
    - The temporary file is deleted on every path.
    """
    factory = session_factory or get_sessionmaker()
    if await is_unchanged(factory, info, force=force):
        await _record(factory, kind=info.kind, status="unchanged", bulk_updated_at=info.updated_at)
        logger.info("bulk file %s unchanged since %s; skipped", info.kind, info.updated_at)
        yield None
        return
    run_id = await _record(
        factory, kind=info.kind, status="running", bulk_updated_at=info.updated_at, finished=False
    )
    fd, name = tempfile.mkstemp(prefix=f"scryfall-{info.kind}-", suffix=".json", dir=temp_dir)
    try:
        written = await _download(client, info, fd)
        download = BulkDownload(run_id, info, Path(name), written)
        yield download
        counts = {**download.counts, "bytes_downloaded": written, "bulk_size": info.size}
        await _guarded(_finish(factory, run_id, status="success", counts=counts))
    except BaseException as exc:
        await _guarded(_finish(factory, run_id, status="failed", error=_describe(exc)))
        raise
    finally:
        _unlink(name)
