"""WebSocket чат клиента и служебные эндпоинты.

Пайплайн сообщения (строго по порядку, см. MVP_SPEC.md):
  1. PII-фильтр → при находке эскалация оператору (reason=pii)
  2. Диалог уже у оператора → пересылаем оператору, бот молчит
  3. Явная просьба оператора → эскалация (reason=user_request)
  4. Векторный поиск по faq.yaml → answer | clarify | no_match
  5. answer: template — как есть; llm — RAG по статье (нет ответа → эскалация);
     action — функция бэкенда (user_id только из JWT)
  6. clarify / no_match: до MAX_CLARIFICATIONS неудач просим переформулировать,
     дальше эскалация (reason=no_match)
"""
import asyncio
import json
import logging

import psycopg
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from jose import jwt
from pydantic import BaseModel

from app.actions.orders import get_bonus_balance, get_order_status
from app.auth import decode_token, require_user
from app.config import settings
from app.kb import store
from app.llm import LLMUnavailable, get_llm
from app.notifications.email import notify_operator
from app.pipeline.intent import decide
from app.pipeline.pii import scan_pii
from app.pipeline.rules import wants_operator
from app.realtime import (
    operators_online, push_to_operators, push_to_user, register, unregister,
)

router = APIRouter()
log = logging.getLogger(__name__)

GREETING = "Здравствуйте! 👋 Я помощник Stars Coffee. Задайте ваш вопрос — постараюсь помочь."
OPERATOR_OPTION = "Связаться с оператором"
# Быстрые ответы в начале диалога — частые вопросы из faq.yaml
SUGGESTIONS = [
    "Во сколько вы открываетесь?",
    "Сколько у меня бонусов?",
    "Где мой заказ?",
    "Как оплатить бонусами?",
    OPERATOR_OPTION,
]
MAX_CLARIFICATIONS = 2
MAX_MESSAGE_LEN = 2000

_ESCALATION_REPLY = {
    "pii": ("Обнаружены конфиденциальные данные. Номер в переписке скрыт. "
            "Соединяю вас с оператором, ожидайте ответа."),
    "user_request": "Соединяю вас с оператором. Ожидайте ответа.",
    "no_match": "Не нашёл точного ответа. Соединяю вас с оператором, ожидайте ответа.",
}
_OFFLINE_SUFFIX = " Сейчас все операторы заняты — ответим в ближайшее время."

_bg_tasks: set[asyncio.Task] = set()
_llm = None


def _get_llm():
    global _llm
    if _llm is None:
        _llm = get_llm(settings.llm_provider, api_key=settings.groq_api_key,
                       model=settings.groq_model)
    return _llm


async def _open_conn():
    return await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True)


# ---------- работа с БД ----------

_DIALOG_COLS = "id, status, clarifications, escalation_reason"


def _dialog_row(row) -> dict:
    return dict(zip(["id", "status", "clarifications", "escalation_reason"], row))


async def _ensure_dialog(conn, user_id: str) -> tuple[dict, bool]:
    """Открытый диалог пользователя или новый. Возвращает (диалог, создан_ли)."""
    row = await (await conn.execute(
        f"SELECT {_DIALOG_COLS} FROM dialogs WHERE user_id = %s AND status != 'closed' "
        "ORDER BY id DESC LIMIT 1", (user_id,),
    )).fetchone()
    if row:
        return _dialog_row(row), False
    row = await (await conn.execute(
        "INSERT INTO dialogs (user_id) VALUES (%s) RETURNING id", (user_id,)
    )).fetchone()
    return {"id": row[0], "status": "bot", "clarifications": 0, "escalation_reason": None}, True


async def _save_msg(conn, dialog_id: int, role: str, text: str, *, intent_id=None, score=None,
                    escalated: bool = False, reason: str | None = None) -> int:
    row = await (await conn.execute(
        "INSERT INTO messages (dialog_id, role, text, matched_intent_id, score, escalated, "
        "escalation_reason) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (dialog_id, role, text, intent_id, score, escalated, reason),
    )).fetchone()
    return row[0]


async def _history(conn, dialog_id: int) -> list[dict]:
    rows = await (await conn.execute(
        "SELECT id, role, text, created_at, matched_intent_id FROM messages "
        "WHERE dialog_id = %s ORDER BY id",
        (dialog_id,),
    )).fetchall()
    return [{"message_id": r[0], "role": r[1], "text": r[2],
             "time": r[3].astimezone().strftime("%H:%M"), "intent_id": r[4]} for r in rows]


def _to_client(m: dict) -> dict:
    """Сообщение из истории → формат, который понимает клиентская страница."""
    out = {"type": "message", "from": m["role"], "text": m["text"],
           "message_id": m["message_id"], "time": m["time"]}
    if m["role"] == "bot" and m.get("intent_id") is not None:
        out["show_feedback"] = True  # оценивать имеет смысл только ответы из базы знаний
    return out


