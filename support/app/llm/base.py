from abc import ABC, abstractmethod


class LLMBase(ABC):
    @abstractmethod
    async def complete(self, article: str, question: str) -> str | None:
        """RAG: ответ на вопрос по статье. None → эскалация."""
        ...
