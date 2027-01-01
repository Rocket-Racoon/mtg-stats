"""Player and user creation and lookup. Everything here runs in the caller's session."""

import asyncio
import base64
import json
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError, InvalidCursorError, NotFoundError
from app.core.ids import uuid7
from app.identity import repository
from app.identity.models import AVATAR_COLORS, DISPLAY_NAME_MAX_LENGTH, Player, User
from app.identity.names import display_name_key
from app.identity.services.auth import replace_password
from app.identity.services.passwords import hash_password, validate_password, validate_username

EMAIL_MAX_LENGTH = 320
"""Length of the ``users.email`` column."""

_FORBIDDEN_CATEGORIES = frozenset({"Cc", "Cs"})
"""Unicode categories a display name may not contain: control characters and lone surrogates."""


class InvalidDisplayNameError(DomainError, ValueError):
    """The display name is empty, longer than 32 characters after trimming, or has a control
    character or lone surrogate."""

    code = "invalid_display_name"
    status_code = 422
    default_message = "Display name must be 1 to 32 characters, with no control characters."


class InvalidEmailError(DomainError, ValueError):
    """The email is longer than 320 characters or has a control character or lone surrogate."""

    code = "invalid_email"
    status_code = 422
    default_message = "Email must be at most 320 characters."


class UsernameTakenError(DomainError):
    """A user with this username (compared case-insensitively) already exists."""

    code = "username_taken"
    status_code = 409
    default_message = "Username already taken."


class UserNotFoundError(DomainError):
    """No user has this username."""

    code = "user_not_found"
    status_code = 404
    default_message = "User not found."


class InvalidAvatarColorError(DomainError, ValueError):
    """The avatar color is not one of the palette tokens."""

    code = "invalid_avatar_color"
    status_code = 422
    default_message = "Avatar color is not in the palette."


@dataclass(frozen=True, slots=True)
class PlayerInfo:
    """Read-only view of a player, returned instead of the ORM object."""

    id: UUID
    user_id: UUID | None
    is_guest: bool
    display_name: str
    avatar_color: str
    home_playgroup_id: UUID | None
    merged_into_id: UUID | None
    created_at: datetime
    created_by_id: UUID | None = None


def _to_info(player: Player) -> PlayerInfo:
    return PlayerInfo(
        id=player.id,
        user_id=player.user_id,
        is_guest=player.is_guest,
        display_name=player.display_name,
        avatar_color=player.avatar_color,
        home_playgroup_id=player.home_playgroup_id,
        merged_into_id=player.merged_into_id,
        created_at=player.created_at,
        created_by_id=player.created_by_id,
    )


def default_avatar_color(player_id: UUID) -> str:
    """Return the palette token for a player id (deterministic; UUID v7 low bits are random)."""
    return AVATAR_COLORS[player_id.int % len(AVATAR_COLORS)]


def normalize_display_name(value: str) -> str:
    """Trim a display name and check it is 1 to 32 characters.

    Control characters (Unicode category Cc, which includes NUL) and lone surrogates (Cs) are
    rejected too: Postgres can't store NUL and psycopg can't encode a lone surrogate, so without
    this check they would surface as a 500 instead of ``invalid_display_name``.

    Raises:
        InvalidDisplayNameError: if the trimmed name is empty, too long or contains a control
            character or lone surrogate.
    """
    name = value.strip()
    if not 1 <= len(name) <= DISPLAY_NAME_MAX_LENGTH or any(
        unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in name
    ):
        raise InvalidDisplayNameError(details={"max_length": DISPLAY_NAME_MAX_LENGTH})
    return name


def normalize_email(value: str) -> str:
    """Trim an email and check it fits the column (320 characters, no control characters).

    An empty email stays empty. Control characters and lone surrogates are rejected for the same
    reason as in display names (Postgres can't store NUL, psycopg can't encode surrogates).

    Raises:
        InvalidEmailError: if the trimmed email is too long or has a forbidden character.
    """
    email = value.strip()
    if len(email) > EMAIL_MAX_LENGTH or any(
        unicodedata.category(char) in _FORBIDDEN_CATEGORIES for char in email
    ):
        raise InvalidEmailError(details={"max_length": EMAIL_MAX_LENGTH})
    return email


def _is_username_race(exc: IntegrityError) -> bool:
    """True if the error is a unique violation on the case-insensitive username index."""
    orig = exc.orig
    diag = getattr(orig, "diag", None)
    return (
        getattr(orig, "sqlstate", None) == "23505"
        and getattr(diag, "constraint_name", None) == "uq_users_username_lower"
    )


def _resolve_color(player_id: UUID, avatar_color: str | None) -> str:
    if avatar_color is None:
        return default_avatar_color(player_id)
    if avatar_color not in AVATAR_COLORS:
        raise InvalidAvatarColorError(details={"allowed": list(AVATAR_COLORS)})
    return avatar_color


async def get_player(session: AsyncSession, player_id: UUID) -> PlayerInfo | None:
    """Return the player with this id, or None."""
    player = await repository.get_player(session, player_id)
    return None if player is None else _to_info(player)


