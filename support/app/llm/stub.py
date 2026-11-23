from .base import LLMBase


class StubLLM(LLMBase):
    """Детерминированная заглушка для тестов."""

    async def complete(self, article: str, question: str) -> str | None:
        snippet = article.strip()[:200]
        return snippet if snippet else None
