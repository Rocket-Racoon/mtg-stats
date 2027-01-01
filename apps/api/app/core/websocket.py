"""Generic authenticated WebSocket rooms (S-6.3.2, T-6.3.2.1); S-4.7.6 reuses them.

:func:`serve` runs one connection: the first-message ``auth`` handshake, the application-level
heartbeat, token expiry with re-authentication, and presence. A domain supplies an
:data:`Authenticator` (who may join a room, and what ``welcome`` says) and optional message
handlers. This module imports no domain.

Wire format: JSON text frames with a ``type`` key.

- Client to server: ``auth {token}``, ``pong``, and whatever the domain's handlers accept.
- Server to client: ``welcome``, ``presence {connected}``, ``ping``, ``auth_expired``,
  ``error {code}``, and whatever the domain's handlers reply or publish.

Browsers cannot see protocol-level pings, so the heartbeat is made of messages: the server sends
``ping`` and the client answers ``pong``. Any message from the client counts as a sign of life.

Rooms and presence are per process; the Redis fan-out of S-6.3.4 spans processes.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Hashable,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Final

from fastapi import Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_sessionmaker

logger = logging.getLogger(__name__)

CLOSE_GOING_AWAY: Final = 1001
"""Heartbeat lost."""
CLOSE_UNSUPPORTED_DATA: Final = 1003
CLOSE_TOO_BIG: Final = 1009
CLOSE_INTERNAL_ERROR: Final = 1011
CLOSE_UNAUTHENTICATED: Final = 4401
CLOSE_FORBIDDEN: Final = 4403
CLOSE_NOT_FOUND: Final = 4404

MAX_MESSAGE_BYTES: Final = 64 * 1024
"""Checked before a message is parsed (the wire reader itself has no size limit)."""
SEND_TIMEOUT_SECONDS: Final = 5.0


@dataclass(frozen=True)
class SocketTiming:
    """The protocol's timers, in seconds (overridable in tests)."""

    auth_timeout: float = 5.0
    ping_interval: float = 15.0
    heartbeat_timeout: float = 30.0
    reauth_grace: float = 30.0


def get_socket_timing() -> SocketTiming:
    """FastAPI dependency: the production timers."""
    return SocketTiming()


SocketTimingDep = Annotated[SocketTiming, Depends(get_socket_timing)]

SessionOpener = Callable[[], AbstractAsyncContextManager[AsyncSession]]
"""Opens a short-lived session. A socket never holds one while it waits for the client."""


def get_socket_sessions() -> SessionOpener:
    """FastAPI dependency: how a socket opens database sessions."""
    return get_sessionmaker()


SocketSessionsDep = Annotated[SessionOpener, Depends(get_socket_sessions)]


class SocketRejectedError(Exception):
    """The authenticator refuses the connection; ``close_code`` is sent to the client."""

    def __init__(self, close_code: int) -> None:
        super().__init__(close_code)
        self.close_code = close_code


@dataclass(frozen=True)
class Authenticated:
    """A successful ``auth`` message.

    ``subject`` identifies the caller: a later ``auth`` on the same socket must give the same one.
    ``welcome`` is the payload of the ``welcome`` message and ``presence`` the caller's entry in
    the room's presence list. ``refresh_expiry``, when set, is called on every heartbeat for a
    credential whose end can move (a guest token and the end of its game).

    ``refresh_presence``, when set, is also called on every heartbeat: it returns the caller's
    current presence entry, or raises :class:`SocketRejectedError` once they may no longer be in
    the room. ``catch_up`` is called right after the connection joins the room and returns the
    messages published since ``welcome`` was read (also after a re-authentication); broadcasts
    wait until they are sent. ``context`` is whatever the domain's handlers need about the caller.
    """

    subject: Hashable
    expires_at: datetime
    welcome: Mapping[str, Any]
    presence: Mapping[str, Any]
    refresh_expiry: Callable[[], Awaitable[datetime]] | None = None
    refresh_presence: Callable[[], Awaitable[Mapping[str, Any]]] | None = None
    catch_up: Callable[[], Awaitable[Sequence[Mapping[str, Any]]]] | None = None
    context: Any = None


