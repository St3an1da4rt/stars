from abc import ABC, abstractmethod


class LLMUnavailable(Exception):
    """LLM недоступна (сеть, ключ, лимиты). Вызывающий код должен откатиться на текст статьи."""


class LLMBase(ABC):
    @abstractmethod
    async def complete(self, article: str, question: str) -> str | None:
        """RAG: ответ на вопрос ТОЛЬКО по статье.

        Возвращает текст ответа, либо None — если в статье ответа нет (→ эскалация).
        Бросает LLMUnavailable, если модель не ответила.
        """
        ...
