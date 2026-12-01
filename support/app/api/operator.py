"""API для оператор-сайта (client-chat): очередь обращений, история, ответы клиенту.

Оператор логинится паролем из OPERATOR_PASSWORD и получает JWT с role=operator.
Клиентские JWT (role=user) этими эндпоинтами не принимаются.
"""
import hmac
from datetime import datetime

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.auth import OPERATOR_TTL, create_token, decode_token, require_operator
from app.config import settings
from app.realtime import (
    push_to_operators, push_to_user, register_operator, unregister_operator,
)
from app.shop.service import shop

router = APIRouter(prefix="/api/operator")

OPERATOR_ID = "operator"
CLOSE_TEXT = "Оператор завершил диалог. Спасибо за обращение! Если появятся вопросы — напишите снова."


class LoginIn(BaseModel):
    password: str


class ReplyIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


async def _conn():
    return await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True)


def _user_name(user_id: str) -> str:
    user = shop.get_user(user_id)
    return user.name if user else "Клиент"


def _ts(value: datetime | None) -> str | None:
    return value.astimezone().strftime("%d.%m %H:%M") if value else None


@router.post("/login")
async def login(body: LoginIn):
    if not settings.operator_password:
        raise HTTPException(status_code=503, detail="Вход операторов не настроен (OPERATOR_PASSWORD)")
    if not hmac.compare_digest(body.password.encode(), settings.operator_password.encode()):
        raise HTTPException(status_code=401, detail="Неверный пароль")
    return {"token": create_token(OPERATOR_ID, role="operator", ttl=OPERATOR_TTL)}


@router.get("/dialogs")
async def list_dialogs(status: str = Query("operator", pattern="^(operator|closed)$"),
                       _: str = Depends(require_operator)):
    conn = await _conn()
    try:
        rows = await (await conn.execute(
            """
            SELECT d.id, d.user_id, d.status, d.escalation_reason,
                   -- превью: последний вопрос КЛИЕНТА (не служебный ответ бота)
                   (SELECT m.text FROM messages m WHERE m.dialog_id = d.id AND m.role = 'user'
                    ORDER BY m.id DESC LIMIT 1) AS last_text,
                   (SELECT max(m.created_at) FROM messages m WHERE m.dialog_id = d.id) AS last_at,
                   -- кто писал последним из людей: клиент → ждёт ответа оператора
                   (SELECT m.role FROM messages m WHERE m.dialog_id = d.id
                    AND m.role IN ('user', 'operator') ORDER BY m.id DESC LIMIT 1) AS last_role
            FROM dialogs d
            WHERE d.status = %s
            ORDER BY last_at DESC NULLS LAST
            LIMIT 100
            """, (status,),
        )).fetchall()
    finally:
        await conn.close()
    items = [{
        "id": r[0], "user_id": r[1], "user_name": _user_name(r[1]), "status": r[2],
        "reason": r[3], "last_text": r[4] or "", "last_at": _ts(r[5]),
        "needs_reply": r[2] == "operator" and r[6] == "user",
    } for r in rows]
    # Сначала те, кто ждёт ответа; внутри групп — по свежести (сортировка стабильна)
    items.sort(key=lambda d: not d["needs_reply"])
    return {"items": items}


async def _dialog_or_404(conn, dialog_id: int):
    row = await (await conn.execute(
        "SELECT id, user_id, status, escalation_reason FROM dialogs WHERE id = %s", (dialog_id,),
    )).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Диалог не найден")
    return {"id": row[0], "user_id": row[1], "status": row[2], "reason": row[3]}


@router.get("/dialogs/{dialog_id}")
async def get_dialog(dialog_id: int, _: str = Depends(require_operator)):
    conn = await _conn()
    try:
        dialog = await _dialog_or_404(conn, dialog_id)
        rows = await (await conn.execute(
            "SELECT id, role, text, escalated, escalation_reason, created_at "
            "FROM messages WHERE dialog_id = %s ORDER BY id", (dialog_id,),
        )).fetchall()
    finally:
        await conn.close()
    return {
        **dialog, "user_name": _user_name(dialog["user_id"]),
        "messages": [{"id": r[0], "role": r[1], "text": r[2], "escalated": r[3],
                      "reason": r[4], "time": _ts(r[5])} for r in rows],
    }


@router.post("/dialogs/{dialog_id}/messages", status_code=201)
async def reply(dialog_id: int, body: ReplyIn, operator: str = Depends(require_operator)):
    conn = await _conn()
    try:
        dialog = await _dialog_or_404(conn, dialog_id)
        if dialog["status"] != "operator":
            raise HTTPException(status_code=409, detail="Диалог не у оператора (закрыт или у бота)")
        text = body.text.strip()
        row = await (await conn.execute(
            "INSERT INTO messages (dialog_id, role, text) VALUES (%s, 'operator', %s) "
            "RETURNING id, created_at", (dialog_id, text),
        )).fetchone()
    finally:
        await conn.close()

    message = {"type": "message", "from": "operator", "text": text,
               "message_id": row[0], "time": _ts(row[1]), "dialog_id": dialog_id}
    delivered = await push_to_user(dialog["user_id"], message)
    await push_to_operators({**message, "user_id": dialog["user_id"], "by": operator})
    return {"id": row[0], "delivered": delivered}


@router.post("/dialogs/{dialog_id}/close", status_code=204)
async def close_dialog(dialog_id: int, _: str = Depends(require_operator)):
    conn = await _conn()
    try:
        dialog = await _dialog_or_404(conn, dialog_id)
        if dialog["status"] == "closed":
            return
        await conn.execute("UPDATE dialogs SET status = 'closed' WHERE id = %s", (dialog_id,))
    finally:
        await conn.close()
    await push_to_user(dialog["user_id"], {"type": "closed", "text": CLOSE_TEXT})
    await push_to_operators({"type": "dialog_closed", "dialog_id": dialog_id,
                             "reason": "operator_closed"})


# WebSocket — отдельный роутер без префикса: у APIRouter(prefix=...) префикс
# применяется и к websocket-маршрутам, и путь стал бы /api/operator/ws/operator.
ws_router = APIRouter()


@ws_router.websocket("/ws/operator")
async def operator_ws(websocket: WebSocket, token: str):
    operator = decode_token(token, role="operator")
    if not operator:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    register_operator(websocket)
    try:
        # Клиент шлёт только ping; все события приходят от сервера
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        unregister_operator(websocket)