def _sync_search(query: str, k: int) -> list[dict]:
    with store.connect() as conn:
        return store.search(conn, query, k)


async def _vector_search(query: str, k: int = 3) -> list[dict]:
    return await asyncio.to_thread(_sync_search, query, k)


# ---------- отправка и эскалация ----------

async def _bot_say(ws: WebSocket, conn, dialog_id: int, text: str,
                   options: list[str] | None = None, **kw) -> None:
    """Сохраняет и отправляет ответ бота. options — кнопки быстрых ответов под сообщением."""
    msg_id = await _save_msg(conn, dialog_id, "bot", text, **kw)
    payload = {"type": "message", "from": "bot", "text": text, "message_id": msg_id,
               # оценка нужна только ответам из базы знаний, не приветствию и не уточнениям
               "show_feedback": kw.get("intent_id") is not None}
    if options:
        payload["options"] = options
    await ws.send_json(payload)


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


async def _escalate(ws: WebSocket, conn, dialog: dict, user_id: str, reason: str,
                    top_intent: str | None = None) -> None:
    await conn.execute(
        "UPDATE dialogs SET status = 'operator', escalation_reason = %s, clarifications = 0 "
        "WHERE id = %s", (reason, dialog["id"]),
    )
    dialog.update(status="operator", escalation_reason=reason, clarifications=0)

    history = await _history(conn, dialog["id"])
    await push_to_operators({
        "type": "dialog_escalated", "dialog_id": dialog["id"], "user_id": user_id,
        "reason": reason, "last_text": history[-1]["text"] if history else "",
    })
    # Письмо — дополнительный канал, ошибка почты не должна ломать эскалацию
    _spawn(notify_operator(user_id,
                           [("user" if h["role"] == "user" else "bot", h["text"]) for h in history],
                           reason, top_intent))

    reply = _ESCALATION_REPLY[reason]
    if operators_online() == 0:
        reply += _OFFLINE_SUFFIX
    await _bot_say(ws, conn, dialog["id"], reply)
    await ws.send_json({"type": "status", "mode": "operator"})


async def _answer_from_faq(top: dict, masked: str, user_id: str) -> str | None:
    """Текст ответа по намерению. None → ответа нет, нужна эскалация."""
    atype = top["answer_type"]
    if atype == "template":
        return top["answer"]

    if atype == "llm":
        try:
            return await _get_llm().complete(top["answer"], masked)
        except LLMUnavailable:
            # модель недоступна — честно отдаём проверенную статью целиком
            return top["answer"]

    if atype == "action":
        action = top["answer"]
        if action == "get_order_status":
            return await get_order_status(user_id)
        if action == "get_bonus_balance":
            return await get_bonus_balance(user_id)
        if action == "escalate":
            return None
        log.error("Неизвестное действие в faq: %s", action)
        return "Этот запрос временно недоступен."

    return top["answer"] or None


async def _unclear(ws: WebSocket, conn, dialog: dict, user_id: str, results: list[dict],
                   decision: str) -> None:
    """clarify / no_match: уточнение, а после MAX_CLARIFICATIONS неудач — оператор."""
    clarifications = dialog["clarifications"] + 1
    if clarifications >= MAX_CLARIFICATIONS:
        await _escalate(ws, conn, dialog, user_id, "no_match")
        return

    await conn.execute("UPDATE dialogs SET clarifications = %s WHERE id = %s",
                       (clarifications, dialog["id"]))
    dialog["clarifications"] = clarifications

    options = [r["matched_example"] for r in results[:2] if r.get("source") != "content"]
    if decision == "clarify" and len(options) == 2:
        text = f"Уточните, пожалуйста: вы имеете в виду «{options[0]}» или «{options[1]}»?"
        buttons = options + [OPERATOR_OPTION]
    else:
        text = ("Не нашёл ответа на этот вопрос. Переформулируйте его или напишите «оператор», "
                "чтобы связаться с живым сотрудником.")
        buttons = [OPERATOR_OPTION]
    await _bot_say(ws, conn, dialog["id"], text, options=buttons)


# ---------- обработка сообщения ----------

