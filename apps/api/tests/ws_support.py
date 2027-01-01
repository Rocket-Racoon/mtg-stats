"""An in-process WebSocket client speaking ASGI, on the test's own event loop (S-6.3.2).

Starlette's ``TestClient`` runs the app on another thread and loop, which the rolled-back
``db_session`` cannot cross.
"""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from app.core.db import AppSession
from app.core.websocket import SocketTiming, get_socket_sessions, get_socket_timing

WAIT = 5.0

FAST = SocketTiming(auth_timeout=0.4, ping_interval=0.2, heartbeat_timeout=0.6, reauth_grace=0.5)
PATIENT = SocketTiming(auth_timeout=5, ping_interval=60, heartbeat_timeout=60, reauth_grace=1)
"""No pings or heartbeat timeout in the way of a test about something else."""


class ClosedError(Exception):
    """The server closed the socket with ``code``."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


class Socket:
    def __init__(self, app: FastAPI, path: str) -> None:
        self._to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"t")],
            "client": ("127.0.0.1", 5000),
            "server": ("t", 80),
            "subprotocols": [],
        }
        self._to_app.put_nowait({"type": "websocket.connect"})
        self.task = asyncio.ensure_future(app(scope, self._to_app.get, self._from_app.put))

    async def _next(self) -> dict[str, Any]:
        async with asyncio.timeout(WAIT):
            return await self._from_app.get()

    async def opened(self) -> None:
        assert (await self._next())["type"] == "websocket.accept"

    async def send_text(self, text: str) -> None:
        self._to_app.put_nowait({"type": "websocket.receive", "text": text})

    async def send_bytes(self, data: bytes) -> None:
        self._to_app.put_nowait({"type": "websocket.receive", "bytes": data})

    async def send(self, message: dict[str, Any]) -> None:
        await self.send_text(json.dumps(message))

    async def receive(self, *, skip: tuple[str, ...] = ("ping", "presence")) -> dict[str, Any]:
        """The next message not in ``skip``; raises :class:`ClosedError` on a close."""
        while True:
            frame = await self._next()
            if frame["type"] == "websocket.close":
                raise ClosedError(frame["code"])
            message: dict[str, Any] = json.loads(frame["text"])
            if message["type"] not in skip:
                return message

    async def close_code(self) -> int:
        """Read (ignoring every message) until the server closes."""
        try:
            while True:
                await self.receive()
        except ClosedError as closed:
            return closed.code

    async def disconnect(self) -> None:
        self._to_app.put_nowait({"type": "websocket.disconnect", "code": 1000})
        async with asyncio.timeout(WAIT):
            await self.task


@asynccontextmanager
async def connect(app: FastAPI, path: str) -> AsyncIterator[Socket]:
    socket = Socket(app, path)
    try:
        await socket.opened()
        yield socket
    finally:
        if not socket.task.done():
            with contextlib.suppress(TimeoutError):
                await socket.disconnect()
        socket.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await socket.task


def use_test_sockets(app: FastAPI, session: AppSession, timing: SocketTiming) -> None:
    """Give the socket the rolled-back test session (one user at a time) and short timers."""
    lock = asyncio.Lock()

    @asynccontextmanager
    async def open_session() -> AsyncIterator[AppSession]:
        async with lock:
            yield session

    app.dependency_overrides[get_socket_sessions] = lambda: open_session
    app.dependency_overrides[get_socket_timing] = lambda: timing
