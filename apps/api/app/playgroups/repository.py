"""Queries on the ``playgroups`` domain's own tables."""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import ColumnElement, Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.playgroups.models import Invite, Membership, Playgroup


def add_invite(session: AsyncSession, invite: Invite) -> None:
    """Add an invite to the session."""
    session.add(invite)


def invites_created_by(user_id: UUID) -> Select[Invite]:
    """A select of the site-level invites this user created (no playgroup; paged later)."""
    return select(Invite).where(Invite.created_by == user_id, Invite.playgroup_id.is_(None))


def invites_of_playgroup(playgroup_id: UUID) -> Select[Invite]:
    """A select of every invite bound to this playgroup (ordering and paging are applied later)."""
    return select(Invite).where(Invite.playgroup_id == playgroup_id)


async def get_invite_by_hash(
    session: AsyncSession, token_hash: str, *, for_update: bool = False
) -> Invite | None:
    """Return the invite with this token hash, or None; optionally ``SELECT ... FOR UPDATE``."""
    stmt = select(Invite).where(Invite.token_hash == token_hash)
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_invite_for_update(session: AsyncSession, invite_id: UUID) -> Invite | None:
    """Return the invite with this id, locked with ``SELECT ... FOR UPDATE``, or None."""
    stmt = (
        select(Invite)
        .where(Invite.id == invite_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_invite_of(session: AsyncSession, invite_id: UUID, user_id: UUID) -> Invite | None:
    """Return this site-level invite if ``user_id`` created it, else None."""
    result = await session.execute(
        select(Invite).where(
            Invite.id == invite_id,
            Invite.created_by == user_id,
            Invite.playgroup_id.is_(None),
        )
    )
    return result.scalar_one_or_none()


async def get_playgroup_invite(
    session: AsyncSession, playgroup_id: UUID, invite_id: UUID
) -> Invite | None:
    """Return this invite if it is bound to the playgroup, else None."""
    result = await session.execute(
        select(Invite).where(Invite.id == invite_id, Invite.playgroup_id == playgroup_id)
    )
    return result.scalar_one_or_none()


async def get_playgroup(session: AsyncSession, playgroup_id: UUID) -> Playgroup | None:
    """Return the playgroup, or None."""
    return await session.get(Playgroup, playgroup_id)


def add_playgroup(session: AsyncSession, playgroup: Playgroup) -> None:
    """Add a playgroup to the session."""
    session.add(playgroup)


def add_membership(session: AsyncSession, membership: Membership) -> None:
    """Add a membership to the session."""
    session.add(membership)


async def get_active_membership(
    session: AsyncSession, playgroup_id: UUID, player_id: UUID, *, fresh: bool = False
) -> Membership | None:
    """The player's active membership of the playgroup (with the playgroup loaded), or None.

    ``fresh`` refreshes an instance already in the session (``populate_existing``), so the role
    is the committed one even if this session read the row earlier. Use it after taking a lock.
    """
    stmt = (
        select(Membership)
        .options(joinedload(Membership.playgroup))
        .where(
            Membership.playgroup_id == playgroup_id,
            Membership.player_id == player_id,
            Membership.left_at.is_(None),
        )
    )
    if fresh:
        stmt = stmt.execution_options(populate_existing=True)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


def active_memberships_of(player_id: UUID) -> Select[Membership]:
    """A select of the player's active memberships, with each playgroup eager-loaded.

    Ordering and paging are applied later.
    """
    return (
        select(Membership)
        .options(joinedload(Membership.playgroup))
        .where(Membership.player_id == player_id, Membership.left_at.is_(None))
    )


async def lock_active_memberships(session: AsyncSession, playgroup_id: UUID) -> list[Membership]:
    """Every active membership of the playgroup, locked with ``SELECT ... FOR NO KEY UPDATE``.

    A role change touches no key column, so the weaker lock suffices. Rows are locked in id
    order so two callers never deadlock. ``populate_existing`` refreshes instances already in
    the session, so the roles returned are the committed ones.
    """
    result = await session.execute(
        select(Membership)
        .where(Membership.playgroup_id == playgroup_id, Membership.left_at.is_(None))
        .order_by(Membership.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars())


async def lock_playgroup(session: AsyncSession, playgroup_id: UUID) -> Playgroup | None:
    """Return the playgroup locked ``SELECT ... FOR UPDATE``, or None.

    The lock serialises guest creation and renaming of one playgroup (S-2.3.1). It also makes a
    membership insert (a ``FOR KEY SHARE`` on this row, taken by the foreign key check) wait
    until the transaction ends, so a member cannot join between the name check and the guest
    insert.

    It must stay ``FOR UPDATE``: ``FOR NO KEY UPDATE`` (used elsewhere, for example by
    ``games``) does not conflict with ``FOR KEY SHARE`` and would silently reopen that race.
    The cost is that any other insert referencing this playgroup (invite creation, game
    creation, joins) waits for the lock holder too; keep the transaction short.
    """
    result = await session.execute(
        select(Playgroup)
        .where(Playgroup.id == playgroup_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def active_member_player_ids(session: AsyncSession, playgroup_id: UUID) -> list[UUID]:
    """The player ids of the playgroup's active members."""
    result = await session.execute(
        select(Membership.player_id).where(
            Membership.playgroup_id == playgroup_id, Membership.left_at.is_(None)
        )
    )
    return list(result.scalars())


async def active_member_roles(session: AsyncSession, playgroup_id: UUID) -> dict[UUID, str]:
    """The role of each active member of the playgroup, by player id, in one query."""
    result = await session.execute(
        select(Membership.player_id, Membership.role).where(
            Membership.playgroup_id == playgroup_id, Membership.left_at.is_(None)
        )
    )
    return {row.player_id: row.role for row in result.all()}


async def common_playgroups(
    session: AsyncSession,
    viewer_player_id: UUID,
    target_player_id: UUID,
    target_home_playgroup_id: UUID | None,
) -> list[Playgroup]:
    """The playgroups the viewer is an active member of and the target is tied to, in one query.

    The target is tied to a playgroup by an active membership or, for a guest, by
    ``target_home_playgroup_id`` (a guest has no membership until S-2.3.x). Ordered by name, id.
    """
    target_groups = select(Membership.playgroup_id).where(
        Membership.player_id == target_player_id, Membership.left_at.is_(None)
    )
    tied: ColumnElement[bool] = Playgroup.id.in_(target_groups)
    if target_home_playgroup_id is not None:
        tied = or_(tied, Playgroup.id == target_home_playgroup_id)
    viewer_groups = select(Membership.playgroup_id).where(
        Membership.player_id == viewer_player_id, Membership.left_at.is_(None)
    )
    result = await session.execute(
        select(Playgroup)
        .where(Playgroup.id.in_(viewer_groups), tied)
        .order_by(Playgroup.name, Playgroup.id)
    )
    return list(result.scalars())


async def memberships_of_players(
    session: AsyncSession, playgroup_id: UUID, player_ids: Collection[UUID]
) -> list[tuple[UUID, bool]]:
    """``(player_id, is_active)`` of every membership row, past ones included, in one query."""
    result = await session.execute(
        select(Membership.player_id, Membership.left_at.is_(None)).where(
            Membership.playgroup_id == playgroup_id, Membership.player_id.in_(set(player_ids))
        )
    )
    return [(row[0], row[1]) for row in result.all()]


async def active_playgroup_ids(session: AsyncSession, player_id: UUID) -> list[UUID]:
    """The playgroups the player is an active member of."""
    result = await session.execute(
        select(Membership.playgroup_id).where(
            Membership.player_id == player_id, Membership.left_at.is_(None)
        )
    )
    return list(result.scalars())


async def memberships_across(
    session: AsyncSession, playgroup_ids: Collection[UUID], player_ids: Collection[UUID]
) -> list[tuple[UUID, bool]]:
    """:func:`memberships_of_players` over several playgroups, in one query."""
    result = await session.execute(
        select(Membership.player_id, Membership.left_at.is_(None)).where(
            Membership.playgroup_id.in_(set(playgroup_ids)),
            Membership.player_id.in_(set(player_ids)),
        )
    )
    return [(row[0], row[1]) for row in result.all()]
