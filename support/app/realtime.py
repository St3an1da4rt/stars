"""Доставка сообщений клиенту: WebSocket, если приложение открыто, иначе пуш."""
from fastapi import WebSocket

_connections: dict[str, set[WebSocket]] = {}


def register(user_id: str, ws: WebSocket) -> None:
    _connections.setdefault(user_id, set()).add(ws)


def unregister(user_id: str, ws: WebSocket) -> None:
    _connections.get(user_id, set()).discard(ws)


async def push_to_user(user_id: str, payload: dict) -> None:
    sockets = list(_connections.get(user_id, ()))
    for ws in sockets:
        try:
            await ws.send_json(payload)
        except Exception:
            unregister(user_id, ws)
    if not sockets:
        await send_push(user_id, payload.get("text", ""))


async def send_push(user_id: str, text: str) -> None:
    # Подключи FCM (firebase_admin.messaging) — Flutter и React Native оба его поддерживают.
    # При нескольких воркерах API замени _connections на Redis pub/sub.
    pass
