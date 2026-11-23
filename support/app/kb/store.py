"""Работа с векторной базой: добавить намерение, добавить формулировки, найти похожее."""
import psycopg
from pgvector.psycopg import register_vector

from app.config import settings
from .embedder import MODEL_VERSION, embed

DSN = settings.database_url


def connect() -> psycopg.Connection:
    conn = psycopg.connect(DSN, autocommit=True)
    register_vector(conn)
    return conn


def upsert_intent(conn, slug: str, answer_type: str, answer: str | None) -> int:
    row = conn.execute(
        """
        INSERT INTO intents (slug, answer_type, answer) VALUES (%s, %s, %s)
        ON CONFLICT (slug) DO UPDATE
            SET answer_type = EXCLUDED.answer_type, answer = EXCLUDED.answer, is_active = TRUE
        RETURNING id
        """,
        (slug, answer_type, answer),
    ).fetchone()
    return row[0]


def intent_id_by_slug(conn, slug: str) -> int | None:
    row = conn.execute("SELECT id FROM intents WHERE slug = %s", (slug,)).fetchone()
    return row[0] if row else None


def add_examples(conn, intent_id: int, texts: list[str], source: str = "manual") -> int:
    """Считает векторы и сохраняет формулировки. Дубликаты пропускаются."""
    texts = list(dict.fromkeys(t.strip() for t in texts if t and t.strip()))
    if not texts:
        return 0
    vectors = embed(texts)
    added = 0
    with conn.cursor() as cur:
        for text, vec in zip(texts, vectors):
            cur.execute(
                """
                INSERT INTO intent_examples (intent_id, text, embedding, model_version, source)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (intent_id, text) DO NOTHING
                """,
                (intent_id, text, vec, MODEL_VERSION, source),
            )
            added += cur.rowcount
    return added


def search(conn, query: str, k: int = 3) -> list[dict]:
    """Топ-k намерений по косинусному сходству (лучший пример на каждое намерение)."""
    vec = embed([query], is_query=True)[0]
    rows = conn.execute(
        """
        SELECT i.id, i.slug, i.answer_type, i.answer, e.text,
               1 - (e.embedding <=> %s) AS score
        FROM intent_examples e
        JOIN intents i ON i.id = e.intent_id
        WHERE i.is_active
        ORDER BY e.embedding <=> %s
        LIMIT %s
        """,
        (vec, vec, k * 5),
    ).fetchall()

    best: dict[int, dict] = {}
    for intent_id, slug, atype, answer, text, score in rows:
        if intent_id not in best:
            best[intent_id] = {
                "intent_id": intent_id, "slug": slug, "answer_type": atype,
                "answer": answer, "matched_example": text, "score": float(score),
            }
    return list(best.values())[:k]


from app.pipeline.intent import decide  # noqa: F401, E402  re-export для совместимости
