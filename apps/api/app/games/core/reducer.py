"""The reducer entry point ``apply(state, event)`` (CONTRACT.md section 6).

Pure: no clock, randomness or I/O. ``ts`` is never read; time and chance arrive in payloads.
The lobby, seat and turn handlers (S-6.1.6, section 4.4) and the life, concession and
declared-elimination handlers (S-6.1.3, section 4.5) are in ``handlers.py``. Every other
handler is a no-op that only advances ``last_seq`` until the story that introduces it
(section 4, "Introduced by") fills it in.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError

from app.games.core.canonical import (
    MAX_SAFE_INTEGER,
    CanonicalJsonError,
    canonical_json,
    has_lone_surrogate,
)
from app.games.core.contract import (
    EVENT_TYPES,
    SUPPORTED_VERSIONS,
    EventEnvelope,
    GameState,
    Handler,
    ReducerError,
    ReducerErrorCode,
)
from app.games.core.handlers import HANDLERS
from app.games.core.reverts import excluded_seqs, revert_error


@dataclass(frozen=True)
class ApplyOk:
    """The event was applied; ``state`` is a new state."""

    state: GameState
    ok: bool = True


@dataclass(frozen=True)
class ApplyError:
    """The event was rejected with ``error``."""

    error: ReducerError
    ok: bool = False


ApplyResult = ApplyOk | ApplyError


@dataclass(frozen=True)
class ReplayOk:
    """Every event of a replay was applied."""

    state: GameState
    ok: bool = True


@dataclass(frozen=True)
class ReplayError:
    """A replay stopped at the event at ``index`` with ``error``."""

    index: int
    error: ReducerError
    ok: bool = False


ReplayResult = ReplayOk | ReplayError


def _noop(state: GameState, event: EventEnvelope, seq: int) -> GameState:
    return state.model_copy(update={"last_seq": seq})


REGISTRY: Final[Mapping[str, Handler]] = {**dict.fromkeys(EVENT_TYPES, _noop), **HANDLERS}
"""One handler per registered type (section 4); the twelve real ones are in ``handlers.py``."""


def _reject(code: ReducerErrorCode) -> ApplyError:
    return ApplyError(ReducerError(code))


def _is_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and abs(value) <= MAX_SAFE_INTEGER


def _has_malformed_string(event: dict[str, Any]) -> bool:
    """True when an envelope string has a lone surrogate (section 2, well-formed strings)."""
    actor = event.get("actor")
    candidates = [event.get("event_id"), event.get("game_id"), event.get("ts")]
    if isinstance(actor, dict):
        candidates.append(actor.get("player_id"))
    return any(isinstance(c, str) and has_lone_surrogate(c) for c in candidates)


def _envelope_error(event: Any) -> ReducerErrorCode | None:
    """Steps 1 to 4 of section 6.2, which need no state: the code of the first failure, if any."""
    if not isinstance(event, dict) or not _is_integer(event.get("v")):
        return "invalid_event"
    if event["v"] not in SUPPORTED_VERSIONS:
        return "unsupported_version"
    event_type = event.get("type")
    if not isinstance(event_type, str):
        return "invalid_event"
    if event_type not in REGISTRY:
        return "unknown_event_type"
    if _has_malformed_string(event):  # before the model, so no Pydantic accident decides
        return "invalid_event"
    return None


def _validate(state: GameState, event: Any) -> tuple[EventEnvelope, int] | ApplyError:
    """Steps 1 to 7 of section 6.2: the envelope and the seq it is applied as."""
    code = _envelope_error(event)
    if code is not None:
        return _reject(code)
    try:
        envelope = EventEnvelope.model_validate(event)
    except ValidationError:
        return _reject("invalid_event")
    try:
        canonical_json(envelope.payload)  # the payload is the top-level value (0 ancestors)
    except CanonicalJsonError:
        return _reject("invalid_payload")
    if envelope.game_id != state.game_id:
        return _reject("game_mismatch")
    expected_seq = state.last_seq + 1
    if envelope.seq is not None and envelope.seq != expected_seq:
        return _reject("out_of_order")
    return envelope, expected_seq


def apply(state: GameState, event: Any) -> ApplyResult:
    """Apply one event to ``state`` and return the new state or the first rejection.

    ``event`` is a raw envelope (a ``dict`` as parsed from the wire). Checks run in the order of
    section 6.2. Neither argument is mutated, and a rejected event changes nothing. A valid
    ``event_reverted`` needs the log, so it is rejected here and resolved by :func:`replay`.
    """
    checked = _validate(state, event)
    if isinstance(checked, ApplyError):
        return checked
    envelope, seq = checked
    outcome = REGISTRY[envelope.type](state, envelope, seq)
    if isinstance(outcome, ReducerError):
        return ApplyError(outcome)
    return ApplyOk(outcome)


reduce = apply
"""Alias of :func:`apply` (section 6.1)."""


class _Fold:
    """A fold over a log that resolves reverts (section 6.5).

    ``checkpoints[i]`` is the state after ``log[i]``, so a revert refolds only from the earliest
    seq whose exclusion it changes, not from the start.
    """

    def __init__(self, initial: GameState) -> None:
        self.initial = initial
        self.state = initial
        self.log: list[tuple[Any, str]] = []  # (raw event, type), seqs from initial.last_seq + 1
        self.checkpoints: list[GameState] = []
        self.types: dict[int, str] = {}
        self.reverts: dict[int, int] = {}
        self.excluded: set[int] = set()

    def push(self, event: Any) -> ReducerError | None:
        checked = _validate(self.state, event)
        if isinstance(checked, ApplyError):
            return checked.error
        envelope, seq = checked
        if envelope.type == "event_reverted":
            code = revert_error(self.state, envelope.payload, seq, self.types)
            if code is not None:
                return ReducerError(code)
            self.log.append((event, envelope.type))
            self.types[seq] = envelope.type
            self.reverts[seq] = envelope.payload["target_seq"]
            self._refold()
            return None
        outcome = REGISTRY[envelope.type](self.state, envelope, seq)
        if isinstance(outcome, ReducerError):
            return outcome
        self.log.append((event, envelope.type))
        self.types[seq] = envelope.type
        self.state = outcome
        self.checkpoints.append(outcome)
        return None

    def _refold(self) -> None:
        """Rebuild the state without the excluded events; one no longer valid is voided."""
        excluded = excluded_seqs(self.reverts)
        base = self.initial.last_seq
        start = min(excluded ^ self.excluded) - base - 1
        self.excluded = excluded
        state = self.checkpoints[start - 1] if start else self.initial
        del self.checkpoints[start:]
        for index in range(start, len(self.log)):
            event, kind = self.log[index]
            seq = base + index + 1
            if seq in excluded or kind == "event_reverted":
                state = state.model_copy(update={"last_seq": seq})
            else:
                result = apply(state.model_copy(update={"last_seq": seq - 1}), event)
                if isinstance(result, ApplyOk):
                    state = result.state
                else:
                    state = state.model_copy(
                        update={"last_seq": seq, "voided": [*state.voided, seq]}
                    )
            self.checkpoints.append(state)
        self.state = state.model_copy(
            update={"reverted": sorted(excluded.union(self.initial.reverted))}
        )
        self.checkpoints[-1] = self.state


def replay(initial: GameState, events: Iterable[Any]) -> ReplayResult:
    """Fold ``events`` over ``initial``, resolving reverts; stop at the first rejection.

    ``initial`` is normally :func:`initial_state` and ``events`` the whole log: a revert can only
    target an event of ``events``.
    """
    fold = _Fold(initial)
    for index, event in enumerate(events):
        error = fold.push(event)
        if error is not None:
            return ReplayError(index, error)
    return ReplayOk(fold.state)
