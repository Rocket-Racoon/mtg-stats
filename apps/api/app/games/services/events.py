"""Ordered, idempotent, atomic append to a game's event log (S-6.3.1).

:func:`append_event` runs in the caller's session and never commits: the event row, ``games.state``
and ``games.last_seq`` are written in the caller's transaction, so a failure that rolls it back
leaves none of them changed. The caller owns the commit.

Follow-ups of a committed append (publishing to the game's Redis channel, enqueueing ``stats.*``
jobs) belong to later stories. The caller registers them with
``core.db.after_commit(session, callback)`` from the :class:`Appended` result; this module never
publishes or enqueues.

Ordering. The game row is locked with ``SELECT ... FOR UPDATE``, so appends to one game are
serialised, even across processes. Under the lock the service reads ``last_seq``, assigns
``last_seq + 1``, applies the reducer to the stored state and writes the event and the snapshot.
The unique constraints on ``(game_id, seq)`` and ``(game_id, event_id)`` are a backstop only.
The server sets ``seq``, ``ts`` and ``actor``; whatever the client sent for them is ignored.
"""

import logging
import re
import secrets
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.games import repository
from app.games.core import (
    Actor,
    ApplyError,
    CanonicalJsonError,
    GameState,
    ReplayError,
    apply,
    canonical_json,
    initial_state,
    replay,
)
from app.games.core.canonical import has_lone_surrogate
from app.games.core.contract import EVENT_ID_PATTERN, ReducerErrorCode
from app.games.models import GameEvent

logger = logging.getLogger(__name__)

_SERVER_SET_KEYS = ("seq", "ts", "actor")
RANDOM_FIRST_SEAT_FLAG = "random_first_seat"
"""``game_started`` payload flag: ``true`` asks the server to pick ``first_seat`` (S-6.2.6)."""


class InvalidActorError(ValueError):
    """The authenticated ``actor`` handed to :func:`append_event` is not storable (a server bug).

    The actor comes from authentication, not from the client, so this is not a ``Rejected``.
    """


class GameLogCorruptError(RuntimeError):
    """The game's snapshot and its ``last_seq`` disagree; the snapshot needs a rebuild (S-6.3.8)."""


@dataclass(frozen=True)
class StoredEvent:
    """An event as stored, in the contract's envelope terms (CONTRACT.md section 2).

    ``ts`` is the wire string ``YYYY-MM-DDTHH:MM:SS.mmmZ``; ``event_id`` and ``game_id`` are
    lowercase hyphenated strings.
    """

    event_id: str
    game_id: str
    seq: int
    type: str
    payload: dict[str, Any]
    actor: dict[str, Any]
    on_behalf_of_seat: int | None
    ts: str
    v: int

    def to_wire(self) -> dict[str, Any]:
        """The full envelope, with ``seq`` and ``ts`` present, ready for ``canonical_json``."""
        return {
            "event_id": self.event_id,
            "game_id": self.game_id,
            "seq": self.seq,
            "type": self.type,
            "payload": self.payload,
            "actor": self.actor,
            "on_behalf_of_seat": self.on_behalf_of_seat,
            "ts": self.ts,
            "v": self.v,
        }


@dataclass(frozen=True)
class Appended:
    """The event is in the log.

    ``duplicate`` is true when its ``event_id`` was already stored: ``event`` is the stored one
    with its original ``seq``, nothing was written, and the caller must not publish it again.
    ``body_differs`` is true when such a duplicate carries another type, payload or
    ``on_behalf_of_seat`` than the stored event (a client bug; the stored event still wins).
    ``state`` is the game's state after ``event`` for a new event, and the current state for a
    duplicate.
    """

    event: StoredEvent
    state: GameState
    duplicate: bool = False
    body_differs: bool = False

    @property
    def voided(self) -> list[int]:
        """Seqs skipped because a revert made them invalid, for the ``ack`` (S-6.6.1)."""
        return list(self.state.voided)


