"""Queries on the temporary staging tables of the bulk sync, and the merge out of them.

The tables exist only inside the loading transaction (``ON COMMIT DROP``), so they need no
migration. Their columns copy the types of the target table.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Column,
    ColumnElement,
    Integer,
    MetaData,
    Select,
    String,
    Table,
    Text,
    cast,
    delete,
    exists,
    func,
    literal,
    literal_column,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable
from sqlalchemy.sql.base import ReadOnlyColumnCollection
from sqlalchemy.sql.dml import ReturningInsert

ORDINAL = "_ordinal"
RANK = "_rank"


@dataclass(frozen=True)
class Target:
    """A table the sync upserts: its key column and the columns the sync owns."""

    table: Table
    key: str
    columns: tuple[str, ...]
    """Every synced column, the key included. Other columns are never written on update."""

    def staging_table(self) -> Table:
        """The temporary table that holds this target's rows before the merge."""
        return Table(
            f"staging_{self.table.name}",
            MetaData(),
            Column(ORDINAL, Integer, nullable=False),
            Column(RANK, Integer, nullable=False),
            *(Column(name, self.table.c[name].type) for name in self.columns),
            prefixes=["TEMPORARY"],
            postgresql_on_commit="DROP",
        )

    def required(self) -> tuple[str, ...]:
        """The synced columns that may not be null."""
        return tuple(name for name in self.columns if not self.table.c[name].nullable)

    def string_limits(self) -> dict[str, int]:
        """``column -> maximum length`` of the bounded string columns."""
        limits: dict[str, int] = {}
        for name in self.columns:
            kind = self.table.c[name].type
            if isinstance(kind, String) and not isinstance(kind, Text) and kind.length:
                limits[name] = kind.length
        return limits


@dataclass(frozen=True)
class MergeCounts:
    """Rows a merge added and rows it changed (unchanged rows are not written)."""

    inserted: int
    updated: int


async def create(session: AsyncSession, target: Target) -> None:
    """Create the empty staging table in the session's transaction."""
    await session.execute(CreateTable(target.staging_table()))


async def insert_rows(
    session: AsyncSession, target: Target, rows: Sequence[dict[str, Any]]
) -> None:
    """Insert one batch into the staging table."""
    await session.execute(target.staging_table().insert(), list(rows))


async def analyze(session: AsyncSession, target: Target) -> None:
    """Give the planner statistics for the freshly filled staging table."""
    await session.execute(text(f"ANALYZE {target.staging_table().name}"))


async def drop(session: AsyncSession, target: Target) -> None:
    """Drop the staging table (a rollback or the commit would drop it anyway)."""
    await session.execute(text(f"DROP TABLE {target.staging_table().name}"))


def _one_per_key(target: Target, staged: Table) -> Select[Any]:
    """The staged rows reduced to one per key: lowest rank, then first seen."""
    return (
        select(*(staged.c[name] for name in target.columns))
        .ext(distinct_on(staged.c[target.key]))
        .order_by(staged.c[target.key], staged.c[RANK], staged.c[ORDINAL])
    )


async def count_keys(session: AsyncSession, target: Target) -> int:
    """How many distinct keys are staged."""
    staged = target.staging_table()
    result = await session.execute(select(func.count(staged.c[target.key].distinct())))
    return result.scalar_one()


async def count_by(session: AsyncSession, target: Target, column: str) -> dict[str, int]:
    """``value -> number of staged rows`` (one per key) of ``column``."""
    rows = _one_per_key(target, target.staging_table()).subquery()
    stmt = select(rows.c[column], func.count()).group_by(rows.c[column]).order_by(rows.c[column])
    return {row[0]: row[1] for row in await session.execute(stmt)}


async def changed_keys(
    session: AsyncSession,
    target: Target,
    value: Callable[[ReadOnlyColumnCollection[str, Any]], ColumnElement[Any]],
) -> list[Any]:
    """Keys of existing rows whose ``value`` differs in the staged row. Call before the merge."""
    table = target.table
    rows = _one_per_key(target, target.staging_table()).subquery()
    stmt = (
        select(table.c[target.key])
        .join(rows, rows.c[target.key] == table.c[target.key])
        .where(value(table.c).is_distinct_from(value(rows.c)))
        .order_by(table.c[target.key])
    )
    return list((await session.execute(stmt)).scalars())


async def mark_missing(session: AsyncSession, target: Target) -> int:
    """Set ``missing_since`` on target rows with no staged row; return how many were marked."""
    table = target.table
    staged = target.staging_table()
    now = datetime.now(UTC)
    stmt = (
        update(table)
        .where(
            table.c.missing_since.is_(None),
            ~exists().where(staged.c[target.key] == table.c[target.key]),
        )
        .values(missing_since=now, updated_at=now)
        .returning(table.c[target.key])
    )
    return len((await session.execute(stmt)).all())


async def delete_orphans(
    session: AsyncSession, target: Target, column: str, parent: ColumnElement[Any]
) -> int:
    """Remove staged rows whose ``column`` matches no ``parent`` value; return how many."""
    staged = target.staging_table()
    stmt = (
        delete(staged)
        .where(~exists().where(parent == staged.c[column]))
        .returning(staged.c[target.key])
    )
    return len((await session.execute(stmt)).all())


async def free_unique_values(
    session: AsyncSession, target: Target, unique: Sequence[str], placeholder: str
) -> None:
    """Move rows out of the way of a secondary unique index before the merge.

    A row that holds the ``unique`` values a staged row of another key claims, or whose own values
    are about to change (two rows may swap them), gets a placeholder in ``placeholder``. Rows
    still in the file get their real values back from the merge.
    """
    table = target.table
    staged = target.staging_table()
    key = target.key
    value = func.concat("~", func.substr(func.md5(cast(table.c[key], Text)), 1, 31))
    same = [table.c[name] == staged.c[name] for name in unique]
    taken = update(table).where(*same, table.c[key] != staged.c[key])
    moving = update(table).where(
        table.c[key] == staged.c[key],
        tuple_(*(table.c[name] for name in unique)).is_distinct_from(
            tuple_(*(staged.c[name] for name in unique))
        ),
    )
    for statement in (taken, moving):
        await session.execute(statement.values({placeholder: value}))


async def merge(session: AsyncSession, target: Target) -> MergeCounts:
    """Upsert the staged rows into the target, one row per key (lowest rank, then first seen).

    A row is updated only when one of the synced columns differs. Never commits.
    """
    staged = target.staging_table()
    table = target.table
    now = datetime.now(UTC)
    source = _one_per_key(target, staged).add_columns(
        literal(now, table.c.updated_at.type).label("updated_at")
    )
    statement = insert(table).from_select([*target.columns, "updated_at"], source)
    changed = [name for name in target.columns if name != target.key]
    upsert: ReturningInsert[tuple[bool]] = statement.on_conflict_do_update(
        index_elements=[target.key],
        set_={name: statement.excluded[name] for name in [*changed, "updated_at"]},
        where=tuple_(*(table.c[name] for name in changed)).is_distinct_from(
            tuple_(*(statement.excluded[name] for name in changed))
        ),
    ).returning(literal_column("(xmax = 0)").label("inserted"))
    written = upsert.cte("written")
    counts = select(
        func.count().filter(written.c.inserted), func.count().filter(~written.c.inserted)
    )
    inserted, updated = (await session.execute(counts)).one()
    return MergeCounts(inserted, updated)
