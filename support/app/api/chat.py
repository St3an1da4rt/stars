"""WebSocket чат: JWT-аутентификация + полный пайплайн обработки сообщений."""
import asyncio

import psycopg
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from jose import JWTError, jwt
from pydantic import BaseModel

from app.actions.orders import get_bonus_balance, get_order_status
from app.config import settings
from app.integrations.chatwoot import Chatwoot
from app.kb import store
from app.pipeline.intent import decide
from app.llm import get_llm
from app.pipeline.pii import mask_pii
from app.pipeline.rules import wants_operator
from app.realtime import register, unregister

router = APIRouter()

_llm = None


def _get_llm():
    global _llm
    if _llm is None:
        _llm = get_llm(
            settings.llm_provider,
            api_key=settings.groq_api_key,
            model=settings.groq_model,
        )
    return _llm


async def _open_conn():
    return await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True)


# ---------- helpers ----------

async def _get_or_create_dialog(conn, user_id: str) -> dict:
    row = await (await conn.execute(
        "SELECT id, status, clarifications, chatwoot_source_id, chatwoot_conversation_id "
        "FROM dialogs WHERE user_id = %s AND status != 'closed' ORDER BY id DESC LIMIT 1",
        (user_id,),
    )).fetchone()
    if row:
        keys = ["id", "status", "clarifications", "chatwoot_source_id", "chatwoot_conversation_id"]
        return dict(zip(keys, row))
    row = await (await conn.execute(
        "INSERT INTO dialogs (user_id) VALUES (%s) RETURNING id", (user_id,)
    )).fetchone()
    return {"id": row[0], "status": "bot", "clarifications": 0,
            "chatwoot_source_id": None, "chatwoot_conversation_id": None}


async def _reload_dialog(conn, dialog_id: int) -> dict:
    row = await (await conn.execute(
        "SELECT id, status, clarifications, chatwoot_source_id, chatwoot_conversation_id "
        "FROM dialogs WHERE id = %s", (dialog_id,),
    )).fetchone()
    keys = ["id", "status", "clarifications", "chatwoot_source_id", "chatwoot_conversation_id"]
    return dict(zip(keys, row))


async def _save_msg(conn, dialog_id: int, role: str, text: str, **kw) -> int:
    row = await (await conn.execute(
        "INSERT INTO messages (dialog_id, role, text, matched_intent_id, score, escalated, escalation_reason) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (dialog_id, role, text,
         kw.get("intent_id"), kw.get("score"),
         kw.get("escalated", False), kw.get("reason")),
    )).fetchone()
    return row[0]


async def _get_history(conn, dialog_id: int) -> list[tuple[str, str]]:
    rows = await (await conn.execute(
        "SELECT role, text FROM messages WHERE dialog_id = %s ORDER BY id", (dialog_id,)
    )).fetchall()
    return [(r[0], r[1]) for r in rows]


def _sync_search(query: str, k: int) -> list[dict]:
    with store.connect() as conn:
        return store.search(conn, query, k)


async def _vector_search(query: str, k: int = 3) -> list[dict]:
    return await asyncio.to_thread(_sync_search, query, k)


async def _escalate(conn, dialog: dict, user_id: str, masked_text: str,
                    reason: str, top_intent: str | None = None) -> str:
    history = await _get_history(conn, dialog["id"])
    if not history or history[-1][1] != masked_text:
        history.append(("user", masked_text))

    cw = Chatwoot()
    try:
        source_id, conv_id = await cw.escalate(
            user_id=user_id,
            source_id=dialog["chatwoot_source_id"],
            conversation_id=dialog["chatwoot_conversation_id"],
            history=history,
            reason=reason,
            top_intent=top_intent,
        )
    except Exception:
        await cw.close()
        return ("Хочу соединить вас с оператором, но сервис поддержки временно недоступен. "
                "Попробуйте позже или позвоните нам напрямую.")
    else:
        await cw.close()

    await conn.execute(
        "UPDATE dialogs SET status='operator', chatwoot_source_id=%s, chatwoot_conversation_id=%s "
        "WHERE id=%s", (source_id, conv_id, dialog["id"]),
    )
    dialog.update(status="operator", chatwoot_source_id=source_id,
                  chatwoot_conversation_id=conv_id)

    _msgs = {
        "pii": "Обнаружены конфиденциальные данные. Соединяю с оператором, ожидайте.",
        "user_request": "Соединяю вас с оператором. Ожидайте ответа.",
        "no_match": "Не могу найти ответ. Соединяю с оператором.",
    }
    return _msgs.get(reason, "Соединяю с оператором.")


# ---------- main handler ----------

