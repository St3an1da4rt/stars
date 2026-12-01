from .base import LLMBase


class StubLLM(LLMBase):
    """Без внешней модели: отдаёт статью целиком (она уже написана и проверена человеком)."""

    async def complete(self, article: str, question: str) -> str | None:
        text = article.strip()
        return text or None
