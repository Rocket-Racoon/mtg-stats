"""The values a new game in a playgroup starts with (read by ``games``).

Only the official defaults exist so far: the per-playgroup override is S-2.5.6, which will read
the playgroup's columns here without changing the callers.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class GameDefaults:
    """Default settings of a new game."""

    starting_life: int = 40
    commander_damage_threshold: int = 21
    poison_threshold: int = 10


async def game_defaults(session: AsyncSession, playgroup_id: UUID) -> GameDefaults:
    """The game defaults of a playgroup: for now 40 / 21 / 10 for every playgroup.

    The caller has already checked that the playgroup exists and that the user may use it.
    """
    return GameDefaults()