RejectCode = ReducerErrorCode | Literal["forbidden", "undo_window_expired"]
"""A reducer code (CONTRACT.md 6.2) or a server-only one (6.3)."""

Authorizer = Callable[[GameState, UUID | None, Mapping[str, Any]], RejectCode | None]
"""``(locked state, host_player_id, submission)`` to the code refusing it, or ``None``."""

RevertAuthorizer = Callable[
    [GameState, Mapping[str, Any], Sequence[Mapping[str, Any]]], RejectCode | None
]
"""``(locked state, submission, log)`` to the code refusing this ``event_reverted``, or ``None``."""


@dataclass(frozen=True)
class Rejected:
    """The authorizer, the reducer or a storage limit rejected the event: nothing was written.

    ``code`` is ready for the ``reject`` message.
    """

    code: RejectCode


AppendResult = Appended | Rejected


def format_ts(moment: datetime) -> str:
    """The contract's ``ts`` string for ``moment``: UTC, exactly three fractional digits."""
    utc = moment.astimezone(UTC)
    return f"{utc:%Y-%m-%dT%H:%M:%S}.{utc.microsecond // 1000:03d}Z"


def _truncate_to_ms(moment: datetime) -> datetime:
    """Drop microseconds below a millisecond, so the stored ``ts`` equals its wire string."""
    utc = moment.astimezone(UTC)
    return utc.replace(microsecond=utc.microsecond // 1000 * 1000)


def _to_stored(row: GameEvent) -> StoredEvent:
    return StoredEvent(
        event_id=str(row.event_id),
        game_id=str(row.game_id),
        seq=row.seq,
        type=row.type,
        payload=row.payload,
        actor=row.actor,
        on_behalf_of_seat=row.on_behalf_of_seat,
        ts=format_ts(row.ts),
        v=row.v,
    )


def _contains_nul(value: Any) -> bool:
    """True when a string or key anywhere in ``value`` has U+0000, which ``jsonb`` cannot store."""
    todo = [value]
    while todo:
        node = todo.pop()
        if isinstance(node, str):
            if "\x00" in node:
                return True
        elif isinstance(node, list):
            todo.extend(node)
        elif isinstance(node, dict):
            for key, item in node.items():
                todo.append(key)
                todo.append(item)
    return False


def _parse_event_id(value: Any) -> UUID | None:
    """The UUID of a well-formed ``event_id`` string, else ``None`` (the reducer rejects it)."""
    if isinstance(value, str) and re.fullmatch(EVENT_ID_PATTERN, value):
        return UUID(value)
    return None


def _wants_random_seat(payload: Mapping[str, Any]) -> bool:
    return payload.get(RANDOM_FIRST_SEAT_FLAG) is True


def _client_payload(event_type: object, payload: Any) -> Any:
    """The part of a payload the client decides.

    The server overwrites ``started_at``, and ``first_seat`` when a random one was asked for.
    """
    if event_type == "game_started" and isinstance(payload, dict):
        server_set = {"started_at"}
        if _wants_random_seat(payload):
            server_set.add("first_seat")
        return {key: value for key, value in payload.items() if key not in server_set}
    return payload


def _server_envelope(
    submission: Any, *, seq: int, stamp: datetime, actor: Actor, state: GameState
) -> Any:
    """``submission`` with the values the server owns; a non-object is left to the reducer."""
    if not isinstance(submission, dict):
        return submission
    envelope = {k: v for k, v in submission.items() if k not in _SERVER_SET_KEYS}
    envelope.update(seq=seq, ts=format_ts(stamp), actor=actor.model_dump(mode="json"))
    payload = envelope.get("payload")
    if envelope.get("type") == "game_started" and isinstance(payload, dict):
        payload = {**payload, "started_at": format_ts(stamp)}  # CONTRACT.md 4.3
        if _wants_random_seat(payload):
            # An empty table has no seat to draw; the reducer then rejects seat 1.
            seats = [seat.seat for seat in state.seats]
            payload["first_seat"] = secrets.choice(seats) if seats else 1
        envelope["payload"] = payload
    return envelope


def _same_body(stored: GameEvent, submission: Mapping[str, Any]) -> bool:
    try:
        return (
            stored.type == submission.get("type")
            and stored.on_behalf_of_seat == submission.get("on_behalf_of_seat")
            and canonical_json(_client_payload(stored.type, stored.payload))
            == canonical_json(_client_payload(stored.type, submission.get("payload")))
        )
    except CanonicalJsonError:
        return False


def _check_actor(actor: Actor) -> None:
    """Raise :class:`InvalidActorError` unless ``actor`` has the CONTRACT.md section 2 shape.

    ``Actor`` validates itself on construction, but ``model_construct`` skips that, and a
    U+0000 character passes it while ``jsonb`` cannot store it. Checked before any lock or write.
    """
    if actor.kind == "player":
        player_id = actor.player_id
        if not isinstance(player_id, str) or player_id == "":
            raise InvalidActorError("a player actor needs a non-empty player_id")
        if has_lone_surrogate(player_id) or "\0" in player_id:
            raise InvalidActorError("player_id has a lone surrogate or U+0000 character")
    elif actor.kind == "system":
        if actor.player_id is not None:
            raise InvalidActorError("a system actor has player_id null")
    else:
        raise InvalidActorError(f"unknown actor kind {actor.kind!r}")


EVENT_ID_CONSTRAINT = "uq_game_events_game_id_event_id"


def _violated_constraint(exc: IntegrityError) -> str | None:
    """Name of the constraint a unique violation names, if the driver reports one."""
    name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
    return name if isinstance(name, str) else None


def _load_state(game_id: UUID, snapshot: dict[str, Any], last_seq: int) -> GameState:
    try:
        state = GameState.model_validate(snapshot)
    except ValidationError as exc:
        raise GameLogCorruptError(f"game {game_id}: the stored snapshot is invalid") from exc
    if state.last_seq != last_seq or state.game_id != str(game_id):
        raise GameLogCorruptError(
            f"game {game_id}: snapshot has last_seq {state.last_seq} and game_id "
            f"{state.game_id}, the row has last_seq {last_seq}"
        )
    return state


def _duplicate(game_id: UUID, stored: GameEvent, submission: Any, state: GameState) -> Appended:
    differs = not (isinstance(submission, Mapping) and _same_body(stored, submission))
    if differs:
        logger.warning(
            "event_id %s of game %s was resubmitted with a different body", stored.event_id, game_id
        )
    return Appended(event=_to_stored(stored), state=state, duplicate=True, body_differs=differs)


async def _revert(
    session: AsyncSession,
    game_id: UUID,
    candidate: dict[str, Any],
    state: GameState,
    authorize_revert: RevertAuthorizer | None,
) -> GameState | Rejected:
    """The state after an ``event_reverted``, folded from the whole log (CONTRACT.md 6.5).

    Called with the game row locked.
    """
    log = [event.to_wire() for event in await read_events_since(session, game_id, 0)]
    if authorize_revert is not None:
        refused = authorize_revert(state, candidate, log)
        if refused is not None:
            return Rejected(refused)
    outcome = replay(initial_state(str(game_id)), [*log, candidate])
    if isinstance(outcome, ReplayError):
        if outcome.index < len(log):
            raise GameLogCorruptError(f"game {game_id}: the stored log cannot be replayed")
        return Rejected(outcome.error.code)
    return outcome.state


async def append_event(
    session: AsyncSession,
    game_id: UUID,
    submission: Any,
    *,
    actor: Actor,
    now: datetime | None = None,
    authorize: Authorizer | None = None,
    authorize_revert: RevertAuthorizer | None = None,
) -> AppendResult:
    """Append one client event to the game's log, in the caller's transaction.

    ``submission`` is the raw envelope as the client sent it (a ``dict`` from
    ``loads_wire``). ``actor`` is who the server authenticated; the client's ``actor``, ``seq``
    and ``ts`` are replaced. ``now`` stamps ``ts`` (default: the current UTC time), and also the
    ``started_at`` of a ``game_started`` payload, which the server owns too (CONTRACT.md 4.3).
    A ``game_started`` payload with ``random_first_seat: true`` gets its ``first_seat`` drawn
    here from the seats at the table, with a secure RNG; one sent with it is replaced.
    ``authorize``, when given, decides under the game lock, against the same state the reducer
    will see, whether a new event may be submitted at all (a duplicate is answered without it).
    ``authorize_revert`` then decides, under the same lock and with the whole log, which events an
    ``event_reverted`` may target (S-6.6.2).

    **Server-authority boundary.** The server owns ``seq``, ``ts`` and ``actor``, so those three
    keys of the submission are dropped *before* the envelope is validated, whatever they hold.
    A submission with ``seq: null``, ``ts: 5`` or no ``actor`` is therefore accepted, although
    CONTRACT.md section 2 calls those ``invalid_event`` for an envelope as sent. Every other
    key is validated as the contract says. Whether a submission that carries ``seq``, ``ts`` or
    ``actor`` at all is rejected is the wire layer's decision (S-6.3.2, S-6.3.3); this function
    does not do it.

    - A new event the reducer accepts is stored at ``last_seq + 1`` together with the new
      ``games.state`` and ``games.last_seq`` (one flush), and returned as :class:`Appended`.
    - An ``event_id`` already stored in this game returns the stored event (original ``seq``),
      writes nothing, and is marked ``duplicate``. The same id in another game is a different
      event: ids are unique per game. Event rows never change, so a hit is authoritative: it is
      looked up first *without* the game lock (a duplicate never waits behind an open append),
      and again under the lock on a miss, which settles a race. A duplicate is detected before
      the reducer runs, so it is answered even if the game has since closed.
    - An event the reducer rejects returns :class:`Rejected` with its code, and so does one whose
      payload has a U+0000 character (``jsonb`` cannot store it; the code is ``invalid_payload``).
      Nothing is written.

    - An ``event_reverted`` replays the whole log with it (:func:`replay`), so the snapshot is the
      fold without the reverted events; the earlier rows are untouched.

    No input can reach the database as a value it cannot store: ``event_id`` and ``type`` are
    checked by the reducer, the payload for U+0000 (above), and the actor before anything else.

    **Rules for the caller.**

    - The game row stays locked (``FOR NO KEY UPDATE``) until the caller's transaction ends. Do
      no network I/O and await nothing on Redis or sockets while holding it, commit promptly, and
      publish only through ``core.db.after_commit``.
    - On *any* exception the caller must roll back its transaction: a failure part way leaves the
      session in an unspecified state, and only the rollback restores event, state and
      ``last_seq`` together.
    - The game row is loaded with ``populate_existing``, which overwrites pending changes to it.
      A caller must not have unflushed changes to the game row, in particular not inside
      ``session.no_autoflush``.

    Raises:
        InvalidActorError: ``actor`` is not a storable contract actor (a server-side bug).
        ValueError: ``now`` is a naive datetime.
        NotFoundError: there is no game ``game_id``.
        GameLogCorruptError: the stored snapshot disagrees with ``last_seq``.
    """
    _check_actor(actor)
    if now is not None and (now.tzinfo is None or now.utcoffset() is None):
        raise ValueError("now must be a timezone-aware datetime")

    event_id = _parse_event_id(submission.get("event_id")) if isinstance(submission, dict) else None
    if event_id is not None:  # no lock: a stored event never changes
        stored = await repository.get_by_event_id(session, game_id, event_id)
        if stored is not None:
            current = await repository.get_game(session, game_id)
            if current is not None:
                state = _load_state(game_id, current.state, current.last_seq)
                return _duplicate(game_id, stored, submission, state)

    game = await repository.lock_game(session, game_id)
    if game is None:
        raise NotFoundError("Game not found.")
    state = _load_state(game_id, game.state, game.last_seq)
    if event_id is not None:  # a racing append may have stored it while we waited for the lock
        stored = await repository.get_by_event_id(session, game_id, event_id)
        if stored is not None:
            return _duplicate(game_id, stored, submission, state)

    if authorize is not None and isinstance(submission, Mapping):
        refusal = authorize(state, game.host_player_id, submission)
        if refusal is not None:
            return Rejected(refusal)

    seq = game.last_seq + 1
    stamp = _truncate_to_ms(now or datetime.now(UTC))
    candidate = _server_envelope(submission, seq=seq, stamp=stamp, actor=actor, state=state)
    if isinstance(candidate, dict) and candidate.get("type") == "event_reverted":
        reverted = await _revert(session, game_id, candidate, state, authorize_revert)
        if isinstance(reverted, Rejected):
            return reverted
        new_state = reverted
    else:
        outcome = apply(state, candidate)
        if isinstance(outcome, ApplyError):
            return Rejected(outcome.error.code)
        new_state = outcome.state
    if _contains_nul(candidate["payload"]):
        return Rejected("invalid_payload")

    event_id = UUID(candidate["event_id"])  # accepted by the reducer, so well formed
    try:
        async with session.begin_nested():  # a unique violation must not poison the caller
            # Staged inside the savepoint, so the snapshot and the event go out in the one flush
            # that ``append`` ends with, and a failed insert rolls the snapshot back too.
            repository.save_snapshot(game, state=new_state.to_json_value(), last_seq=seq, now=stamp)
            settings = new_state.settings
            repository.sync_state_columns(
                game,
                status=new_state.phase,
                starting_life=settings.starting_life,
                commander_damage_threshold=settings.commander_damage_threshold,
                poison_threshold=settings.poison_threshold,
                trust_mode=settings.trust_mode,
            )
            row = await repository.append(
                session,
                game_id=game_id,
                seq=seq,
                event_id=event_id,
                type=candidate["type"],
                payload=candidate["payload"],
                actor=candidate["actor"],
                on_behalf_of_seat=candidate["on_behalf_of_seat"],
                ts=stamp,
                v=candidate["v"],
            )
    except IntegrityError as exc:
        if _violated_constraint(exc) != EVENT_ID_CONSTRAINT:
            raise  # a (game_id, seq) collision is a damaged counter, never a duplicate
        stored = await repository.get_by_event_id(session, game_id, event_id)
        if stored is None:
            raise
        return _duplicate(game_id, stored, submission, state)
    return Appended(event=_to_stored(row), state=new_state)


async def read_events_since(
    session: AsyncSession, game_id: UUID, seq: int, limit: int | None = None
) -> list[StoredEvent]:
    """Events of the game with ``seq`` greater than ``seq``, in ascending order (``sync``).

    The caller caps the read: pass a ``limit`` (a client far behind gets a snapshot instead).
    A negative ``limit`` raises ``ValueError``.
    """
    return [_to_stored(row) for row in await repository.read_since(session, game_id, seq, limit)]


async def get_event(session: AsyncSession, game_id: UUID, event_id: UUID) -> StoredEvent | None:
    """The stored event with this client ``event_id`` in the game, or ``None``."""
    row = await repository.get_by_event_id(session, game_id, event_id)
    return None if row is None else _to_stored(row)


async def get_snapshot(session: AsyncSession, game_id: UUID) -> tuple[GameState, int]:
    """The game's stored state and ``last_seq`` (the ``welcome`` payload), without locking.

    Raises:
        NotFoundError: there is no game ``game_id``.
    """
    game = await repository.get_game(session, game_id)
    if game is None:
        raise NotFoundError("Game not found.")
    return _load_state(game_id, game.state, game.last_seq), game.last_seq
