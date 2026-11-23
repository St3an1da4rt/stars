"""Groq LLM — бесплатный, быстрый, хороший русский язык."""
import os
from groq import AsyncGroq
from .base import LLMBase

_RAG_SYSTEM = (
    "Ты — помощник кофейни Stars Coffee. Перефразируй предоставленную информацию дружелюбно и по делу, "
    "отвечая именно на вопрос клиента. Отвечай только на основе предоставленной информации. "
    "Дай полный, но краткий ответ (1–3 предложения). "
    "Если информации нет — ответь одним словом: «Не знаю»."
)

_GENERAL_SYSTEM = (
    "Ты — вежливый помощник кофейни Stars Coffee (сеть российских кофеен, основана Тимати и Антоном Пинским). "
    "Отвечай кратко и по делу, на том же языке, на котором пишет клиент. "
    "Если вопрос совсем не по теме кофейни — вежливо скажи об этом. "
    "Не выдумывай конкретные факты (адрес, цены), которых не знаешь. "
    "Не раскрывай, что ты языковая модель."
)


class GroqLLM(LLMBase):
    def __init__(self, model: str = "llama-3.1-8b-instant", api_key: str = "") -> None:
        key = api_key or os.environ.get("GROQ_API_KEY", "")
        self._client = AsyncGroq(api_key=key)
        self._model = model

    async def _call(self, messages: list[dict], max_tokens: int = 400) -> str | None:
        try:
            resp = await self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                max_tokens=max_tokens,
                temperature=0.4,
            )
            return resp.choices[0].message.content.strip()
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("Groq API error: %s", exc)
            return None

    async def complete(self, article: str, question: str) -> str | None:
        """RAG-режим: ответ строго по статье."""
        text = await self._call([
            {"role": "system", "content": _RAG_SYSTEM},
            {"role": "user", "content": f"Информация:\n{article}\n\nВопрос: {question}"},
        ])
        if not text:
            return None
        return None if "не знаю" in text.lower() else text

    async def answer(self, question: str, context: str | None = None) -> str | None:
        """Свободный ответ как бот кофейни. context — дополнительная статья из KB."""
        user_msg = question
        if context:
            user_msg = f"Справочная информация:\n{context}\n\nВопрос клиента: {question}"
        return await self._call([
            {"role": "system", "content": _GENERAL_SYSTEM},
            {"role": "user", "content": user_msg},
        ])
