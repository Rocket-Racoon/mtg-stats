"""Download Scryfall bulk files only when they changed (S-3.1.3).

This is the first step of the bulk sync: read the ``GET /bulk-data`` index, decide per file
whether Scryfall published something new, and stream a changed file to a temporary file. Parsing
and merging belong to S-3.1.4 to S-3.1.6, scheduling and ``--force`` to S-3.1.7.

Every attempt leaves one ``CardSyncRun`` row per file kind (statuses in
``app.cards.models.SYNC_RUN_STATUSES``). ``running``, ``unchanged`` and ``failed`` rows are
written by these functions in short sessions of their own, so a ``failed`` row survives whatever
the surrounding work does and the download never holds a database transaction open. ``success``
is different: only the caller writes it, in the same transaction as the data it loaded (see
:class:`BulkDownload`), so a run is never ``success`` for data that was not committed.

Index shape: the live API publishes ``jsonl_download_uri`` and ``compressed_size`` (a gzipped
JSON Lines file, served without ``Content-Encoding``) instead of the ``download_uri`` and ``size``
the story names. Both shapes are accepted; the downloaded bytes are kept as served, so a
``.jsonl.gz`` file is not decompressed here.

Completeness: the body is counted as it is written. What is checked is (1) the transport-level
byte count (``num_bytes_downloaded``) against ``Content-Length``, and (2) for a body served
without ``Content-Encoding``, the bytes written against the index ``size``. A body served with
a ``Content-Encoding`` is decoded by ``httpx``, so its written bytes differ from ``size`` and
only (1) applies (a defensive case). Truncated chunked bodies are rejected by the HTTP layer
itself, and an empty body is rejected. Any mismatch is a failed run.
"""

import asyncio
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cards import repository
from app.cards.models import BULK_FILE_KINDS, CardSyncRun
from app.cards.scryfall_client import ScryfallClient
from app.core.db import AppSession, get_sessionmaker

logger = logging.getLogger("app.cards.bulk_download")

CHUNK_SIZE = 1024 * 1024
"""Download chunk size in bytes (1 MB), so memory stays flat whatever the file size."""
MAX_ENCODED_BULK_BYTES = 4 * 1024**3
"""Cap on the decoded size of a body served with ``Content-Encoding`` (the index size does not
apply to it)."""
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

    Contract for the caller: read ``path`` and load the data in its own session, call
    :meth:`mark_success` on that same session before committing, and commit once, so the data
    and the ``success`` row are committed together or rolled back together.
    """

    run_id: UUID
    info: BulkFileInfo
    path: Path
    bytes_written: int
    counts: dict[str, Any] = field(default_factory=dict)

    async def mark_success(
        self, session: AsyncSession, counts: dict[str, Any] | None = None
    ) -> None:
        """Set the run to ``success`` in the caller's ``session``; never commits.

        ``counts`` (merged over ``self.counts``, plus ``bytes_downloaded`` and ``bulk_size``)
        becomes the run summary. The caller's commit makes the row ``success``; a rollback
        leaves it ``running`` and the exit of the block then records ``failed``.
        """
        run = await repository.get_sync_run(session, self.run_id)
        if run is None:
            raise BulkDownloadError(f"sync run {self.run_id} does not exist")
        run.status = "success"
        run.finished_at = _now()
        run.error = ""
        run.counts = {
            **self.counts,
            **(counts or {}),
            "bytes_downloaded": self.bytes_written,
            "bulk_size": self.info.size,
        }


def _parse_updated_at(value: object) -> datetime:
    if not isinstance(value, str):
        raise BulkDownloadError("bulk-data entry has no updated_at")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise BulkDownloadError(f"bulk-data updated_at is not a date: {value!r}") from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _parse_entry(kind: str, by_type: dict[str, list[Any]]) -> BulkFileInfo:
    entries = by_type.get(kind, [])
    if not entries:
        raise BulkDownloadError(f"bulk-data has no {kind} entry")
    if len(entries) > 1:
        raise BulkDownloadError(f"bulk-data has {len(entries)} {kind} entries")
    entry = entries[0]
    uri_field, size_field = "download_uri", "size"
    if uri_field not in entry and "jsonl_download_uri" in entry:
        uri_field, size_field = "jsonl_download_uri", "compressed_size"
    uri, size = entry.get(uri_field), entry.get(size_field)
    if not isinstance(uri, str) or not uri:
        raise BulkDownloadError(f"{kind} entry has no {uri_field}")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise BulkDownloadError(f"{kind} entry has no valid {size_field}")
    return BulkFileInfo(kind, uri, _parse_updated_at(entry.get("updated_at")), size)


def parse_bulk_index_entries(
    document: Any, kinds: tuple[str, ...] = BULK_FILE_KINDS
) -> tuple[dict[str, BulkFileInfo], dict[str, BulkDownloadError]]:
    """Split a ``GET /bulk-data`` document into the usable entries and the per-kind errors.

    Raises:
        BulkDownloadError: if the document itself is malformed (no ``data`` list).
    """
    entries = document.get("data") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise BulkDownloadError("bulk-data response has no data list")
    by_type: dict[str, list[Any]] = {}
    for e in entries:
        if isinstance(e, dict) and isinstance(e.get("type"), str):
            by_type.setdefault(e["type"], []).append(e)
    found: dict[str, BulkFileInfo] = {}
    errors: dict[str, BulkDownloadError] = {}
    for kind in kinds:
        try:
            found[kind] = _parse_entry(kind, by_type)
        except BulkDownloadError as exc:
            errors[kind] = exc
    return found, errors


def parse_bulk_index(
    document: Any, kinds: tuple[str, ...] = BULK_FILE_KINDS
) -> dict[str, BulkFileInfo]:
    """Pick the ``kinds`` entries out of a ``GET /bulk-data`` document.

    Raises:
        BulkDownloadError: if the document is malformed, a requested entry is missing or
            invalid, or a requested ``type`` appears more than once.
    """
    found, errors = parse_bulk_index_entries(document, kinds)
    for error in errors.values():
        raise error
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
        # A finished run (the caller committed its success) is never overwritten.
        if run is not None and run.status == "running":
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

    If the index cannot be read, a ``failed`` run is recorded for every kind. If it is read
    but an entry is missing or invalid, only for those kinds. The error is re-raised.
    """
    factory = session_factory or get_sessionmaker()
    try:
        found, errors = parse_bulk_index_entries(await client.get_json(BULK_INDEX_PATH), kinds)
    except BaseException as exc:
        await _record_failures(factory, dict.fromkeys(kinds, exc))
        raise
    if errors:
        await _record_failures(factory, errors)
        raise next(iter(errors.values()))
    return found


