"""Acceptance tests of S-6.2.1 "Create a game in a playgroup" (API part).

Not covered: the override half of the second criterion (a playgroup's own game defaults arrive
with S-2.5.6) and the 403 of the fifth (non-members get 404, as S-2.4.1 requires).
"""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.games import services as games_services
from app.games.models import Game, GameSeat
from app.playgroups import services as playgroup_services
from tests.factories import PlaygroupFactory, create
from tests.playgroup_support import join, make_user

pytestmark = pytest.mark.usefixtures("app_schema")

SHORT_CODE_ALPHABET = set("23456789ABCDEFGHJKMNPQRSTUVWXYZ")


async def _member(
    db_session: AsyncSession, role: str = "member"
) -> tuple[UUID, UUID, dict[str, str]]:
    """A playgroup and one of its members: ``(playgroup_id, player_id, headers)``."""
    playgroup = await create(db_session, PlaygroupFactory)
    playgroup_id = playgroup.id
    _, player_id, headers = await make_user(db_session)
    await join(db_session, playgroup_id, player_id, role)
    return playgroup_id, player_id, headers


async def _post(
    client: httpx.AsyncClient,
    playgroup_id: UUID,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> httpx.Response:
    return await client.post(f"/api/v1/playgroups/{playgroup_id}/games", headers=headers, json=body)


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
async def test_default_settings_create_a_lobby_game_whose_log_begins_with_game_created(
    client: httpx.AsyncClient, db_session: AsyncSession, role: str
) -> None:
    playgroup_id, player_id, headers = await _member(db_session, role)

    response = await _post(client, playgroup_id, headers)

    assert response.status_code == 201, response.text
    game = response.json()
    assert game["status"] == "lobby"
    assert game["starting_life"] == 40
    assert game["commander_damage_threshold"] == 21
    assert game["poison_threshold"] == 10
    assert game["trust_mode"] == "casual"
    assert game["host_player_id"] == str(player_id)
    assert len(game["short_code"]) == 6
    assert set(game["short_code"]) <= SHORT_CODE_ALPHABET
    events = await games_services.read_events_since(db_session, UUID(game["id"]), 0)
    assert events[0].type == "game_created"
    assert events[0].seq == 1
    assert events[0].actor == {"kind": "player", "player_id": str(player_id)}
    assert events[0].payload == {
        "settings": {
            "starting_life": 40,
            "commander_damage_threshold": 21,
            "poison_threshold": 10,
            "trust_mode": "casual",
        }
    }


async def test_settings_are_read_through_game_defaults_and_can_be_overridden(
    client: httpx.AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    playgroup_id, _, headers = await _member(db_session)

    async def house_defaults(
        session: AsyncSession, group_id: UUID
    ) -> playgroup_services.GameDefaults:
        assert group_id == playgroup_id
        return playgroup_services.GameDefaults(starting_life=30, poison_threshold=15)

    monkeypatch.setattr(playgroup_services, "game_defaults", house_defaults)

    inherited = (await _post(client, playgroup_id, headers)).json()
    overridden = (await _post(client, playgroup_id, headers, {"starting_life": 25})).json()

    assert (inherited["starting_life"], inherited["poison_threshold"]) == (30, 15)
    assert (overridden["starting_life"], overridden["poison_threshold"]) == (25, 15)
    events = await games_services.read_events_since(db_session, UUID(inherited["id"]), 0)
    assert events[0].payload["settings"]["starting_life"] == 30
    assert events[0].payload["settings"]["poison_threshold"] == 15


async def test_strict_trust_mode_is_recorded_in_game_created(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    playgroup_id, _, headers = await _member(db_session)

    game = (await _post(client, playgroup_id, headers, {"trust_mode": "strict"})).json()

    assert game["trust_mode"] == "strict"
    events = await games_services.read_events_since(db_session, UUID(game["id"]), 0)
    assert events[0].payload["settings"]["trust_mode"] == "strict"


async def test_the_host_takes_seat_one_by_default(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    playgroup_id, player_id, headers = await _member(db_session)

    game = (await _post(client, playgroup_id, headers)).json()

    assert [(s["seat"], s["player_id"]) for s in game["seats"]] == [(1, str(player_id))]
    rows = (await db_session.execute(select(GameSeat))).scalars().all()
    assert [(r.game_id, r.seat, r.player_id) for r in rows] == [(UUID(game["id"]), 1, player_id)]
    state, last_seq = await games_services.get_snapshot(db_session, UUID(game["id"]))
    assert [(s.seat, s.player_id, s.life) for s in state.seats] == [(1, str(player_id), 40)]
    assert last_seq == game["last_seq"] == 2


async def test_a_host_who_takes_no_seat_only_controls_the_game(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    playgroup_id, player_id, headers = await _member(db_session)

    game = (await _post(client, playgroup_id, headers, {"take_seat": False})).json()

    assert game["seats"] == []
    assert game["host_player_id"] == str(player_id)
    assert (await db_session.execute(select(GameSeat))).first() is None
    state, last_seq = await games_services.get_snapshot(db_session, UUID(game["id"]))
    assert state.seats == []
    assert last_seq == 1


@pytest.mark.parametrize("membership", ["never", "left"])
async def test_a_non_member_cannot_create_a_game(
    client: httpx.AsyncClient, db_session: AsyncSession, membership: str
) -> None:
    playgroup = await create(db_session, PlaygroupFactory)
    playgroup_id = playgroup.id
    _, player_id, headers = await make_user(db_session)
    if membership == "left":
        await join(db_session, playgroup_id, player_id, left=True)

    response = await _post(client, playgroup_id, headers)

    # The story says 403; S-2.4.1 requires 404 for every /playgroups/{id}/... route.
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert (await db_session.execute(select(Game))).first() is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("starting_life", 0),
        ("starting_life", 1000),
        ("commander_damage_threshold", 0),
        ("commander_damage_threshold", 100),
        ("poison_threshold", 0),
        ("poison_threshold", 100),
    ],
)
async def test_an_out_of_range_setting_is_rejected_and_names_the_field(
    client: httpx.AsyncClient, db_session: AsyncSession, field: str, value: int
) -> None:
    playgroup_id, _, headers = await _member(db_session)

    response = await _post(client, playgroup_id, headers, {field: value})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert field in str(response.json()["error"]["details"])
    assert (await db_session.execute(select(Game))).first() is None
