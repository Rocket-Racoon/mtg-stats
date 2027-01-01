"""Win rates by player, deck or commander (S-7.1.2), from the per-seat facts.

The database adds up the facts per group. Names live in other domains, so the groups are named,
sorted and paged here: a request reads every group once (there are few, however many games) and
runs a fixed number of queries.
"""

import base64
import json
import re
from bisect import bisect_right
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from fractions import Fraction
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.cards import services as card_services
from app.core.errors import InvalidCursorError, PermissionDeniedError
from app.core.paging import MAX_CURSOR_LENGTH, PageParams
from app.decks import services as deck_services
from app.identity import services as identity_services
from app.playgroups import services as playgroup_services
from app.stats import repository
from app.stats.repository import WinRateGroup

__all__ = [
    "CommanderRef",
    "WinRateGroup",
    "WinRateRow",
    "WinRateSort",
    "WinRates",
    "list_win_rates",
]

WinRateSort = Literal["win_rate", "games", "name"]

DELETED_PLAYER_NAME = "Deleted player"
_UNKNOWN_DECK_NAME = "Unknown deck"
_UNKNOWN_CARD_NAME = "Unknown card"
# A card name may itself contain "+", so only split where the next part of the key starts: a
# name-only part, or a complete card id.
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_KEY_SEPARATOR = re.compile(rf"\+(?=name:|{_UUID}(?:\+|$))")
_SORT_NAME_LENGTH = 100  # keeps the cursor short


@dataclass(frozen=True)
class CommanderRef:
    """One commander of a row; ``card_id`` is None when it was entered by name only."""

    card_id: UUID | None
    name: str


@dataclass(frozen=True)
class WinRateRow:
    """The figures of one player, deck or commander (pair)."""

    id: str
    name: str
    games: int
    wins: int
    draws: int
    player_id: UUID | None = None
    deck_id: UUID | None = None
    commanders: tuple[CommanderRef, ...] = field(default=())
    is_guest: bool = False
    is_former_member: bool = False

    @property
    def win_rate(self) -> float:
        """Wins over games; a draw is not a win."""
        return self.wins / self.games


@dataclass(frozen=True)
class WinRates:
    """One page of rows and the time zone the date filters were read in."""

    items: list[WinRateRow]
    next_cursor: str | None
    time_zone: str


def _start_of(day: date, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone)


async def _scope(session: AsyncSession, user_id: UUID, playgroup_id: UUID | None) -> list[UUID]:
    """The playgroups the figures cover, after the permission check."""
    if playgroup_id is not None:
        membership = await playgroup_services.get_membership(
            session, playgroup_id=playgroup_id, user_id=user_id
        )
        if membership is None:
            raise PermissionDeniedError
        return [playgroup_id]
    player = await identity_services.get_player_for_user(session, user_id)
    if player is None:
        return []
    return await playgroup_services.member_playgroup_ids(session, player.id)


async def _player_rows(
    session: AsyncSession,
    playgroup_ids: Collection[UUID],
    groups: list[tuple[Any, int, int, int]],
) -> list[WinRateRow]:
    ids = [key for key, *_ in groups]
    players = await identity_services.get_players(session, ids)
    standing = await playgroup_services.membership_standing_across(
        session, playgroup_ids=playgroup_ids, player_ids=ids
    )
    rows = []
    for key, games, wins, draws in groups:
        player = players.get(key)
        rows.append(
            WinRateRow(
                id=str(key),
                name=DELETED_PLAYER_NAME if player is None else player.display_name,
                games=games,
                wins=wins,
                draws=draws,
                player_id=key,
                is_guest=player is not None and player.is_guest,
                is_former_member=key in standing.former,
            )
        )
    return rows


async def _deck_rows(
    session: AsyncSession, groups: list[tuple[Any, int, int, int]]
) -> list[WinRateRow]:
    names = await deck_services.deck_names(session, [key for key, *_ in groups])
    return [
        WinRateRow(
            id=str(key),
            name=names.get(key, _UNKNOWN_DECK_NAME),
            games=games,
            wins=wins,
            draws=draws,
            deck_id=key,
        )
        for key, games, wins, draws in groups
    ]


def _commander_parts(key: str) -> list[UUID | str]:
    parts: list[UUID | str] = []
    for part in _KEY_SEPARATOR.split(key):
        if part.startswith("name:"):
            parts.append(part.removeprefix("name:"))
            continue
        try:
            parts.append(UUID(part))
        except ValueError:
            parts.append(part)
    return parts