async def _handle(ws: WebSocket, conn, user_id: str, text: str) -> None:
    dialog, created = await _ensure_dialog(conn, user_id)
    if created:  # прошлый диалог закрыт оператором — начинаем новый с ботом
        await ws.send_json({"type": "status", "mode": "bot"})
        await _bot_say(ws, conn, dialog["id"], GREETING)

    # 1. PII — до сохранения и любых внешних вызовов
    masked, kinds = scan_pii(text)
    has_pii = bool(kinds)
    await _save_msg(conn, dialog["id"], "user", masked, escalated=has_pii,
                    reason="pii" if has_pii else None)

    # 2. Диалог уже у оператора — бот молчит, пересылаем
    if dialog["status"] == "operator":
        await push_to_operators({
            "type": "message", "dialog_id": dialog["id"], "user_id": user_id,
            "from": "user", "text": masked,
        })
        if has_pii:
            await _bot_say(ws, conn, dialog["id"], (
                "Пожалуйста, не отправляйте номера карт, CVC, пароли и другие платёжные данные. "
                "Номер в переписке скрыт."))
        else:
            await ws.send_json({"type": "ack"})
        return

    # 1 (продолжение). Найдены секреты → оператор
    if has_pii:
        await _escalate(ws, conn, dialog, user_id, "pii")
        return

    # 3. Явная просьба оператора
    if wants_operator(masked):
        await _escalate(ws, conn, dialog, user_id, "user_request")
        return

    # 4. Поиск по faq
    try:
        results = await _vector_search(masked, k=3)
    except Exception:
        log.exception("Ошибка векторного поиска")
        await _bot_say(ws, conn, dialog["id"], "Сейчас не могу обработать вопрос. Попробуйте позже.")
        return
    decision = decide(results, settings.similarity_threshold)

    if decision != "answer":
        await _unclear(ws, conn, dialog, user_id, results, decision)
        return

    # 5. Ответ по намерению
    top = results[0]
    reply = await _answer_from_faq(top, masked, user_id)
    if reply is None:
        reason = "user_request" if top["answer_type"] == "action" else "no_match"
        await _escalate(ws, conn, dialog, user_id, reason, top_intent=top["slug"])
        return

    await conn.execute("UPDATE dialogs SET clarifications = 0 WHERE id = %s", (dialog["id"],))
    await _bot_say(ws, conn, dialog["id"], reply, intent_id=top["intent_id"], score=top["score"])


# ---------- endpoints ----------

@router.websocket("/ws/chat")
async def ws_chat(websocket: WebSocket, token: str):
    user_id = decode_token(token, role="user")
    if not user_id:
        await websocket.close(code=1008)
        return

    await websocket.accept()
    register(user_id, websocket)
    conn = await _open_conn()
    try:
        dialog, created = await _ensure_dialog(conn, user_id)
        if created:
            await _save_msg(conn, dialog["id"], "bot", GREETING)
        # Восстанавливаем переписку: после перезагрузки страницы видно и ответы оператора
        history = await _history(conn, dialog["id"])
        await websocket.send_json({"type": "history",
                                   "messages": [_to_client(m) for m in history]})
        # Режим диалога для шапки чата; подсказки — пока клиент ничего не спросил
        asked = any(m["role"] == "user" for m in history)
        await websocket.send_json({
            "type": "status", "mode": dialog["status"],
            "operator_joined": any(m["role"] == "operator" for m in history),
            "suggestions": [] if asked or dialog["status"] != "bot" else SUGGESTIONS,
        })

        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except ValueError:
                continue
            text = str(data.get("text") or "").strip()[:MAX_MESSAGE_LEN] if isinstance(data, dict) else ""
            if text:
                await _handle(websocket, conn, user_id, text)
    except WebSocketDisconnect:
        pass
    finally:
        unregister(user_id, websocket)
        await conn.close()


@router.post("/debug/token")
async def debug_token(user_id: str):
    """Только для разработки (DEBUG_MODE=true). Выдаёт клиентский JWT по user_id."""
    if not settings.debug_mode:
        raise HTTPException(status_code=404)
    return {"token": jwt.encode({"sub": user_id, "role": "user"}, settings.jwt_secret,
                                algorithm=settings.jwt_algorithm)}


class _FeedbackIn(BaseModel):
    helpful: bool


@router.post("/feedback/{message_id}", status_code=204)
async def post_feedback(message_id: int, body: _FeedbackIn, user_id: str = Depends(require_user)):
    conn = await _open_conn()
    try:
        # Оценивать можно только свои сообщения бота
        row = await (await conn.execute(
            "SELECT m.id FROM messages m JOIN dialogs d ON d.id = m.dialog_id "
            "WHERE m.id = %s AND d.user_id = %s AND m.role = 'bot'", (message_id, user_id),
        )).fetchone()
        if not row:
            raise HTTPException(status_code=404)
        await conn.execute(
            "INSERT INTO feedback (message_id, helpful) VALUES (%s, %s) "
            "ON CONFLICT (message_id) DO UPDATE SET helpful = EXCLUDED.helpful",
            (message_id, body.helpful),
        )
    finally:
        await conn.close()


@router.delete("/chat/history", status_code=204)
async def clear_history(user_id: str = Depends(require_user)):
    """Закрывает все открытые диалоги пользователя — история начинается заново."""
    conn = await _open_conn()
    try:
        rows = await (await conn.execute(
            "UPDATE dialogs SET status = 'closed' WHERE user_id = %s AND status != 'closed' "
            "RETURNING id", (user_id,),
        )).fetchall()
    finally:
        await conn.close()
    for (dialog_id,) in rows:
        await push_to_operators({"type": "dialog_closed", "dialog_id": dialog_id,
                                 "reason": "client_cleared"})
