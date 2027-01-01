"""API shapes of the ``games`` domain.

The contract models (state, event envelope) live in ``app.games.core.contract`` because the pure
reducer depends on them. The socket messages are in ``app.games.socket_schemas``.
"""

from datetime import date as date_type
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.paging import Page
from app.games.core.contract import SETTING_RANGES, EliminationReason, TrustMode, WinCondition
from app.games.services import GameStatus, SeatResult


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


class SummarySeatOut(BaseModel):
    """One seat of the proposed results."""

    model_config = ConfigDict(from_attributes=True)

    seat: int
    player_id: str | None
    name: str
    placement: int
    result: SeatResult
    elimination_reason: EliminationReason | None
    eliminated_by: int | None
    eliminated_round: int | None


class SummarySettingsOut(BaseModel):
    """The settings the game was played with."""

    model_config = ConfigDict(from_attributes=True)

    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    trust_mode: TrustMode


class GameSummaryOut(BaseModel):
    """The auto-filled results of a game in ``ending``."""

    model_config = ConfigDict(from_attributes=True)

    no_winner: bool
    winner_seat: int | None
    win_condition: WinCondition | None
    win_condition_note: str
    round_count: int = Field(description="The game's turn count.")
    turn_count: int = Field(description="Individual turns, for reference.")
    duration_seconds: int
    settings: SummarySettingsOut
    seats: list[SummarySeatOut]


class ResultCommanderOut(BaseModel):
    """A commander as it was played."""

    model_config = ConfigDict(from_attributes=True)

    card_id: str | None
    name: str


class SeatResultOut(BaseModel):
    """One seat's saved result."""

    model_config = ConfigDict(from_attributes=True)

    seat: int
    player_id: UUID | None
    name: str
    non_member: bool
    placement: int
    result: SeatResult
    seat_position: int
    elimination_reason: str
    eliminated_by_seat: int | None
    eliminated_round: int | None
    deck_version_id: UUID | None
    commanders: list[ResultCommanderOut]


class GameResultOut(BaseModel):
    """The saved results of a finished game. Empty strings mean "none"."""

    model_config = ConfigDict(from_attributes=True)

    game_id: UUID
    playgroup_id: UUID
    ended_at: datetime
    round_count: int
    duration_seconds: int
    no_winner: bool
    win_condition: str
    win_condition_note: str
    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    trust_mode: TrustMode
    seats: list[SeatResultOut]


class GameHistoryPlayer(BaseModel):
    """Who sat in a seat. ``player_id`` is null for a seat with a name only."""

    model_config = ConfigDict(from_attributes=True)

    player_id: UUID | None
    display_name: str
    is_guest: bool
    is_former_member: bool


class GameHistoryDeck(BaseModel):
    """The deck version a seat played."""

    model_config = ConfigDict(from_attributes=True)

    deck_id: UUID
    version_id: UUID
    name: str


class GameHistoryCommander(BaseModel):
    """A commander as it was played."""

    model_config = ConfigDict(from_attributes=True)

    card_id: str | None
    name: str


class GameHistorySeat(BaseModel):
    """One seat of a past game."""

    model_config = ConfigDict(from_attributes=True)

    seat: int
    player: GameHistoryPlayer
    deck: GameHistoryDeck | None
    commanders: list[GameHistoryCommander]
    placement: int = Field(description="Competition ranking (1, 2, 3, 3).")
    result: SeatResult


class GameHistoryItem(BaseModel):
    """One finished game of the history list."""

    model_config = ConfigDict(from_attributes=True)

    game_id: UUID
    ended_at: datetime
    date: date_type = Field(description="The day the game ended, in the `tz` time zone.")
    duration_seconds: int
    rounds: int
    pod_size: int
    no_winner: bool
    win_condition: str = Field(description="Empty when there is none.")
    win_condition_note: str | None = Field(description="Null when `no_winner` is true.")
    starting_life: int
    commander_damage_threshold: int
    poison_threshold: int
    amended: bool
    seats: list[GameHistorySeat]


class GameHistoryPage(Page[GameHistoryItem]):
    """One page of the history list, newest first."""