MAX_MERGE_HOPS = 10
"""Longest chain of merges ``resolve_merged_player`` follows before giving up."""


async def resolve_merge(
    session: AsyncSession, player_id: UUID
) -> tuple[PlayerInfo | None, PlayerInfo | None]:
    """Return ``(requested, survivor)`` for this id, following ``merged_into_id``.

    ``requested`` is the player with this id (None when unknown). ``survivor`` is the end of the
    merge chain: the player itself when it was never merged, None when the id is unknown or the
    chain ends at a missing row, loops (self-merge included) or is longer than
    ``MAX_MERGE_HOPS``. One query per hop (a chain is almost always 0 or 1 long).
    """
    seen: set[UUID] = set()
    current: UUID = player_id
    first: PlayerInfo | None = None
    for _ in range(MAX_MERGE_HOPS + 1):
        if current in seen:
            return first, None
        seen.add(current)
        player = await repository.get_player(session, current)
        if player is None:
            return first, None
        info = _to_info(player)
        first = first or info
        if player.merged_into_id is None:
            return first, info
        current = player.merged_into_id
    return first, None


async def resolve_merged_player(session: AsyncSession, player_id: UUID) -> PlayerInfo | None:
    """The surviving player at the end of this player's merge chain (see ``resolve_merge``)."""
    return (await resolve_merge(session, player_id))[1]


async def get_players(
    session: AsyncSession, player_ids: Collection[UUID]
) -> dict[UUID, PlayerInfo]:
    """Return the players with these ids in one query; missing ids are absent."""
    if not player_ids:
        return {}
    return {p.id: _to_info(p) for p in await repository.get_players(session, player_ids)}


async def get_players_and_own(
    session: AsyncSession, player_ids: Collection[UUID], user_id: UUID
) -> tuple[UUID | None, dict[UUID, PlayerInfo]]:
    """The user's player id (None without one) and the players by id, in one query.

    The mapping holds every found id of ``player_ids`` and also the user's own player.
    """
    players = await repository.get_players_or_of_user(session, player_ids, user_id)
    own = next((p.id for p in players if p.user_id == user_id), None)
    return own, {p.id: _to_info(p) for p in players}


async def get_player_for_user(session: AsyncSession, user_id: UUID) -> PlayerInfo | None:
    """Return the player that belongs to this user, or None."""
    player = await repository.get_player_for_user(session, user_id)
    return None if player is None else _to_info(player)


async def create_guest_player(
    session: AsyncSession,
    *,
    display_name: str,
    avatar_color: str | None = None,
    home_playgroup_id: UUID | None = None,
    created_by_id: UUID | None = None,
) -> PlayerInfo:
    """Create a guest player (no user, so no credentials). Flushes; the caller commits.

    ``home_playgroup_id`` and ``created_by_id`` (the adding player) are stored as given. Name
    uniqueness inside the playgroup is the caller's job (``playgroups`` does it under a lock).
    """
    name = normalize_display_name(display_name)
    player_id = uuid7()
    player = Player(
        id=player_id,
        user_id=None,
        is_guest=True,
        display_name=name,
        avatar_color=_resolve_color(player_id, avatar_color),
        home_playgroup_id=home_playgroup_id,
        created_by_id=created_by_id,
    )
    repository.add_player(session, player)
    await session.flush()
    return _to_info(player)


async def list_guest_players(session: AsyncSession, playgroup_id: UUID) -> list[PlayerInfo]:
    """The guests whose home is this playgroup (merged guests excluded), in one query."""
    return [_to_info(p) for p in await repository.get_guests_of_playgroup(session, playgroup_id)]


@dataclass(frozen=True, slots=True)
class PlayerPage:
    """One page of players and the cursor of the next one (None on the last page)."""

    items: list[PlayerInfo]
    next_cursor: str | None


_PLAYER_CURSOR_ID = "players:g,k,id"
_PLAYER_CURSOR_MAX_LENGTH = 4096


def _encode_player_cursor(group: int, key: str, player_id: UUID) -> str:
    payload = [_PLAYER_CURSOR_ID, group, key, str(player_id)]
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_player_cursor(cursor: str) -> tuple[int, str, UUID]:
    """Decode a player cursor; any defect is an ``InvalidCursorError``."""
    try:
        if len(cursor) > _PLAYER_CURSOR_MAX_LENGTH:
            raise ValueError("cursor too long")
        raw = base64.urlsafe_b64decode(cursor.encode("ascii") + b"=" * (-len(cursor) % 4))
        payload = json.loads(raw)
        if (
            not isinstance(payload, list)
            or len(payload) != 4
            or payload[0] != _PLAYER_CURSOR_ID
            or type(payload[1]) is not int
            or payload[1] not in (0, 1)
            or not isinstance(payload[2], str)
            or "\0" in payload[2]
            or not isinstance(payload[3], str)
        ):
            raise ValueError("wrong shape")
        payload[2].encode("utf-8")  # a lone surrogate raises UnicodeEncodeError (a ValueError)
        return payload[1], payload[2], UUID(payload[3])
    except (ValueError, RecursionError) as exc:
        raise InvalidCursorError from exc


