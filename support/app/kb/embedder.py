"""Модель эмбеддингов. Одна и та же модель ОБЯЗАНА считать и базу, и запросы."""
import os
from functools import lru_cache

from sentence_transformers import SentenceTransformer

# После дообучения поменяй на путь к своей модели, например models/coffee-e5-v2
MODEL_PATH = os.getenv("EMBED_MODEL", "intfloat/multilingual-e5-small")
MODEL_VERSION = os.getenv("EMBED_MODEL_VERSION", "e5-small-base")


@lru_cache(maxsize=1)
def get_model() -> SentenceTransformer:
    return SentenceTransformer(MODEL_PATH)


def prep_query(text: str) -> str:
    return f"query: {text.strip()}"


def prep_passage(text: str) -> str:
    # Хранимые FAQ-примеры — документы, кодируются как passage
    return f"passage: {text.strip()}"


def embed(texts: list[str], model: SentenceTransformer | None = None, is_query: bool = False):
    model = model or get_model()
    prep = prep_query if is_query else prep_passage
    return model.encode([prep(t) for t in texts], normalize_embeddings=True, batch_size=64)
