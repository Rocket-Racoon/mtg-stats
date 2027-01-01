"""API shapes of the ``games`` domain.

The contract models (state, event envelope) live in ``app.games.core.contract`` because the pure
reducer depends on them. The socket messages are in ``app.games.socket_schemas``.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.games.core.contract import SETTING_RANGES, TrustMode
from app.games.services import GameStatus


class GameCreate(BaseModel):
    """Settings of a new game. A value left out takes the playgroup's default."""

    model_config = ConfigDict(extra="forbid")

    starting_life: int | None = Field(
        default=None,
        strict=True,
        ge=SETTING_RANGES["starting_life"][0],
        le=SETTING_RANGES["starting_life"][1],
    )
    commander_damage_threshold: int | None = Field(
        default=None,
        strict=True,
        ge=SETTING_RANGES["commander_damage_threshold"][0],
        le=SETTING_RANGES["commander_damage_threshold"][1],
    )
    poison_threshold: int | None = Field(
        default=None,
        strict=True,
        ge=SETTING_RANGES["poison_threshold"][0],
        le=SETTING_RANGES["poison_threshold"][1],
    )
    trust_mode: TrustMode = "casual"
    take_seat: bool = True
    """The creator sits in seat 1; ``false`` makes them host only."""


class GameSeatOut(BaseModel):
    """A taken seat."""

    seat: int
    player_id: UUID
    name: str


class GameJoin(BaseModel):
    """Join a game with its short code."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(max_length=32, description="Case-insensitive.")
    display_name: str | None = Field(
        default=None,
        max_length=200,
        description="Required without an account: the guest's name (1-32 characters).",
    )


class GameJoinOut(BaseModel):
    """The caller's seat. Open the game's WebSocket room to see the lobby."""

    game_id: UUID
    player_id: UUID
    seat: int
    status: GameStatus
    last_seq: int
    already_seated: bool
    guest_token: str | None = Field(
        default=None,
        description="Only when a guest was just created: the game-scoped token for this game.",
    )
    guest_token_expires_at: datetime | None = None


class GameOut(BaseModel):
    """A game."""

    id: UUID
    playgroup_id: UUID
    status: GameStatus
    short_code: str
    host_player_id: UUID
    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    trust_mode: TrustMode
    seats: list[GameSeatOut]
    last_seq: int
    created_at: datetime
