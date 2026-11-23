"""Находит частые вопросы, которые бот не смог закрыть, и группирует их.

    python -m scripts.mine_escalations --days 7 --out data/review.csv

На выходе CSV: похожие запросы сгруппированы в кластеры, самые большие кластеры
сверху — это кандидаты в новые FAQ. Ты заполняешь колонку intent_slug
(существующее или новое намерение, "-" если мусор) и загружаешь через add_faq.py.
"""
import argparse
import csv

from sklearn.cluster import AgglomerativeClustering

from app.kb.embedder import embed
from app.kb.store import connect, search

QUERY = """
SELECT m.text,
       (SELECT o.text FROM messages o
         WHERE o.dialog_id = m.dialog_id AND o.role = 'operator' AND o.id > m.id
         ORDER BY o.id LIMIT 1) AS operator_answer
FROM messages m
WHERE m.role = 'user'
  AND m.escalated
  AND m.escalation_reason = 'no_match'          -- pii и просьбы оператора не нужны
  AND m.created_at > now() - make_interval(days => %s)
  AND NOT EXISTS (SELECT 1 FROM intent_examples e WHERE e.text = m.text)
"""


def main(days: int, out: str, distance: float) -> None:
    with connect() as conn:
        rows = conn.execute(QUERY, (days,)).fetchall()
        if len(rows) < 2:
            print("Мало эскалаций для анализа")
            return
        texts = [r[0] for r in rows]
        vecs = embed(texts)

        # distance 0.2 ≈ сходство 0.8 внутри кластера. Больше = крупнее кластеры.
        labels = AgglomerativeClustering(
            n_clusters=None, metric="cosine", linkage="average", distance_threshold=distance
        ).fit_predict(vecs)

        sizes: dict[int, int] = {}
        for lb in labels:
            sizes[lb] = sizes.get(lb, 0) + 1

        records = []
        for (text, op_answer), lb in zip(rows, labels):
            top = search(conn, text, k=1)
            records.append({
                "cluster": int(lb),
                "cluster_size": sizes[lb],
                "text": text,
                "nearest_intent": top[0]["slug"] if top else "",
                "nearest_score": round(top[0]["score"], 3) if top else "",
                "operator_answer": op_answer or "",
                "intent_slug": "",  # <- заполняешь ты
            })

    records.sort(key=lambda r: (-r["cluster_size"], r["cluster"]))
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0].keys()))
        w.writeheader()
        w.writerows(records)
    print(f"{len(records)} запросов, {len(sizes)} кластеров -> {out}")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--out", default="data/review.csv")
    p.add_argument("--distance", type=float, default=0.2)
    a = p.parse_args()
    main(a.days, a.out, a.distance)
