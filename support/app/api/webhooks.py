"""Приём ответов операторов из Chatwoot и пересылка клиенту."""
import hashlib
import hmac
import json

import psycopg
from fastapi import APIRouter, HTTPException, Request

from app.config import settings
from app.realtime import push_to_user

router = APIRouter()

# Настройка в Chatwoot:
#   Settings → Integrations → Webhooks → Edit → HMAC Token = значение CHATWOOT_WEBHOOK_SECRET
# Chatwoot будет подписывать каждый запрос заголовком X-Chatwoot-Hmac-Sha256.


@router.post("/webhooks/chatwoot")
async def chatwoot_webhook(request: Request):
    body = await request.body()
    sig = request.headers.get("x-chatwoot-hmac-sha256", "")
    expected = hmac.new(
        settings.chatwoot_webhook_secret.encode(), body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=403)

    p = json.loads(body)
    event = p.get("event")

    async with await psycopg.AsyncConnection.connect(
        settings.database_url, autocommit=True
    ) as conn:
        if event == "message_created":
            # incoming = это мы сами переслали сообщение клиента; private = заметка
            if p.get("message_type") != "outgoing" or p.get("private"):
                return {"ok": True}
            conv_id = (p.get("conversation") or {}).get("id")
            text = p.get("content") or ""
            row = await (await conn.execute(
                "SELECT id, user_id FROM dialogs WHERE chatwoot_conversation_id = %s", (conv_id,)
            )).fetchone()
            if not row:
                return {"ok": True}
            dialog_id, user_id = row
            await conn.execute(
                "INSERT INTO messages (dialog_id, role, text) VALUES (%s, 'operator', %s)",
                (dialog_id, text),
            )
            await push_to_user(user_id, {"type": "message", "from": "operator", "text": text})

        elif event == "conversation_status_changed":
            # Chatwoot кладёт данные беседы в current_conversation (новые версии)
            # или на верхний уровень (старые). Пробуем оба варианта.
            conv = p.get("current_conversation") or {}
            conv_id = conv.get("id") or p.get("id")
            status = conv.get("status") or p.get("status")
            if status == "resolved" and conv_id:
                await conn.execute(
                    "UPDATE dialogs SET status='closed' WHERE chatwoot_conversation_id = %s",
                    (conv_id,),
                )

    return {"ok": True}