async def _record_failures(factory: SessionFactory, failures: Mapping[str, BaseException]) -> None:
    for kind, error in failures.items():
        await _guarded(
            _record(
                factory, kind=kind, status="failed", bulk_updated_at=None, error=_describe(error)
            )
        )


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
    """Delete the temporary file; a failure is logged, never raised over the real error."""
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        logger.warning("could not delete the temporary bulk file %s", path, exc_info=True)


async def _download(client: ScryfallClient, info: BulkFileInfo, fd: int) -> int:
    """Stream ``info.download_uri`` into the open descriptor ``fd``; return bytes written."""
    written = 0
    with os.fdopen(fd, "wb") as out:
        async with client.stream_bulk(info.download_uri) as response:
            encoding = response.headers.get("Content-Encoding", "").strip().lower()
            limit = info.size if encoding in ("", "identity") else MAX_ENCODED_BULK_BYTES
            async for chunk in response.aiter_bytes(CHUNK_SIZE):
                await asyncio.to_thread(out.write, chunk)
                written += len(chunk)
                if written > limit:
                    raise BulkDownloadError(
                        f"{info.kind}: received more than {limit} bytes, index size is {info.size}"
                    )
            transferred = response.num_bytes_downloaded
            declared = response.headers.get("Content-Length")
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
      and yielded.
    - The caller loads the data in its own session and calls
      :meth:`BulkDownload.mark_success` on that session before its one commit. The service
      never records ``success`` itself.
    - On leaving the block: the run already ``success`` (the caller's transaction committed)
      is left alone. An exception or cancellation (including a failed or incomplete download
      or an unusable temp directory) records ``failed`` with the error, then re-raises. A
      clean exit with the run still ``running`` (never marked, or the caller's transaction
      rolled back) records ``failed`` ("load not confirmed") and raises ``BulkDownloadError``.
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
    name: str | None = None
    try:
        suffix = ".jsonl.gz" if info.download_uri.endswith(".jsonl.gz") else ".json"
        fd, name = tempfile.mkstemp(prefix=f"scryfall-{info.kind}-", suffix=suffix, dir=temp_dir)
        written = await _download(client, info, fd)
        download = BulkDownload(run_id, info, Path(name), written)
        yield download
        if await _status_of(factory, run_id) == "running":
            raise BulkDownloadError(
                f"{info.kind}: load not confirmed: the run was never marked successful "
                "in a committed transaction"
            )
    except BaseException as exc:
        if isinstance(exc, Exception):
            logger.exception("bulk file %s failed", info.kind)
        else:
            logger.warning("bulk file %s interrupted by %s", info.kind, type(exc).__name__)
        await _guarded(_finish(factory, run_id, status="failed", error=_describe(exc)))
        raise
    finally:
        if name is not None:
            _unlink(name)


async def _status_of(session_factory: SessionFactory, run_id: UUID) -> str | None:
    """The committed status of a run, read in a fresh session."""
    async with session_factory() as session:
        run = await repository.get_sync_run(session, run_id)
        return None if run is None else run.status
