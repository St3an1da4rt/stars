"""Доставка событий в реальном времени: клиентам (WebSocket) и операторам (WebSocket).

Важно: реестр в памяти процесса — API нужно запускать ОДНИМ воркером (uvicorn без --workers).
Для нескольких воркеров заменить на Redis pub/sub.
"""
import logging

from fastapi import WebSocket

log = logging.getLogger(__name__)

_clients: dict[str, set[WebSocket]] = {}
_operators: set[WebSocket] = set()


def register(user_id: str, ws: WebSocket) -> None:
    _clients.setdefault(user_id, set()).add(ws)


def unregister(user_id: str, ws: WebSocket) -> None:
    sockets = _clients.get(user_id)
    if sockets is not None:
        sockets.discard(ws)
        if not sockets:
            _clients.pop(user_id, None)


def register_operator(ws: WebSocket) -> None:
    _operators.add(ws)


def unregister_operator(ws: WebSocket) -> None:
    _operators.discard(ws)


def operators_online() -> int:
    return len(_operators)


async def push_to_user(user_id: str, payload: dict) -> bool:
    """Отправляет событие всем открытым вкладкам клиента. True — хотя бы одна доставлена."""
    delivered = False
    for ws in list(_clients.get(user_id, ())):
        try:
            await ws.send_json(payload)
            delivered = True
        except Exception:
            unregister(user_id, ws)
    return delivered


async def push_to_operators(payload: dict) -> None:
    for ws in list(_operators):
        try:
            await ws.send_json(payload)
        except Exception:
            unregister_operator(ws)