async def _handle(ws: WebSocket, conn, dialog: dict, user_id: str, text: str) -> None:
    # 1. PII-фильтр
    masked, has_pii = mask_pii(text)
    msg_id = await _save_msg(conn, dialog["id"], "user", masked,
                              escalated=has_pii, reason="pii" if has_pii else None)

    if has_pii:
        reply = await _escalate(conn, dialog, user_id, masked, reason="pii")
        bot_id = await _save_msg(conn, dialog["id"], "bot", reply)
        await ws.send_json({"type": "message", "from": "bot", "text": reply, "message_id": bot_id})
        return

    # Перечитываем статус (оператор мог ответить через вебхук)
    dialog.update(await _reload_dialog(conn, dialog["id"]))

    # 7. Режим оператора — пересылаем в Chatwoot
    if dialog["status"] == "operator":
        if dialog["chatwoot_source_id"] and dialog["chatwoot_conversation_id"]:
            cw = Chatwoot()
            try:
                await cw.send_from_client(
                    dialog["chatwoot_source_id"],
                    int(dialog["chatwoot_conversation_id"]),
                    masked,
                )
            finally:
                await cw.close()
        return

    # 2. Правило: явная просьба оператора
    if wants_operator(masked):
        await conn.execute(
            "UPDATE messages SET escalated=TRUE, escalation_reason='user_request' WHERE id=%s",
            (msg_id,),
        )
        reply = await _escalate(conn, dialog, user_id, masked, reason="user_request")
        bot_id = await _save_msg(conn, dialog["id"], "bot", reply)
        await ws.send_json({"type": "message", "from": "bot", "text": reply, "message_id": bot_id})
        return

    # 3. Векторный поиск
    results = await _vector_search(masked, k=3)

    # 4. Решение
    decision = decide(results, settings.similarity_threshold)

    if decision in ("no_match", "clarify"):
        llm = _get_llm()
        try:
            if hasattr(llm, "answer"):
                reply = await llm.answer(masked)
            else:
                reply = None
        except Exception as exc:
            import logging
            logging.getLogger(__name__).error("LLM answer error: %s", exc)
            reply = None
        reply = reply or "Не могу найти ответ на ваш вопрос. Попробуйте переформулировать."
        bot_id = await _save_msg(conn, dialog["id"], "bot", reply)
        await ws.send_json({"type": "message", "from": "bot", "text": reply,
                            "message_id": bot_id})
        return

    # 5. Ответ
    top = results[0]

    if top["answer_type"] == "template":
        llm = _get_llm()
        rephrased = await llm.complete(top["answer"], masked)
        reply = rephrased if rephrased else top["answer"]

    elif top["answer_type"] == "llm":
        llm = _get_llm()
        reply = await llm.complete(top["answer"], masked)
        if reply is None:
            # статья не дала ответа — пробуем свободный ответ, но со статьёй как контекстом
            try:
                if hasattr(llm, "answer"):
                    reply = await llm.answer(masked, context=top["answer"])
                else:
                    reply = None
            except Exception:
                reply = None
            if not reply:
                reply = "Не могу найти точный ответ. Уточните, пожалуйста, вопрос."

    elif top["answer_type"] == "action":
        action = top["answer"]
        if action == "get_order_status":
            reply = await get_order_status(user_id)
        elif action == "get_bonus_balance":
            reply = await get_bonus_balance(user_id)
        elif action == "escalate":
            await conn.execute(
                "UPDATE messages SET escalated=TRUE, escalation_reason='user_request' WHERE id=%s",
                (msg_id,),
            )
            reply = await _escalate(conn, dialog, user_id, masked, reason="user_request",
                                     top_intent=top["slug"])
            bot_id = await _save_msg(conn, dialog["id"], "bot", reply,
                                      intent_id=top["intent_id"], score=top["score"])
            await ws.send_json({"type": "message", "from": "bot", "text": reply,
                                "message_id": bot_id})
            return
        else:
            reply = "Действие временно недоступно."
    else:
        reply = top["answer"] or "Нет ответа."

    # Сбрасываем счётчик уточнений после успешного ответа
    await conn.execute("UPDATE dialogs SET clarifications=0 WHERE id=%s", (dialog["id"],))
    dialog["clarifications"] = 0

    bot_id = await _save_msg(conn, dialog["id"], "bot", reply,
                              intent_id=top["intent_id"], score=top["score"])
    await ws.send_json({"type": "message", "from": "bot", "text": reply,
                        "message_id": bot_id, "show_feedback": True})


# ---------- endpoints ----------

@router.websocket("/ws/chat")
async def ws_chat(websocket: WebSocket, token: str):
    try:
        payload = jwt.decode(token, settings.jwt_secret,
                             algorithms=[settings.jwt_algorithm])
        user_id: str = payload["sub"]
    except (JWTError, KeyError):
        await websocket.close(code=1008)
        return

    await websocket.accept()
    register(user_id, websocket)

    conn = await _open_conn()
    try:
        dialog = await _get_or_create_dialog(conn, user_id)
        async for data in websocket.iter_json():
            text = (data.get("text") or "").strip()
            if text:
                await _handle(websocket, conn, dialog, user_id, text)
    except WebSocketDisconnect:
        pass
    finally:
        unregister(user_id, websocket)
        await conn.close()


@router.post("/debug/token")
async def debug_token(user_id: str):
    """Только для разработки (DEBUG_MODE=true). Выдаёт JWT по user_id."""
    if not settings.debug_mode:
        from fastapi import HTTPException
        raise HTTPException(status_code=404)
    token = jwt.encode({"sub": user_id}, settings.jwt_secret,
                       algorithm=settings.jwt_algorithm)
    return {"token": token}


class _FeedbackIn(BaseModel):
    helpful: bool


@router.post("/feedback/{message_id}", status_code=204)
async def post_feedback(message_id: int, body: _FeedbackIn):
    conn = await _open_conn()
    try:
        await conn.execute(
            "INSERT INTO feedback (message_id, helpful) VALUES (%s, %s) "
            "ON CONFLICT (message_id) DO UPDATE SET helpful = EXCLUDED.helpful",
            (message_id, body.helpful),
        )
    finally:
        await conn.close()