Authenticator = Callable[[str], Awaitable[Authenticated]]
"""Checks a token for one room; raises :class:`SocketRejectedError`."""


@dataclass(frozen=True)
class Stream:
    """A reply of several messages.

    ``read`` runs once broadcasts to the connection are held back, and they stay held until the
    messages are sent: whatever is published meanwhile arrives after them.
    """

    read: Callable[[], Awaitable[Sequence[Mapping[str, Any]]]]


MessageHandler = Callable[
    [Authenticated, dict[str, Any]], Awaitable[Mapping[str, Any] | Stream | None]
]
"""Handles one message of an authenticated, unexpired client; the return value is sent back.

The handler, or its :class:`Stream`, may raise :class:`SocketRejectedError` to close the socket.
"""


class Connection:
    """One socket. Sends are serialised, because other connections' tasks broadcast to it.

    Delivery has no holes: a message waits its turn however long that takes, and once one write
    fails or times out nothing more is sent. The client then reconnects and catches up.
    """

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.presence: Mapping[str, Any] = {}
        self._lock = asyncio.Lock()
        self._broken = False

    async def send(self, message: Mapping[str, Any]) -> None:
        """Send one message; a dead or stalled client is logged and its socket closed."""
        async with self._lock:
            if self._broken:
                return
            try:
                await self._deliver(message)
                return
            except (TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
                logger.info("websocket send failed")
        await self.close(CLOSE_GOING_AWAY)

    async def _deliver(self, message: Mapping[str, Any]) -> None:
        """Write with the lock held. The timeout covers the write, not the wait for the lock."""
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                await self._write(message)
        except BaseException:
            self._broken = True  # set before the lock is released to the next sender
            raise

    async def _write(self, message: Mapping[str, Any]) -> None:
        await self.websocket.send_text(json.dumps(message, ensure_ascii=False))

    @contextlib.asynccontextmanager
    async def exclusive(
        self,
    ) -> AsyncIterator[Callable[[Mapping[str, Any]], Awaitable[None]]]:
        """Hold back every other send (in arrival order) and yield a sender that goes first."""
        async with self._lock:

            async def send(message: Mapping[str, Any]) -> None:
                if not self._broken:
                    await self._deliver(message)

            try:
                yield send
            except BaseException:
                self._broken = True  # the held-back messages would follow a hole
                raise

    async def close(self, code: int) -> None:
        """Close the socket; a client that is already gone is fine."""
        with contextlib.suppress(TimeoutError, WebSocketDisconnect, RuntimeError, OSError):
            async with self._lock:
                self._broken = True
                async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                    await self.websocket.close(code)


class Hub:
    """The rooms of this process and who is in them."""

    def __init__(self) -> None:
        self._rooms: dict[str, set[Connection]] = {}
        self._publishing: set[asyncio.Task[None]] = set()

    def presence(self, room: str) -> list[Mapping[str, Any]]:
        """The distinct presence entries of the room (two devices of one player count once)."""
        entries = {
            json.dumps(c.presence, sort_keys=True): c.presence for c in self._rooms.get(room, ())
        }
        return [entries[key] for key in sorted(entries)]

    async def broadcast(self, room: str, message: Mapping[str, Any]) -> None:
        """Send a message to every connection of the room.

        Returns after ``SEND_TIMEOUT_SECONDS`` at the latest, so a connection that is held back
        (see :meth:`Connection.exclusive`) does not stall the caller; its send stays queued.
        """
        sends = [self._spawn(connection.send(message)) for connection in self._rooms.get(room, ())]
        if sends:
            await asyncio.wait(sends, timeout=SEND_TIMEOUT_SECONDS)

    def publish(self, room: str, message: Mapping[str, Any]) -> None:
        """Broadcast without waiting for any client; each receives messages in publish order."""
        self._spawn(self.broadcast(room, message))

    def _spawn(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._publishing.add(task)  # strong reference, as the asyncio docs require
        task.add_done_callback(self._publishing.discard)
        return task

    def add(self, room: str, connection: Connection) -> None:
        """Add a connection without announcing it (see :meth:`announce`)."""
        self._rooms.setdefault(room, set()).add(connection)

    async def join(self, room: str, connection: Connection) -> None:
        """Add a connection and tell the room who is present."""
        self.add(room, connection)
        await self.announce(room)

    async def leave(self, room: str, connection: Connection) -> None:
        """Remove a connection and tell the room who is present."""
        members = self._rooms.get(room)
        if members is None or connection not in members:
            return
        members.discard(connection)
        if not members:
            del self._rooms[room]
        await self.announce(room)

    async def announce(self, room: str) -> None:
        """Tell the room who is present."""
        await self.broadcast(room, {"type": "presence", "connected": self.presence(room)})


hub = Hub()


class _Closed(Exception):  # noqa: N818  (control flow, not an error)
    """Ends a connection; ``code`` is None when the client already left."""

    def __init__(self, code: int | None = None) -> None:
        super().__init__(code)
        self.code = code


def _read(frame: Mapping[str, Any], parse: Callable[[str], Any]) -> dict[str, Any] | None:
    """The message object in a received ASGI frame, or None when it is not one."""
    if frame["type"] == "websocket.disconnect":
        raise _Closed
    text = frame.get("text")
    if text is None:
        raise _Closed(CLOSE_UNSUPPORTED_DATA)
    if len(text) > MAX_MESSAGE_BYTES or len(text.encode("utf-8", "replace")) > MAX_MESSAGE_BYTES:
        raise _Closed(CLOSE_TOO_BIG)
    try:
        message = parse(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        return None
    return message


async def _authenticate(authenticate: Authenticator, message: dict[str, Any]) -> Authenticated:
    token = message.get("token")
    if not isinstance(token, str) or not token:
        raise _Closed(CLOSE_UNAUTHENTICATED)
    try:
        return await authenticate(token)
    except SocketRejectedError as exc:
        raise _Closed(exc.close_code) from None


@dataclass
class _Session:
    """The state of one connection after ``accept``."""

    connection: Connection
    authenticate: Authenticator
    handlers: Mapping[str, MessageHandler]
    timing: SocketTiming
    parse: Callable[[str], Any]
    room: str
    hub: Hub

    async def handshake(self) -> Authenticated:
        try:
            async with asyncio.timeout(self.timing.auth_timeout):
                frame = await self.connection.websocket.receive()
        except TimeoutError:
            raise _Closed(CLOSE_UNAUTHENTICATED) from None
        message = _read(frame, self.parse)
        if message is None or message["type"] != "auth":
            raise _Closed(CLOSE_UNAUTHENTICATED)
        return await _authenticate(self.authenticate, message)

    async def run(self, identity: Authenticated) -> None:
        """Read messages and run the timers until the connection ends (raises ``_Closed``)."""
        loop = asyncio.get_running_loop()
        last_seen = loop.time()
        next_ping = last_seen + self.timing.ping_interval
        expires_at = identity.expires_at
        reauth_by: float | None = None  # set once ``auth_expired`` was sent
        receiving = asyncio.ensure_future(self.connection.websocket.receive())
        try:
            while True:
                now = loop.time()
                waits = [next_ping - now, last_seen + self.timing.heartbeat_timeout - now]
                if reauth_by is None:
                    waits.append((expires_at - datetime.now(UTC)).total_seconds())
                else:
                    waits.append(reauth_by - now)
                done, _ = await asyncio.wait({receiving}, timeout=max(0.0, min(waits)))

                # The timers come first, so a message that arrives late is already refused.
                now = loop.time()
                if reauth_by is None and datetime.now(UTC) >= expires_at:
                    reauth_by = now + self.timing.reauth_grace
                    await self.connection.send({"type": "auth_expired"})

                if done:
                    message = _read(receiving.result(), self.parse)
                    last_seen = loop.time()
                    receiving = asyncio.ensure_future(self.connection.websocket.receive())
                    if message is None:
                        await self.connection.send({"type": "error", "code": "invalid_message"})
                    elif message["type"] == "auth":
                        identity = await self._reauthenticate(identity, message)
                        expires_at, reauth_by = identity.expires_at, None
                    elif message["type"] != "pong":
                        await self._dispatch(identity, message, expired=reauth_by is not None)
                        # Pongs are not read while a long reply is sent.
                        last_seen = loop.time()

                now = loop.time()
                if reauth_by is not None and now >= reauth_by:
                    raise _Closed(CLOSE_UNAUTHENTICATED)
                if now - last_seen >= self.timing.heartbeat_timeout:
                    raise _Closed(CLOSE_GOING_AWAY)
                if now >= next_ping:
                    next_ping = now + self.timing.ping_interval
                    await self.connection.send({"type": "ping"})
                    if identity.refresh_presence is not None:
                        await self._recheck(identity.refresh_presence)
                    if identity.refresh_expiry is not None and reauth_by is None:
                        expires_at = await identity.refresh_expiry()
        finally:
            receiving.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await receiving

    async def _reauthenticate(
        self, current: Authenticated, message: dict[str, Any]
    ) -> Authenticated:
        fresh = await _authenticate(self.authenticate, message)
        if fresh.subject != current.subject:
            raise _Closed(CLOSE_FORBIDDEN)
        # The new snapshot may be older than an event already delivered: replay what follows
        # it, ahead of any further broadcast.
        async with self.connection.exclusive() as send:
            await send({"type": "welcome", **fresh.welcome})
            await self._catch_up(fresh, send)
        await self._set_presence(fresh.presence)
        return fresh

    async def _recheck(self, refresh: Callable[[], Awaitable[Mapping[str, Any]]]) -> None:
        try:
            presence = await refresh()
        except SocketRejectedError as exc:
            raise _Closed(exc.close_code) from None
        await self._set_presence(presence)

    async def _set_presence(self, presence: Mapping[str, Any]) -> None:
        if presence != self.connection.presence:
            self.connection.presence = presence
            await self.hub.announce(self.room)

    async def join_room(self, identity: Authenticated) -> None:
        """Join, then send what was published since ``welcome``, before any broadcast."""
        async with self.connection.exclusive() as send:
            self.hub.add(self.room, self.connection)
            await self._catch_up(identity, send)
        await self.hub.announce(self.room)

    async def _catch_up(
        self, identity: Authenticated, send: Callable[[Mapping[str, Any]], Awaitable[None]]
    ) -> None:
        if identity.catch_up is not None:
            for message in await identity.catch_up():
                await send(message)

    async def _dispatch(
        self, identity: Authenticated, message: dict[str, Any], *, expired: bool
    ) -> None:
        if expired:
            await self.connection.send({"type": "error", "code": "auth_expired"})
            return
        handler = self.handlers.get(message["type"])
        if handler is None:
            await self.connection.send({"type": "error", "code": "unknown_message_type"})
            return
        try:
            reply = await handler(identity, message)
            if isinstance(reply, Stream):
                async with self.connection.exclusive() as send:
                    for item in await reply.read():
                        await send(item)
            elif reply is not None:
                await self.connection.send(reply)
        except SocketRejectedError as exc:
            raise _Closed(exc.close_code) from None


async def serve(
    websocket: WebSocket,
    *,
    room: str,
    authenticate: Authenticator,
    timing: SocketTiming,
    handlers: Mapping[str, MessageHandler] | None = None,
    parse: Callable[[str], Any] = json.loads,
    rooms: Hub = hub,
) -> None:
    """Run one connection to ``room`` until either side ends it.

    The socket closes with 4401 when no valid ``auth`` message arrives in time, or an expired
    credential is not renewed within the grace period; with the authenticator's close code when
    it refuses; with 1001 when the client stops answering the heartbeat; with 1003 or 1009 for a
    binary or oversized message; and with 1011 on an unexpected error.
    """
    await websocket.accept()
    connection = Connection(websocket)
    session = _Session(connection, authenticate, handlers or {}, timing, parse, room, rooms)
    try:
        identity = await session.handshake()
        connection.presence = identity.presence
        await connection.send({"type": "welcome", **identity.welcome})
        await session.join_room(identity)
        await session.run(identity)
    except _Closed as end:
        if end.code is not None:
            logger.info("websocket closed by the server with %s", end.code)
            await connection.close(end.code)
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.exception("websocket connection failed")
        await connection.close(CLOSE_INTERNAL_ERROR)
    finally:
        await rooms.leave(room, connection)
