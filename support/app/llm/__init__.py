from .base import LLMBase, LLMUnavailable
from .groq_llm import GroqLLM
from .stub import StubLLM

__all__ = ["LLMBase", "LLMUnavailable", "StubLLM", "GroqLLM", "get_llm"]


def get_llm(provider: str, api_key: str = "", model: str = "") -> LLMBase:
    """Без ключа — заглушка, чтобы не слать запросы, которые заведомо упадут."""
    if provider == "groq" and api_key:
        return GroqLLM(model, api_key=api_key)
    return StubLLM()