async def _commander_rows(
    session: AsyncSession, groups: list[tuple[Any, int, int, int]]
) -> list[WinRateRow]:
    parts = {key: _commander_parts(key) for key, *_ in groups}
    names = await card_services.get_card_names(
        session, {p for entry in parts.values() for p in entry if isinstance(p, UUID)}
    )
    rows = []
    for key, games, wins, draws in groups:
        commanders = sorted(
            (
                CommanderRef(part, names.get(part, _UNKNOWN_CARD_NAME))
                if isinstance(part, UUID)
                else CommanderRef(None, part)
                for part in parts[key]
            ),
            key=lambda c: (identity_services.display_name_key(c.name), str(c.card_id)),
        )
        rows.append(
            WinRateRow(
                id=key,
                name=" + ".join(c.name for c in commanders),
                games=games,
                wins=wins,
                draws=draws,
                commanders=tuple(commanders),
            )
        )
    return rows


def _sort_values(row: WinRateRow, sort: WinRateSort) -> list[Any]:
    if sort == "win_rate":
        return [row.wins, row.games]
    if sort == "games":
        return [row.games]
    return [identity_services.display_name_key(row.name)[:_SORT_NAME_LENGTH]]


def _order_key(values: list[Any], row_id: str, sort: WinRateSort) -> tuple[Any, str]:
    """Best first for ``win_rate`` and ``games``, A to Z for ``name``; then by row id."""
    if sort == "win_rate":
        wins, games = values
        return -Fraction(wins, games), row_id  # exact: equal ratios tie
    if sort == "games":
        return -values[0], row_id
    return values[0], row_id


def _encode_cursor(ident: str, row: WinRateRow, sort: WinRateSort) -> str:
    payload = [ident, *_sort_values(row, sort), row.id]
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(ident: str, cursor: str, sort: WinRateSort) -> tuple[Any, str]:
    try:
        if len(cursor) > MAX_CURSOR_LENGTH:
            raise ValueError("cursor too long")
        raw = base64.urlsafe_b64decode(cursor.encode("ascii") + b"=" * (-len(cursor) % 4))
        payload = json.loads(raw)
        shapes: dict[str, list[type]] = {"win_rate": [int, int], "games": [int], "name": [str]}
        types = shapes[sort]
        if not isinstance(payload, list) or [type(v) for v in payload] != [str, *types, str]:
            raise ValueError("wrong shape")
        if payload[0] != ident:
            raise ValueError("cursor made for a different grouping or sort")
        if any(isinstance(v, str) and "\x00" in v for v in payload):
            raise ValueError("NUL in string")
        counts = payload[1:-1]
        if sort != "name" and not (counts[-1] >= 1 and 0 <= counts[0] <= counts[-1]):
            raise ValueError("impossible counts")
        return _order_key(payload[1:-1], payload[-1], sort)
    except (ValueError, ZeroDivisionError, RecursionError) as exc:
        raise InvalidCursorError from exc


async def list_win_rates(
    session: AsyncSession,
    *,
    user_id: UUID,
    group_by: WinRateGroup,
    playgroup_id: UUID | None,
    date_from: date | None,
    date_to: date | None,
    time_zone: str,
    sort: WinRateSort,
    params: PageParams,
) -> WinRates:
    """One page of win rates over the games of one playgroup, or of all the caller's.

    ``date_from`` and ``date_to`` are inclusive end dates in ``time_zone`` (an IANA name).

    Raises:
        PermissionDeniedError: ``playgroup_id`` is not a playgroup the user is a member of.
        InvalidCursorError: the cursor is malformed or made for another grouping or sort.
    """
    ident = f"{group_by}:{sort}"
    after = None if params.cursor is None else _decode_cursor(ident, params.cursor, sort)
    zone = ZoneInfo(time_zone)
    playgroup_ids = await _scope(session, user_id, playgroup_id)
    if not playgroup_ids:
        return WinRates([], None, time_zone)
    groups = await repository.count_win_rate_groups(
        session,
        repository.win_rate_groups(
            group_by,
            playgroup_ids,
            ended_from=None if date_from is None else _start_of(date_from, zone),
            ended_before=None if date_to is None else _start_of(date_to + timedelta(days=1), zone),
        ),
    )
    if group_by == "player":
        rows = await _player_rows(session, playgroup_ids, groups)
    elif group_by == "deck":
        rows = await _deck_rows(session, groups)
    else:
        rows = await _commander_rows(session, groups)

    def order(row: WinRateRow) -> tuple[Any, str]:
        return _order_key(_sort_values(row, sort), row.id, sort)

    rows.sort(key=order)
    start = 0 if after is None else bisect_right(rows, after, key=order)
    items = rows[start : start + params.limit]
    more = start + params.limit < len(rows)
    next_cursor = _encode_cursor(ident, items[-1], sort) if more else None
    return WinRates(items, next_cursor, time_zone)
