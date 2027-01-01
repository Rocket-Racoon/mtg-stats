"""API schemas of the ``stats`` domain."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.paging import Page


class WinRateCommander(BaseModel):
    """One commander of a row."""

    model_config = ConfigDict(from_attributes=True)

    card_id: UUID | None = Field(description="Null for a commander entered by name only.")
    name: str


class WinRateRowOut(BaseModel):
    """The figures of one player, deck or commander (pair)."""

    model_config = ConfigDict(from_attributes=True)

    id: str = Field(description="The player id, deck id or commander key of the row.")
    name: str
    games: int
    wins: int
    draws: int
    win_rate: float = Field(description="`wins / games`; a draw is not a win.")
    player_id: UUID | None = Field(description="Set when grouping by player.")
    deck_id: UUID | None = Field(description="Set when grouping by deck.")
    commanders: list[WinRateCommander] = Field(description="Set when grouping by commander.")
    is_guest: bool
    is_former_member: bool


class WinRatePage(Page[WinRateRowOut]):
    """A page of win rates."""

    time_zone: str = Field(description="The IANA time zone `from` and `to` were read in.")
