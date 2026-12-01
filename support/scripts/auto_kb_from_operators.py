"""Автоматическое пополнение KB на основе ответов операторов.

Алгоритм:
  1. Забираем из БД пары: вопрос_пользователя (escalated) → ответ_оператора
     которые ещё не обработаны (нет в auto_kb_processed)
  2. Считаем эмбеддинги вопросов
  3. Жадная кластеризация: если косинусное сходство ≥ similarity, вопросы в одной группе
  4. Кластеры с size ≥ min_count → LLM сжимает ответы операторов → добавляем в KB и faq.yaml

Запуск:
    python -m scripts.auto_kb_from_operators
    python -m scripts.auto_kb_from_operators --min-count 3 --similarity 0.78 --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

import numpy as np
import psycopg
import yaml

# Чтобы скрипт нашёл пакет app независимо от cwd
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.config import settings
from app.kb import store
from app.kb.embedder import embed
from app.llm import get_llm

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger(__name__)

FAQ_PATH = Path(__file__).parent.parent / "data" / "faq.yaml"

# ─────────────────────────────────────────────────────────────
# Запрос: пары (вопрос пользователя, ответ оператора)
# ─────────────────────────────────────────────────────────────

_PAIRS_SQL = """
SELECT
    u.id   AS user_msg_id,
    u.text AS question,
    o.id   AS op_msg_id,
    o.text AS op_answer
FROM messages u
JOIN LATERAL (
    SELECT id, text FROM messages
    WHERE dialog_id = u.dialog_id
      AND role = 'operator'
      AND id > u.id
    ORDER BY id
    LIMIT 1
) o ON TRUE
WHERE u.role = 'user'
  AND u.escalated = TRUE
  AND u.id NOT IN (SELECT user_msg_id FROM auto_kb_processed)
ORDER BY u.id
"""


def fetch_pairs(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute(_PAIRS_SQL).fetchall()
    return [
        {"user_msg_id": r[0], "question": r[1], "op_msg_id": r[2], "op_answer": r[3]}
        for r in rows
    ]


# ─────────────────────────────────────────────────────────────
# Жадная кластеризация по косинусному сходству
# ─────────────────────────────────────────────────────────────

def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-10))


def cluster_pairs(pairs: list[dict], vectors: np.ndarray, threshold: float) -> list[list[int]]:
    """Возвращает список кластеров — каждый кластер это список индексов в `pairs`."""
    used = [False] * len(pairs)
    clusters: list[list[int]] = []
    for i in range(len(pairs)):
        if used[i]:
            continue
        cluster = [i]
        used[i] = True
        for j in range(i + 1, len(pairs)):
            if not used[j] and cosine_similarity(vectors[i], vectors[j]) >= threshold:
                cluster.append(j)
                used[j] = True
        clusters.append(cluster)
    return clusters


# ─────────────────────────────────────────────────────────────
# LLM: генерация FAQ-записи из кластера
# ─────────────────────────────────────────────────────────────

_SYSTEM = (
    "Ты помогаешь составлять базу знаний FAQ для службы поддержки кофейни Stars Coffee. "
    "Отвечай ТОЛЬКО валидным JSON без markdown-обёртки и пояснений."
)

_PROMPT_TMPL = """Вот похожие вопросы клиентов (одна тема):
{questions}

Вот ответы операторов на эти вопросы:
{answers}

Задача:
1. Придумай короткий уникальный slug на английском (snake_case, 2-4 слова), например: milk_alternatives, delivery_zones
2. Напиши универсальный ответ для FAQ (1-3 предложения, чётко и по делу, без «Здравствуйте»)
3. Перечисли 6-10 разных формулировок вопроса (разные стили, как пишут живые люди: коротко, с ошибками, вопросом и утверждением)

