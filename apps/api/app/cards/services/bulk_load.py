"""Load a bulk file through a staging table and merge it (S-3.1.4).

Objects are mapped to rows and inserted in batches into a temporary staging table; one
``INSERT ... ON CONFLICT DO UPDATE`` then moves them into the real table. Everything runs in the
caller's session and nothing here commits, so readers see nothing until the caller's single
commit and a failure leaves the real tables unchanged.
"""

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cards import staging
from app.cards.services.bulk_reader import BulkReadError, iter_bulk_objects

MAPPER_ERRORS = (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError)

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


def _mapped_rows(path: Path, mapper: Mapper, target: staging.Target) -> Iterator[Row | None]:
    limits = target.string_limits()
    for index, source in enumerate(iter_bulk_objects(path)):
        try:
            row = mapper(source)
        except MAPPER_ERRORS as exc:
            raise BulkReadError(index, f"{type(exc).__name__}: {str(exc)[:200]}") from exc
        if row is None:
            yield None
            continue
        for name, limit in limits.items():
            if len(row[name]) > limit:
                raise BulkReadError(index, f"{name} is longer than {limit} characters")
        yield {staging.RANK: 0, **row, staging.ORDINAL: index}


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

    Raises:
        BulkReadError: naming the failing object (or, for a database error, its batch).
    """
    await staging.create(session, target)
    rows = _mapped_rows(path, mapper, target)
    objects = skipped = 0
    while batch := await asyncio.to_thread(lambda: list(islice(rows, batch_size))):
        kept = [row for row in batch if row is not None]
        try:
            if kept:
                await staging.insert_rows(session, target, kept)
        except DBAPIError as exc:
            raise BulkReadError(
                objects,
                f"batch of objects {objects} to {objects + len(batch) - 1} was rejected: "
                f"{type(exc.orig).__name__}",
            ) from exc
        objects += len(batch)
        skipped += len(batch) - len(kept)
    await staging.analyze(session, target)
    return StageResult(objects, skipped)
