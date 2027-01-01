"""HTTP layer of the ``games`` domain: the WebSocket game room (S-6.3.2).

No REST endpoint yet. The socket is mounted at ``/ws/games/{game_id}``, outside ``/api/v1``
(architecture section 1); its messages are described in ``app.games.schemas``.
"""

from fastapi import APIRouter, WebSocket

from app.core.websocket import SocketSessionsDep, SocketTimingDep
from app.games.services import serve_game_room

router = APIRouter()


@router.websocket("/ws/games/{game_id}")
async def game_room(
    websocket: WebSocket, game_id: str, sessions: SocketSessionsDep, timing: SocketTimingDep
) -> None:
    """Join a game's live room; the first message must be ``auth``."""
    await serve_game_room(websocket, game_id, sessions=sessions, timing=timing)