Ответь ТОЛЬКО в формате JSON (без ```json), пример:
{{
  "slug": "milk_alternatives",
  "answer": "В Stars Coffee доступны растительные альтернативы: овсяное, кокосовое, миндальное и соевое молоко.",
  "examples": ["есть ли овсяное молоко", "замена молока", "растительное молоко", ...]
}}"""


async def generate_faq_entry(llm, questions: list[str], answers: list[str]) -> dict | None:
    q_block = "\n".join(f"{i+1}. {q}" for i, q in enumerate(questions))
    a_block = "\n".join(f"{i+1}. {a}" for i, a in enumerate(answers))
    prompt = _PROMPT_TMPL.format(questions=q_block, answers=a_block)

    from groq import AsyncGroq
    client = AsyncGroq(api_key=settings.groq_api_key)
    try:
        resp = await client.chat.completions.create(
            model=settings.groq_model,
            messages=[
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": prompt},
            ],
            max_tokens=600,
            temperature=0.3,
        )
        raw = resp.choices[0].message.content.strip()
        return json.loads(raw)
    except Exception as exc:
        log.warning("LLM error: %s", exc)
        return None


# ─────────────────────────────────────────────────────────────
# Запись в KB и faq.yaml
# ─────────────────────────────────────────────────────────────

def append_to_yaml(entry: dict) -> None:
    """Дописывает новую запись в faq.yaml."""
    block = {
        "slug": entry["slug"],
        "type": "template",
        "answer": entry["answer"],
        "examples": entry["examples"],
    }
    with FAQ_PATH.open("a", encoding="utf-8") as f:
        f.write("\n# (auto-added by auto_kb_from_operators)\n")
        yaml.dump([block], f, allow_unicode=True, default_flow_style=False, sort_keys=False)
    log.info("  → записано в %s", FAQ_PATH.name)


def save_to_db(conn: psycopg.Connection, entry: dict) -> int:
    """Добавляет intent + examples в БД. Возвращает intent_id."""
    intent_id = store.upsert_intent(conn, entry["slug"], "template", entry["answer"])
    n = store.add_examples(conn, intent_id, entry["examples"], source="auto")
    log.info("  → %s: +%d формулировок в БД", entry["slug"], n)
    return intent_id


def mark_processed(conn: psycopg.Connection, user_msg_ids: list[int], slug: str | None) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO auto_kb_processed (user_msg_id, intent_slug) VALUES (%s, %s) "
            "ON CONFLICT DO NOTHING",
            [(mid, slug) for mid in user_msg_ids],
        )


# ─────────────────────────────────────────────────────────────
# Основная функция
# ─────────────────────────────────────────────────────────────

async def run(min_count: int, similarity: float, dry_run: bool) -> None:
    conn = psycopg.connect(settings.database_url, autocommit=True)

    # 1. Убедимся что таблица существует
    conn.execute("""
        CREATE TABLE IF NOT EXISTS auto_kb_processed (
            user_msg_id  BIGINT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
            intent_slug  TEXT,
            processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)

    # 2. Забрать необработанные пары
    pairs = fetch_pairs(conn)
    log.info("Необработанных пар вопрос→оператор: %d", len(pairs))
    if not pairs:
        log.info("Нечего обрабатывать.")
        conn.close()
        return

    # 3. Эмбеддинги вопросов
    questions_text = [p["question"] for p in pairs]
    vectors = np.array(embed(questions_text, is_query=True))

    # 4. Кластеризация
    clusters = cluster_pairs(pairs, vectors, similarity)
    log.info("Кластеров: %d, из них с size ≥ %d: %d",
             len(clusters),
             min_count,
             sum(1 for c in clusters if len(c) >= min_count))

    added = 0
    skipped = 0

    for cluster_indices in clusters:
        cluster_pairs_data = [pairs[i] for i in cluster_indices]

        if len(cluster_pairs_data) < min_count:
            # Помечаем как просмотренные но пропущенные (slug=None)
            if not dry_run:
                mark_processed(conn, [p["user_msg_id"] for p in cluster_pairs_data], None)
            skipped += len(cluster_pairs_data)
            continue

        q_texts = [p["question"] for p in cluster_pairs_data]
        a_texts = [p["op_answer"] for p in cluster_pairs_data]

        log.info("\nКластер (%d вопросов):", len(cluster_pairs_data))
        for q in q_texts[:3]:
            log.info("  • %s", q[:80])

        if dry_run:
            log.info("  [dry-run] пропускаем генерацию LLM")
            continue

        entry = await generate_faq_entry(None, q_texts, a_texts)
        if not entry or not entry.get("slug") or not entry.get("answer"):
            log.warning("  LLM не вернул корректный JSON — пропускаем кластер")
            mark_processed(conn, [p["user_msg_id"] for p in cluster_pairs_data], None)
            continue

        log.info("  slug: %s", entry["slug"])
        log.info("  answer: %s", entry["answer"][:100])

        # Проверяем что такого slug ещё нет
        existing = store.intent_id_by_slug(conn, entry["slug"])
        if existing:
            # Добавляем только новые формулировки к существующему intent
            n = store.add_examples(conn, existing, q_texts + entry.get("examples", []), source="auto")
            log.info("  → slug уже есть, добавлено %d новых формулировок", n)
        else:
            save_to_db(conn, entry)
            append_to_yaml(entry)

        mark_processed(conn, [p["user_msg_id"] for p in cluster_pairs_data], entry["slug"])
        added += 1

    log.info("\nГотово: добавлено %d новых intent, пропущено %d маленьких кластеров", added, skipped)
    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Автопополнение KB из ответов операторов")
    parser.add_argument("--min-count", type=int, default=3,
                        help="Минимум вопросов в кластере чтобы добавить в KB (по умолч. 3)")
    parser.add_argument("--similarity", type=float, default=0.80,
                        help="Порог косинусного сходства для кластеризации (по умолч. 0.80)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Показать кластеры без записи в БД и faq.yaml")
    args = parser.parse_args()

    asyncio.run(run(args.min_count, args.similarity, args.dry_run))


if __name__ == "__main__":
    main()
