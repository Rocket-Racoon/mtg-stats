"""Unit tests of the guest game token and ``get_game_actor`` (S-2.3.2).

``games`` has no player-action routes yet (S-6.3.2), so a test-only route stands in for one.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from fastapi import FastAPI

from app.core.auth import (
    CurrentUserDep,
    InvalidTokenError,
    TokenType,
    decode_guest_token,
    decode_token,
    issue_guest_token,
    issue_token,
)
from app.core.config import get_settings
from app.core.db import AppSession
from app.core.errors import NotFoundError, PermissionDeniedError
from app.games import repository
from app.games.core import initial_state
from app.games.services import GameActorDep, guest_access_deadline
from app.games.services import issue_guest_token as issue_game_guest_token
from tests.factories import (
    GameFactory,
    GuestPlayerFactory,
    PlayerFactory,
    PlaygroupFactory,
    UserFactory,
    create,
)

# The test database is never migrated: build the real tables in the rolled-back transaction.
pytestmark = pytest.mark.usefixtures("app_schema")

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class Table:
    """A persisted game with a guest seated in it, plus a user and their player."""

    def __init__(self, game_id: UUID, guest_id: UUID, user_id: UUID, member_id: UUID) -> None:
        self.game_id = game_id
        self.guest_id = guest_id
        self.user_id = user_id
        self.member_id = member_id


async def make_table(session: AppSession, *, phase: str = "active") -> Table:
    group = await create(session, PlaygroupFactory)
    user = await create(session, UserFactory)
    member = await create(session, PlayerFactory, user_id=user.id)
    guest = await create(session, GuestPlayerFactory)
    game_id = uuid4()
    state = initial_state(str(game_id)).to_json_value()
    state["phase"] = phase
    state["seats"] = [{"seat": 1, "player_id": str(guest.id), "name": "Guest"}]
    await create(session, GameFactory, id=game_id, playgroup_id=group.id, state=state)
    await session.commit()  # a refused request rolls back the shared session
    return Table(game_id, guest.id, user.id, member.id)


async def log_event(session: AppSession, game_id: UUID, seq: int, type_: str, ts: datetime) -> None:
    await repository.append(
        session,
        game_id=game_id,
        seq=seq,
        event_id=uuid4(),
        type=type_,
        payload={},
        actor={"kind": "system", "player_id": None},
        on_behalf_of_seat=None,
        ts=ts,
        v=1,
    )
    await session.commit()


async def set_phase(session: AppSession, game_id: UUID, phase: str) -> None:
    game = await repository.lock_game(session, game_id)
    assert game is not None
    game.state = {**game.state, "phase": phase}
    await session.flush()


@pytest.fixture
def game_route(api_app: FastAPI) -> FastAPI:
    async def act(game_id: UUID, actor: GameActorDep) -> dict[str, Any]:
        return {"kind": actor.kind, "player_id": str(actor.player_id)}

    async def whoami(user: CurrentUserDep) -> dict[str, str]:
        return {"id": str(user.id)}

    api_app.add_api_route("/api/v1/_test/games/{game_id}/act", act, methods=["POST"])
    api_app.add_api_route("/api/v1/_test/whoami", whoami, methods=["GET"])
    return api_app


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def ago(**delta: float) -> datetime:
    return datetime.now(UTC) - timedelta(**delta)


# --- token shape --------------------------------------------------------------------------


def test_guest_token_claims_and_seven_day_expiry() -> None:
    player_id, game_id = uuid4(), uuid4()
    issued = issue_guest_token(player_id, game_id, now=NOW)
    claims = jwt.decode(issued.token, options={"verify_signature": False})
    assert claims["type"] == "guest"
    assert claims["player_id"] == str(player_id)
    assert claims["game_id"] == str(game_id)
    assert claims["exp"] - claims["iat"] == 7 * 24 * 3600
    assert issued.expires_in == 7 * 24 * 3600


def test_guest_token_hard_cap_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUEST_TOKEN_MAX_DAYS", "3")
    get_settings.cache_clear()
    try:
        issued = issue_guest_token(uuid4(), uuid4(), now=NOW)
    finally:
        get_settings.cache_clear()
    assert issued.expires_in == 3 * 24 * 3600


def test_decode_guest_token_round_trips() -> None:
    player_id, game_id = uuid4(), uuid4()
    claims = decode_guest_token(issue_guest_token(player_id, game_id).token)
    assert (claims.player_id, claims.game_id) == (player_id, game_id)


@pytest.mark.parametrize("expected", ["access", "refresh"])
def test_user_token_decoder_rejects_guest_token(expected: TokenType) -> None:
    token = issue_guest_token(uuid4(), uuid4()).token
    with pytest.raises(InvalidTokenError):
        decode_token(token, expected_type=expected)


def test_guest_decoder_rejects_access_token() -> None:
    with pytest.raises(InvalidTokenError):
        decode_guest_token(issue_token(uuid4(), "access").token)


def test_guest_decoder_rejects_expired_token() -> None:
    old = issue_guest_token(uuid4(), uuid4(), now=NOW - timedelta(days=8))
    with pytest.raises(InvalidTokenError):
        decode_guest_token(old.token)


# --- issuing ------------------------------------------------------------------------------


async def test_issue_for_seated_guest(db_session: AppSession) -> None:
    table = await make_table(db_session)
    issued = await issue_game_guest_token(
        db_session, player_id=table.guest_id, game_id=table.game_id
    )
    claims = decode_guest_token(issued.token)
    assert (claims.player_id, claims.game_id) == (table.guest_id, table.game_id)


async def test_issue_rejects_unseated_guest(db_session: AppSession) -> None:
    table = await make_table(db_session)
    other = await create(db_session, GuestPlayerFactory)
    with pytest.raises(PermissionDeniedError):
        await issue_game_guest_token(db_session, player_id=other.id, game_id=table.game_id)


async def test_issue_rejects_member_player(db_session: AppSession) -> None:
    table = await make_table(db_session)
    game = await repository.lock_game(db_session, table.game_id)
    assert game is not None
    game.state = {**game.state, "seats": [{"seat": 1, "player_id": str(table.member_id)}]}
    await db_session.flush()
    with pytest.raises(PermissionDeniedError):
        await issue_game_guest_token(db_session, player_id=table.member_id, game_id=table.game_id)


async def test_issue_rejects_unknown_game(db_session: AppSession) -> None:
    with pytest.raises(NotFoundError):
        await issue_game_guest_token(db_session, player_id=uuid4(), game_id=uuid4())


# --- scoping ------------------------------------------------------------------------------


async def test_guest_token_is_rejected_by_current_user(
    game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    token = issue_guest_token(uuid4(), uuid4()).token
    response = await client.get("/api/v1/_test/whoami", headers=bearer(token))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


async def test_guest_token_is_rejected_by_refresh(client: httpx.AsyncClient) -> None:
    token = issue_guest_token(uuid4(), uuid4()).token
    response = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": token}, headers={"X-Client": "mobile"}
    )
    assert response.status_code == 401


async def test_game_actor_accepts_guest_token_for_its_game(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session)
    token = issue_guest_token(table.guest_id, table.game_id).token
    response = await client.post(f"/api/v1/_test/games/{table.game_id}/act", headers=bearer(token))
    assert response.status_code == 200
    assert response.json() == {"kind": "guest", "player_id": str(table.guest_id)}


async def test_game_actor_rejects_guest_token_for_another_game(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session)
    other = await make_table(db_session)
    token = issue_guest_token(table.guest_id, table.game_id).token
    response = await client.post(f"/api/v1/_test/games/{other.game_id}/act", headers=bearer(token))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


async def test_game_actor_accepts_user_token(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session)
    token = issue_token(table.user_id, "access").token
    response = await client.post(f"/api/v1/_test/games/{table.game_id}/act", headers=bearer(token))
    assert response.status_code == 200
    assert response.json() == {"kind": "user", "player_id": str(table.member_id)}


async def test_game_actor_requires_a_token(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session)
    response = await client.post(f"/api/v1/_test/games/{table.game_id}/act")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


async def test_game_actor_rejects_refresh_token(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session)
    token = issue_token(table.user_id, "refresh").token
    response = await client.post(f"/api/v1/_test/games/{table.game_id}/act", headers=bearer(token))
    assert response.status_code == 401


# --- lifetime -----------------------------------------------------------------------------


async def test_no_deadline_while_game_is_open(db_session: AppSession) -> None:
    table = await make_table(db_session, phase="active")
    assert await guest_access_deadline(db_session, table.game_id) is None


@pytest.mark.parametrize(
    ("phase", "event_type"), [("finished", "game_ended"), ("abandoned", "game_abandoned")]
)
@pytest.mark.parametrize(("hours_ago", "status"), [(23, 200), (25, 401)])
async def test_token_lasts_24_hours_after_game_closes(
    *,
    db_session: AppSession,
    game_route: FastAPI,
    client: httpx.AsyncClient,
    phase: str,
    event_type: str,
    hours_ago: int,
    status: int,
) -> None:
    table = await make_table(db_session, phase=phase)
    await log_event(db_session, table.game_id, 1, event_type, ago(hours=hours_ago))
    token = issue_guest_token(table.guest_id, table.game_id).token
    response = await client.post(f"/api/v1/_test/games/{table.game_id}/act", headers=bearer(token))
    assert response.status_code == status


async def test_deadline_is_closing_time_plus_24_hours(db_session: AppSession) -> None:
    table = await make_table(db_session, phase="finished")
    await log_event(db_session, table.game_id, 1, "game_ended", NOW)
    assert await guest_access_deadline(db_session, table.game_id) == NOW + timedelta(hours=24)


async def test_resumed_game_accepts_token_again(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session, phase="abandoned")
    await log_event(db_session, table.game_id, 1, "game_abandoned", ago(hours=30))
    token = issue_guest_token(table.guest_id, table.game_id).token
    url = f"/api/v1/_test/games/{table.game_id}/act"
    assert (await client.post(url, headers=bearer(token))).status_code == 401
    await log_event(db_session, table.game_id, 2, "game_resumed", ago(hours=1))
    await set_phase(db_session, table.game_id, "active")
    assert (await client.post(url, headers=bearer(token))).status_code == 200


async def test_hard_cap_wins_over_a_game_that_never_ends(
    db_session: AppSession, game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    table = await make_table(db_session, phase="active")
    url = f"/api/v1/_test/games/{table.game_id}/act"
    fresh = issue_guest_token(table.guest_id, table.game_id, now=ago(days=6)).token
    stale = issue_guest_token(table.guest_id, table.game_id, now=ago(days=8)).token
    assert (await client.post(url, headers=bearer(fresh))).status_code == 200
    assert (await client.post(url, headers=bearer(stale))).status_code == 401


async def test_unknown_game_is_401_for_a_guest_token(
    game_route: FastAPI, client: httpx.AsyncClient
) -> None:
    game_id = uuid4()
    token = issue_guest_token(uuid4(), game_id).token
    response = await client.post(f"/api/v1/_test/games/{game_id}/act", headers=bearer(token))
    assert response.status_code == 401


def test_openapi_documents_the_guest_scheme(api_app: FastAPI) -> None:
    api_app.openapi_schema = None
    schemes = api_app.openapi()["components"]["securitySchemes"]
    assert schemes["GuestGameToken"]["scheme"] == "bearer"
