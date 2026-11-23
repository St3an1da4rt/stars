from .base import LLMBase
from .stub import StubLLM
from .groq_llm import GroqLLM

__all__ = ["LLMBase", "StubLLM", "GroqLLM", "get_llm"]


def get_llm(provider: str, **kwargs) -> LLMBase:
    if provider == "groq":
        return GroqLLM(kwargs.get("model", "llama-3.1-8b-instant"), api_key=kwargs.get("api_key", ""))
    return StubLLM()
