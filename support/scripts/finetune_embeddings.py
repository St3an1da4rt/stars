"""Дообучение модели эмбеддингов на вопросах именно твоей кофейни.

    python -m scripts.finetune_embeddings --out models/coffee-e5-v2
    python -m scripts.finetune_embeddings --out models/coffee-e5-v2 --apply

Что происходит:
1. Собираем пары (запрос клиента, формулировка того же намерения):
   - формулировки из базы между собой;
   - реальные запросы, на которые бот ответил и клиент НЕ нажал "не помогло".
2. 15% реальных запросов откладываем для проверки + берём эскалации no_match
   как примеры "вопросов не из базы".
3. Обучаем (MultipleNegativesRankingLoss: похожие пары тянутся, остальные в батче
   отталкиваются).
4. Сравниваем старую и новую модель на отложенных данных и подбираем порог.
5. С --apply пересчитываем векторы всей базы новой моделью (только если стало лучше).
   После этого поставь EMBED_MODEL=<out> и перезапусти API.
"""
import argparse
import random
from collections import defaultdict

import numpy as np
from datasets import Dataset
from sentence_transformers import (
    SentenceTransformer,
    SentenceTransformerTrainer,
    SentenceTransformerTrainingArguments,
    losses,
)
from sentence_transformers.training_args import BatchSamplers

from app.kb.embedder import MODEL_PATH, embed, prep
from app.kb.store import connect

WRONG_ANSWER_COST = 3.0  # неверный ответ бота хуже, чем лишняя передача оператору


def load_data(conn):
    examples = defaultdict(list)  # intent_id -> [тексты из базы]
    for intent_id, text in conn.execute("SELECT intent_id, text FROM intent_examples"):
        examples[intent_id].append(text)

    good_logs = conn.execute(
        """
        SELECT m.text, m.matched_intent_id
        FROM messages m
        JOIN messages b ON b.dialog_id = m.dialog_id AND b.role = 'bot' AND b.id > m.id
        LEFT JOIN feedback f ON f.message_id = b.id
        WHERE m.role = 'user' AND m.matched_intent_id IS NOT NULL
          AND NOT m.escalated AND COALESCE(f.helpful, TRUE)
        """
    ).fetchall()

    negatives = [r[0] for r in conn.execute(
        "SELECT text FROM messages WHERE role='user' AND escalation_reason='no_match' LIMIT 2000"
    )]
    return examples, good_logs, negatives


def build_pairs(examples, train_logs):
    pairs = []
    for texts in examples.values():
        for i, a in enumerate(texts):
            for b in texts[i + 1:]:
                pairs.append((a, b))
    for text, intent_id in train_logs:
        if examples.get(intent_id):
            pairs.append((text, random.choice(examples[intent_id])))
    random.shuffle(pairs)
    return Dataset.from_dict({
        "anchor": [prep(a) for a, _ in pairs],
        "positive": [prep(b) for _, b in pairs],
    })


def evaluate(model, examples, holdout, negatives):
    """Точность top-1 и лучший порог по метрике: верные − 3×неверные."""
    ex_texts, ex_intents = [], []
    for intent_id, texts in examples.items():
        ex_texts += texts
        ex_intents += [intent_id] * len(texts)
    # Спека: префикс "query: " с обеих сторон (и примеры базы, и запросы клиента)
    base = embed(ex_texts, model, is_query=True)

    queries = [t for t, _ in holdout] + negatives
    truth = [i for _, i in holdout] + [None] * len(negatives)
    sims = embed(queries, model, is_query=True) @ base.T
    best_idx = sims.argmax(axis=1)
    pred = [ex_intents[j] for j in best_idx]
    score = sims.max(axis=1)

    acc = np.mean([p == t for p, t in zip(pred[:len(holdout)], truth[:len(holdout)])]) if holdout else 0
    best = (0.0, -1e9)
    for th in np.arange(0.70, 0.96, 0.01):
        right = sum(1 for p, t, s in zip(pred, truth, score) if s >= th and p == t)
        wrong = sum(1 for p, t, s in zip(pred, truth, score) if s >= th and p != t)
        value = right - WRONG_ANSWER_COST * wrong
        if value > best[1]:
            best = (round(float(th), 2), value)
    return float(acc), best[0], best[1]


def reembed_all(conn, model, version: str):
    rows = conn.execute("SELECT id, text FROM intent_examples").fetchall()
    vecs = embed([t for _, t in rows], model, is_query=True)
    with conn.cursor() as cur:
        for (row_id, _), v in zip(rows, vecs):
            cur.execute(
                "UPDATE intent_examples SET embedding=%s, model_version=%s WHERE id=%s",
                (v, version, row_id),
            )
    print(f"Пересчитано {len(rows)} векторов моделью {version}")


def main(out: str, epochs: int, apply: bool):
    random.seed(42)
    with connect() as conn:
        examples, logs, negatives = load_data(conn)
        random.shuffle(logs)
        cut = int(len(logs) * 0.15)
        holdout, train_logs = logs[:cut], logs[cut:]
        print(f"намерений: {len(examples)}, логов: {len(logs)}, негативов: {len(negatives)}")

        old = SentenceTransformer(MODEL_PATH)
        old_acc, old_th, old_val = evaluate(old, examples, holdout, negatives)
        print(f"ДО:    acc@1={old_acc:.3f}  лучший порог={old_th}  ценность={old_val}")

        model = SentenceTransformer(MODEL_PATH)
        args = SentenceTransformerTrainingArguments(
            output_dir=out + "-tmp",
            num_train_epochs=epochs,
            per_device_train_batch_size=32,
            learning_rate=2e-5,
            warmup_ratio=0.1,
            batch_sampler=BatchSamplers.NO_DUPLICATES,
            save_strategy="no",
            report_to="none",
        )
        SentenceTransformerTrainer(
            model=model, args=args,
            train_dataset=build_pairs(examples, train_logs),
            loss=losses.MultipleNegativesRankingLoss(model),
        ).train()
        model.save(out)

        new_acc, new_th, new_val = evaluate(model, examples, holdout, negatives)
        print(f"ПОСЛЕ: acc@1={new_acc:.3f}  лучший порог={new_th}  ценность={new_val}")

        if new_val <= old_val:
            print("Новая модель не лучше — оставляем старую.")
            return
        print(f"Модель сохранена в {out}. Новый порог: SIMILARITY_THRESHOLD={new_th}")
        if apply:
            reembed_all(conn, model, version=out)
            print(f"Теперь поставь EMBED_MODEL={out} EMBED_MODEL_VERSION={out} и перезапусти API")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--epochs", type=int, default=2)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    main(a.out, a.epochs, a.apply)
