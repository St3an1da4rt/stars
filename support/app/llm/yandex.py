"""Адаптер YandexGPT Lite через Foundation Models API."""
import httpx

from .base import LLMBase

_RAG_SYSTEM = (
    "Ты — помощник кофейни. Отвечай ТОЛЬКО на основе предоставленной статьи. "
    "Если статья не содержит ответа на вопрос, ответь одним словом: «Не знаю»."
)

_GENERAL_SYSTEM = (
    "Ты — вежливый помощник кофейни «Кофе Старт». Отвечай кратко и по делу, "
    "на том же языке, на котором пишет клиент. "
    "Если вопрос совсем не по теме кофейни — вежливо скажи об этом. "
    "Не выдумывай конкретные факты (адрес, цены), которых не знаешь."
)


class YandexGPT(LLMBase):
    def __init__(self, api_key: str, folder_id: str) -> None:
        self._key = api_key
        self._folder = folder_id

    async def _call(self, messages: list[dict], temperature: float = 0.3, max_tokens: int = 500) -> str:
        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(
                "https://llm.api.cloud.yandex.net/foundationModels/v1/completion",
                headers={"Authorization": f"Api-Key {self._key}"},
                json={
                    "modelUri": f"gpt://{self._folder}/yandexgpt-lite",
                    "completionOptions": {"temperature": temperature, "maxTokens": max_tokens},
                    "messages": messages,
                },
            )
            r.raise_for_status()
            return r.json()["result"]["alternatives"][0]["message"]["text"].strip()

    async def complete(self, article: str, question: str) -> str | None:
        """RAG: ответ строго по статье. None → эскалация."""
        text = await self._call([
            {"role": "system", "text": f"{_RAG_SYSTEM}\n\nСтатья:\n{article}"},
            {"role": "user", "text": question},
        ])
        return None if "не знаю" in text.lower() else text

    async def answer(self, question: str, context: str | None = None) -> str:
        """Свободный ответ как бот кофейни — для вопросов вне базы знаний."""
        user_msg = question
        if context:
            user_msg = f"Справочная информация:\n{context}\n\nВопрос клиента: {question}"
        return await self._call([
            {"role": "system", "text": _GENERAL_SYSTEM},
            {"role": "user", "text": user_msg},
        ], temperature=0.5)
