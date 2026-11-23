"""Отправка диалогов в Chatwoot (inbox типа API).

Настройка в Chatwoot:
  Settings -> Inboxes -> Add Inbox -> API
    Webhook URL: https://<твой-бэкенд>/webhooks/chatwoot/<CHATWOOT_WEBHOOK_SECRET>
  После создания в настройках inbox (Configuration) будет inbox_identifier.
  Токен для заметок/меток: Profile settings -> Access Token.

Два вида API:
  Client API (/public/api/v1/inboxes/...) — пишем ОТ ИМЕНИ КЛИЕНТА (входящие).
  Application API (/api/v1/accounts/...) — служебное: приватные заметки, метки.
"""
import httpx

from app.config import settings

BASE = settings.chatwoot_url.rstrip("/")
INBOX = settings.chatwoot_inbox_identifier
ACCOUNT_ID = settings.chatwoot_account_id
TOKEN = settings.chatwoot_api_token

REASONS = {
    "pii": "Клиент прислал секретные данные (замаскированы)",
    "user_request": "Клиент попросил оператора",
    "no_match": "Бот не нашёл ответ после уточнений",
}


class Chatwoot:
    def __init__(self) -> None:
        self.http = httpx.AsyncClient(base_url=BASE, timeout=10)

    # ---------- Client API: от имени клиента ----------
    async def create_contact(self, user_id: str, name: str | None = None) -> str:
        r = await self.http.post(
            f"/public/api/v1/inboxes/{INBOX}/contacts",
            json={"identifier": user_id, "name": name or f"Клиент {user_id}"},
        )
        r.raise_for_status()
        return r.json()["source_id"]  # сохрани в dialogs.chatwoot_source_id

    async def create_conversation(self, source_id: str, attrs: dict | None = None) -> int:
        r = await self.http.post(
            f"/public/api/v1/inboxes/{INBOX}/contacts/{source_id}/conversations",
            json={"custom_attributes": attrs or {}},
        )
        r.raise_for_status()
        return r.json()["id"]  # сохрани в dialogs.chatwoot_conversation_id

    async def send_from_client(self, source_id: str, conversation_id: int, text: str) -> None:
        r = await self.http.post(
            f"/public/api/v1/inboxes/{INBOX}/contacts/{source_id}"
            f"/conversations/{conversation_id}/messages",
            json={"content": text},
        )
        r.raise_for_status()

    # ---------- Application API: служебное ----------
    async def private_note(self, conversation_id: int, text: str) -> None:
        """Заметка, которую видит только оператор (клиенту не уходит)."""
        r = await self.http.post(
            f"/api/v1/accounts/{ACCOUNT_ID}/conversations/{conversation_id}/messages",
            headers={"api_access_token": TOKEN},
            json={"content": text, "message_type": "outgoing", "private": True},
        )
        r.raise_for_status()

    async def add_labels(self, conversation_id: int, labels: list[str]) -> None:
        r = await self.http.post(
            f"/api/v1/accounts/{ACCOUNT_ID}/conversations/{conversation_id}/labels",
            headers={"api_access_token": TOKEN},
            json={"labels": labels},
        )
        r.raise_for_status()

    # ---------- Главная функция ----------
    async def escalate(
        self,
        *,
        user_id: str,
        source_id: str | None,
        conversation_id: int | None,
        history: list[tuple[str, str]],  # [(role, masked_text), ...] — уже без номеров карт!
        reason: str,
        top_intent: str | None = None,
    ) -> tuple[str, int]:
        """Передать диалог оператору. Возвращает (source_id, conversation_id) для сохранения."""
        if not source_id:
            source_id = await self.create_contact(user_id)
        if not conversation_id:
            conversation_id = await self.create_conversation(
                source_id, {"user_id": user_id, "reason": reason}
            )

        transcript = "\n".join(
            f"{'Клиент' if role == 'user' else 'Бот'}: {text}" for role, text in history[:-1]
        )
        note = f"Причина: {REASONS.get(reason, reason)}"
        if top_intent:
            note += f"\nБлижайшее намерение: {top_intent}"
        if transcript:
            note += f"\n\nИстория с ботом:\n{transcript}"
        await self.private_note(conversation_id, note)
        await self.add_labels(conversation_id, [f"esc-{reason.replace('_', '-')}"])

        # последнее сообщение клиента — как входящее, чтобы оператор ответил на него
        await self.send_from_client(source_id, conversation_id, history[-1][1])
        return source_id, conversation_id

    async def close(self) -> None:
        await self.http.aclose()
