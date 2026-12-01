"""Groq LLM — RAG-режим: перефразирует статью из faq.yaml. Свободной генерации нет."""
import logging

from groq import AsyncGroq

from .base import LLMBase, LLMUnavailable

log = logging.getLogger(__name__)

_RAG_SYSTEM = (
    "Ты — помощник кофейни Stars Coffee. Перефразируй предоставленную информацию дружелюбно и по делу, "
    "отвечая именно на вопрос клиента. Отвечай только на основе предоставленной информации. "
    "Дай полный, но краткий ответ (1–3 предложения). "
    "Если в информации нет ответа на вопрос — ответь одним словом: «Не знаю»."
)


class GroqLLM(LLMBase):
    def __init__(self, model: str, api_key: str) -> None:
        self._client = AsyncGroq(api_key=api_key)
        self._model = model

    async def complete(self, article: str, question: str) -> str | None:
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": _RAG_SYSTEM},
                    {"role": "user", "content": f"Информация:\n{article}\n\nВопрос: {question}"},
                ],
                max_tokens=400,
                temperature=0.2,
            )
        except Exception as exc:
            log.warning("Groq API error: %s", exc)
            raise LLMUnavailable(str(exc)) from exc
        text = (resp.choices[0].message.content or "").strip()
        if not text or "не знаю" in text.lower():
            return None
        return text
