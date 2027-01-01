"""Reverts (S-6.6.1, CONTRACT.md 6.5): which events a log excludes, and what may be reverted.

An ``event_reverted`` is resolved by the fold over the log (``reducer.replay``), because a state
does not keep the type of the event at ``target_seq``. Pure: no clock, randomness or I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from app.games.core.canonical import MAX_SAFE_INTEGER
from app.games.core.contract import GameState, ReducerErrorCode

NOT_REVERTIBLE_TYPES: Final = frozenset({"game_created", "game_started", "game_ended"})


def revert_error(
    state: GameState, payload: Mapping[str, Any], seq: int, types: Mapping[int, str]
) -> ReducerErrorCode | None:
    """The code that rejects the revert applied as ``seq``, or ``None`` if it is accepted.

    ``types`` maps each seq of the log before ``seq`` to its event type. A target the log does not
    hold (every target, when there is no log) is ``not_revertible``.
    """
    target = payload.get("target_seq")
    if not isinstance(target, int) or isinstance(target, bool):
        return "invalid_payload"
    if not 1 <= target < seq or target > MAX_SAFE_INTEGER:
        return "invalid_payload"
    if target in state.reverted:
        return "already_reverted"
    if target not in types or types[target] in NOT_REVERTIBLE_TYPES:
        return "not_revertible"
    # Once the game has started, what set it up is frozen: reverting it could void the start.
    if any(kind == "game_started" and target < at for at, kind in types.items()):
        return "not_revertible"
    return None


def excluded_seqs(reverts: Mapping[int, int]) -> set[int]:
    """The seqs excluded by the effective reverts of ``reverts`` (revert seq to target seq).

    A revert is effective unless a later effective one targets it; a target is always earlier than
    its revert, so one pass from the latest revert down settles every one.
    """
    excluded: set[int] = set()
    for seq in sorted(reverts, reverse=True):
        if seq not in excluded:
            excluded.add(reverts[seq])
    return excluded
