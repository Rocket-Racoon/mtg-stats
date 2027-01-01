"""Internals of game creation that need the database: code collisions and column mirroring."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.games import services as games_services
from app.games.models import Game
from app.games.services import create as create_module
from app.playgroups import services as playgroup_services
from tests.factories import PlaygroupFactory, create
from tests.playgroup_support import join, make_user

pytestmark = pytest.mark.usefixtures("app_schema")


async def _access(db_session: AsyncSession) -> playgroup_services.MembershipInfo:
    playgroup = await create(db_session, PlaygroupFactory)
    playgroup_id = playgroup.id
    user_id, player_id, _ = await make_user(db_session)
    await join(db_session, playgroup_id, player_id)
    access = await playgroup_services.get_membership(
        db_session, playgroup_id=playgroup_id, user_id=user_id
    )
    assert access is not None
    return access


async def test_a_code_held_by_an_open_game_is_drawn_again(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    access = await _access(db_session)
    codes = iter(["AAAAAA", "AAAAAA", "BBBBBB"])
    monkeypatch.setattr(create_module, "generate_short_code", lambda: next(codes))

    first = await games_services.create_game(db_session, access)
    second = await games_services.create_game(db_session, access)

    assert (first.short_code, second.short_code) == ("AAAAAA", "BBBBBB")


async def test_creation_gives_up_when_every_code_is_taken(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    access = await _access(db_session)
    monkeypatch.setattr(create_module, "generate_short_code", lambda: "AAAAAA")
    await games_services.create_game(db_session, access)

    with pytest.raises(IntegrityError):
        await games_services.create_game(db_session, access)


async def test_status_and_settings_columns_follow_appended_events(
    db_session: AsyncSession,
) -> None:
    access = await _access(db_session)
    game = await games_services.create_game(db_session, access)

    result = await games_services.append_event(
        db_session,
        game.id,
        {
            "event_id": str(uuid4()),
            "game_id": str(game.id),
            "type": "settings_changed",
            "payload": {"starting_life": 30, "trust_mode": "strict"},
            "on_behalf_of_seat": None,
            "v": games_services.SCHEMA_VERSION,
        },
        actor=games_services.Actor(kind="player", player_id=str(access.player_id)),
    )

    assert isinstance(result, games_services.Appended)
    row = await _row(db_session, game.id)
    assert (row.status, row.starting_life, row.trust_mode) == ("lobby", 30, "strict")


async def _row(db_session: AsyncSession, game_id: UUID) -> Game:
    statement = select(Game).where(Game.id == game_id).execution_options(populate_existing=True)
    return (await db_session.execute(statement)).scalar_one()
