from .base import LLMBase
from .stub import StubLLM
from .yandex import YandexGPT
from .groq_llm import GroqLLM

__all__ = ["LLMBase", "StubLLM", "YandexGPT", "GroqLLM", "get_llm"]


def get_llm(provider: str, **kwargs) -> LLMBase:
    if provider == "yandex":
        return YandexGPT(kwargs.get("api_key", ""), kwargs.get("folder_id", ""))
    if provider == "groq":
        return GroqLLM(kwargs.get("model", "llama-3.1-8b-instant"), api_key=kwargs.get("api_key", ""))
    return StubLLM()