async def search_playgroup_players(
    session: AsyncSession,
    *,
    member_ids: Collection[UUID],
    guest_playgroup_id: UUID,
    query: str | None,
    cursor: str | None,
    limit: int,
) -> PlayerPage:
    """One page of a playgroup's players, members first and then guests (S-2.2.4).

    ``member_ids`` are the players that count as members (``playgroups`` owns membership and
    passes them in); the guests are the unmerged guests whose home is ``guest_playgroup_id``.
    Both groups are ordered by the name key (:func:`display_name_key`, compared by code point,
    so "Alvaro" and "alvaro" and "Álvaro" sit together), then by id. The filter keeps names
    with a word that starts with the key of ``query`` (word starts follow a space or a hyphen);
    a missing query, or one whose key is empty (spaces or invisible characters only), keeps
    everyone. Case, accents and invisible characters are ignored, as for guest-name uniqueness,
    because both use the stored key. One SQL statement, whatever the size of the group.

    The cursor is ``(group, key, id)`` of the last row, so a page boundary is exact across the
    member to guest switch. Rows that nobody changed between two requests are never skipped or
    repeated; a row added meanwhile shows up iff it sorts after the cursor, and a renamed row
    shows up according to its new position (so it can appear twice, or not at all, in one scan).

    Raises:
        InvalidCursorError: the cursor is malformed.
    """
    members = set(member_ids)
    after = None if cursor is None else _decode_player_cursor(cursor)
    key = "" if query is None else display_name_key(query)
    rows = await repository.search_playgroup_players(
        session,
        member_ids=members,
        playgroup_id=guest_playgroup_id,
        key=key,
        after=after,
        limit=limit + 1,
    )
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = _encode_player_cursor(
            0 if last.id in members else 1, last.display_name_key, last.id
        )
    return PlayerPage(items=[_to_info(p) for p in page], next_cursor=next_cursor)


async def rename_guest_player(
    session: AsyncSession, player_id: UUID, *, display_name: str
) -> PlayerInfo:
    """Change a guest's display name. Flushes; the caller commits.

    Raises:
        NotFoundError: if the player does not exist, is not a guest, or was merged into an account.
        InvalidDisplayNameError: if the name breaks the rules.
    """
    player = await repository.get_player(session, player_id)
    if player is None or not player.is_guest or player.merged_into_id is not None:
        raise NotFoundError
    player.set_display_name(normalize_display_name(display_name))
    await session.flush()
    return _to_info(player)


async def create_user_with_player(
    session: AsyncSession,
    *,
    username: str,
    password: str,
    display_name: str,
    email: str = "",
    is_site_admin: bool = False,
    avatar_color: str | None = None,
    password_hash: str | None = None,
) -> PlayerInfo:
    """Create a user and its one player in the caller's session. Flushes; the caller commits.

    Validates the username, password and display name (in that order) before writing, then hashes
    the password, unless ``password_hash`` is given. It must be ``hash_password(password)``, made
    by the caller off the event loop; it is stored as is, nothing is hashed here, and a value not
    starting with ``$argon2id$`` raises ``ValueError``. The password is never logged or put in an
    error.

    Raises:
        InvalidUsernameError: if the username breaks the rules.
        InvalidPasswordError: if the password breaks the rules.
        InvalidDisplayNameError: if the display name breaks the rules.
        InvalidEmailError: if the email is too long or has a control character.
        UsernameTakenError: if the username exists, by pre-check or by losing a race.
    """
    validate_username(username)
    validate_password(password)
    if password_hash is not None and not password_hash.startswith("$argon2id$"):
        raise ValueError("password_hash must be an argon2id hash from hash_password")
    name = normalize_display_name(display_name)
    normalized_email = normalize_email(email)
    player_id = uuid7()
    color = _resolve_color(player_id, avatar_color)
    if await repository.get_user_by_username(session, username) is not None:
        raise UsernameTakenError
    user = User(
        username=username,
        email=normalized_email,
        password_hash=password_hash if password_hash is not None else hash_password(password),
        is_site_admin=is_site_admin,
    )
    try:
        async with session.begin_nested():
            repository.add_user(session, user)
            await session.flush()
    except IntegrityError as exc:
        if _is_username_race(exc):
            raise UsernameTakenError from None
        raise
    player = Player(
        id=player_id,
        user_id=user.id,
        is_guest=False,
        display_name=name,
        avatar_color=color,
    )
    repository.add_player(session, player)
    await session.flush()
    return _to_info(player)


async def set_password(session: AsyncSession, *, username: str, password: str) -> None:
    """Replace a user's password hash and stamp ``password_changed_at``.

    Also revokes all of the user's refresh tokens. Flushes; never commits.

    Raises:
        InvalidPasswordError: if the password breaks the rules.
        UserNotFoundError: if no user has this username (case-insensitive).
    """
    validate_password(password)
    user = await repository.get_user_by_username(session, username, for_update=True)
    if user is None:
        raise UserNotFoundError
    await replace_password(session, user, await asyncio.to_thread(hash_password, password))
