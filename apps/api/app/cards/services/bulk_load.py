"""Load a bulk file through a staging table and merge it (S-3.1.4).

Objects are mapped to rows and inserted in batches into a temporary staging table; one
``INSERT ... ON CONFLICT DO UPDATE`` then moves them into the real table. Everything runs in the
caller's session and nothing here commits, so readers see nothing until the caller's single
commit and a failure leaves the real tables unchanged.
"""

import asyncio
from collections.abc import Callable, Generator
from contextlib import closing
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cards import staging
from app.cards.services.bulk_reader import BulkReadError, iter_bulk_objects

MAPPER_ERRORS = (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError)

Row = dict[str, Any]
Mapper = Callable[[dict[str, Any]], Row | None]
"""Map one bulk object to a row of the target's columns; None skips it. A row may carry
``staging.RANK`` (lower wins) to choose between objects that share a key."""


@dataclass(frozen=True)
class StageResult:
    """What one file put into its staging table."""

    objects: int
    skipped: int


def _check_row(index: int, row: Row, target: staging.Target) -> None:
    """Reject here what the merge would reject without saying which object it was."""
    for name in target.required():
        if row[name] is None:
            raise BulkReadError(index, f"{name} is null")
    for name, limit in target.string_limits().items():
        value = row[name]
        if value is None:
            continue
        if not isinstance(value, str):
            raise BulkReadError(index, f"{name} is not a string")
        if len(value) > limit:
            raise BulkReadError(index, f"{name} is longer than {limit} characters")


def _mapped_rows(path: Path, mapper: Mapper, target: staging.Target) -> Generator[Row | None]:
    # ``closing``: an error raised here keeps this frame (and so the open file) alive.
    with closing(iter_bulk_objects(path)) as objects:
        for index, source in enumerate(objects):
            try:
                row = mapper(source)
            except MAPPER_ERRORS as exc:
                raise BulkReadError(index, f"{type(exc).__name__}: {str(exc)[:200]}") from exc
            if row is None:
                yield None
                continue
            _check_row(index, row, target)
            yield {staging.RANK: 0, **row, staging.ORDINAL: index}


async def _next_batch(rows: Generator[Row | None], size: int) -> list[Row | None]:
    """Read and map one batch in a thread; on cancellation, wait for the thread to finish."""
    task = asyncio.ensure_future(asyncio.to_thread(lambda: list(islice(rows, size))))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait({task})  # a running generator cannot be closed
        raise


async def _insert_batch(session: AsyncSession, target: staging.Target, rows: list[Row]) -> None:
    """Insert one batch; when the database rejects it, find and name the failing object."""
    try:
        async with session.begin_nested():
            await staging.insert_rows(session, target, rows)
        return
    except SQLAlchemyError as batch_error:
        for row in rows:
            try:
                async with session.begin_nested():
                    await staging.insert_rows(session, target, [row])
            except SQLAlchemyError as exc:
                reason = type(getattr(exc, "orig", None) or exc).__name__
                raise BulkReadError(
                    row[staging.ORDINAL], f"rejected by the database: {reason}"
                ) from exc
        raise batch_error


async def stage_file(
    session: AsyncSession,
    target: staging.Target,
    path: Path,
    mapper: Mapper,
    *,
    batch_size: int,
) -> StageResult:
    """Create ``target``'s staging table and fill it from ``path``, ``batch_size`` rows at a time.

    Reading and mapping run in a thread, so the event loop (a worker's heartbeat) stays free.
    The file is closed on every path.

    Raises:
        BulkReadError: naming the failing object.
    """
    await staging.create(session, target)
    objects = skipped = 0
    with closing(_mapped_rows(path, mapper, target)) as rows:
        while batch := await _next_batch(rows, batch_size):
            kept = [row for row in batch if row is not None]
            if kept:
                await _insert_batch(session, target, kept)
            objects += len(batch)
            skipped += len(batch) - len(kept)
    await staging.analyze(session, target)
    return StageResult(objects, skipped)
