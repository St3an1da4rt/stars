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
    intent_id = row[0]

    # Индексируем текст ответа чтобы находить по содержанию (не только по примерам)
    if answer and answer_type in ("template", "llm"):
        _index_answer_content(conn, intent_id, answer)

    return intent_id


def _index_answer_content(conn, intent_id: int, answer_text: str) -> None:
    """Пересчитывает эмбеддинг текста ответа (source='content').

    Старые content-векторы удаляются: иначе после правки статьи в faq.yaml
    в базе остаётся устаревший текст, по которому продолжают отвечать.
    """
    conn.execute(
        "DELETE FROM intent_examples WHERE intent_id = %s AND source = 'content'", (intent_id,)
    )
    text = answer_text.strip()[:1200]
    if len(text) < 20:
        return
    vec = embed([text], is_query=True)[0]  # спека: префикс "query: " с обеих сторон
    conn.execute(
        """
        INSERT INTO intent_examples (intent_id, text, embedding, model_version, source)
        VALUES (%s, %s, %s, %s, 'content')
        ON CONFLICT (intent_id, text) DO NOTHING
        """,
        (intent_id, text, vec, MODEL_VERSION),
    )


def reembed_all(conn) -> int:
    """Пересчитывает ВСЕ векторы базы текущей моделью и префиксом "query: ".

    Нужен после смены префикса: старые векторы примеров посчитаны с "passage: ",
    из-за чего точные совпадения набирали меньше 1.0 и уходили в уточнение.
    """
    rows = conn.execute("SELECT id, text FROM intent_examples").fetchall()
    if not rows:
        return 0
    vectors = embed([t for _, t in rows], is_query=True)
    with conn.cursor() as cur:
        for (row_id, _), vec in zip(rows, vectors):
            cur.execute(
                "UPDATE intent_examples SET embedding = %s, model_version = %s WHERE id = %s",
                (vec, MODEL_VERSION, row_id),
            )
    return len(rows)


def intent_id_by_slug(conn, slug: str) -> int | None:
    row = conn.execute("SELECT id FROM intents WHERE slug = %s", (slug,)).fetchone()
    return row[0] if row else None


def add_examples(conn, intent_id: int, texts: list[str], source: str = "manual") -> int:
    """Считает векторы и сохраняет формулировки. Дубликаты пропускаются."""
    texts = list(dict.fromkeys(t.strip() for t in texts if t and t.strip()))
    if not texts:
        return 0
    vectors = embed(texts, is_query=True)  # те же префиксы, что у запроса клиента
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
    """Топ-k намерений по косинусному сходству.

    Ищет как по примерам вопросов, так и по тексту ответов (source='content').
    Для каждого намерения берётся лучшее совпадение (любого типа).
    """
    vec = embed([query], is_query=True)[0]
    rows = conn.execute(
        """
        SELECT i.id, i.slug, i.answer_type, i.answer, e.text, e.source,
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
    for intent_id, slug, atype, answer, text, source, score in rows:
        if intent_id not in best:
            best[intent_id] = {
                "intent_id": intent_id, "slug": slug, "answer_type": atype,
                "answer": answer, "matched_example": text,
                "source": source,          # 'manual' | 'review' | 'auto' | 'content'
                "score": float(score),
            }
    return list(best.values())[:k]


from app.pipeline.intent import decide  # noqa: F401, E402  re-export для совместимости
