"""Отправка email-уведомлений оператору при эскалации диалога."""
import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import settings

log = logging.getLogger(__name__)

REASONS_RU = {
    "pii": "клиент прислал конфиденциальные данные",
    "user_request": "клиент попросил оператора",
    "no_match": "бот не нашёл ответ",
}


def _build_message(
    user_id: str,
    history: list[tuple[str, str]],
    reason: str,
    top_intent: str | None,
) -> EmailMessage:
    reason_text = REASONS_RU.get(reason, reason)
    subject = f"[Stars Coffee] Эскалация: {reason_text}"

    lines = [
        f"Пользователь: {user_id}",
        f"Причина: {reason_text}",
    ]
    if top_intent:
        lines.append(f"Намерение: {top_intent}")
    lines += ["", "── История диалога ──"]
    for role, text in history:
        speaker = "Клиент" if role == "user" else "Бот"
        lines.append(f"{speaker}: {text}")

    sender = settings.smtp_from or settings.smtp_user
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = settings.notify_email
    msg.set_content("\n".join(lines))
    return msg


def _send_sync(msg: EmailMessage) -> None:
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=ctx) as smtp:
        smtp.login(settings.smtp_user, settings.smtp_password)
        smtp.send_message(msg)


async def notify_operator(
    user_id: str,
    history: list[tuple[str, str]],
    reason: str,
    top_intent: str | None = None,
) -> bool:
    """Отправляет email оператору. Возвращает True если письмо ушло, False иначе."""
    if not settings.smtp_user or not settings.smtp_password:
        log.debug("Email-уведомление пропущено: SMTP_USER/SMTP_PASSWORD не заданы")
        return False
    try:
        msg = _build_message(user_id, history, reason, top_intent)
        await asyncio.to_thread(_send_sync, msg)
        log.info("Email-уведомление отправлено оператору (%s)", settings.notify_email)
        return True
    except Exception as exc:
        log.error("Не удалось отправить email оператору: %s", exc)
        return False
