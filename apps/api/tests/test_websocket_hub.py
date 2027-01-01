"""Unit tests of the generic hub: handlers, failures and logging (``app.core.websocket``)."""

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI, WebSocket

from app.core import websocket as rooms
from tests.ws_support import PATIENT, ClosedError, connect


def _app(
    authenticate: rooms.Authenticator, handlers: dict[str, rooms.MessageHandler] | None = None
) -> tuple[FastAPI, rooms.Hub]:
    app, hub = FastAPI(), rooms.Hub()

    @app.websocket("/ws")
    async def socket(websocket: WebSocket) -> None:
        await rooms.serve(
            websocket,
            room="r",
            authenticate=authenticate,
            timing=PATIENT,
            handlers=handlers,
            rooms=hub,
        )

    return app, hub


async def _allow(token: str) -> rooms.Authenticated:
    return rooms.Authenticated(
        subject="s",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        welcome={"token_seen": bool(token)},
        presence={"id": "s"},
    )


async def test_handler_reply_is_sent_and_room_is_emptied_afterwards() -> None:
    async def echo(identity: rooms.Authenticated, message: dict[str, Any]) -> dict[str, Any] | None:
        return {"type": "echo", "n": message["n"]} if message["n"] else None

    app, hub = _app(_allow, {"echo": echo})
    async with connect(app, "/ws") as socket:
        await socket.send({"type": "auth", "token": "t"})
        assert (await socket.receive())["type"] == "welcome"
        await socket.send({"type": "echo", "n": 0})
        await socket.send({"type": "echo", "n": 2})
        assert await socket.receive() == {"type": "echo", "n": 2}
        assert hub.presence("r") == [{"id": "s"}]
    assert hub.presence("r") == []


async def test_unexpected_error_closes_1011_and_never_logs_the_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def boom(token: str) -> rooms.Authenticated:
        raise LookupError("database down")

    app, _ = _app(boom)
    with caplog.at_level(logging.DEBUG):
        async with connect(app, "/ws") as socket:
            await socket.send({"type": "auth", "token": "secret-token-value"})
            assert await socket.close_code() == 1011
    assert "secret-token-value" not in caplog.text


async def test_a_write_that_times_out_closes_the_socket_and_nothing_follows_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write = rooms.Connection._write

    async def stall_on_two(self: rooms.Connection, message: Mapping[str, Any]) -> None:
        if message.get("n") == 2:
            await asyncio.sleep(10)
        await write(self, message)

    monkeypatch.setattr(rooms.Connection, "_write", stall_on_two)
    app, hub = _app(_allow)
    async with connect(app, "/ws") as socket:
        await socket.send({"type": "auth", "token": "t"})
        assert (await socket.receive())["type"] == "welcome"
        monkeypatch.setattr(rooms, "SEND_TIMEOUT_SECONDS", 0.1)
        for n in (1, 2, 3):
            hub.publish("r", {"type": "event", "n": n})
        assert await socket.receive() == {"type": "event", "n": 1}
        with pytest.raises(ClosedError) as closed:
            await socket.receive()
    assert closed.value.code == 1001
