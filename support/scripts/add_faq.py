"""Добавление частых вопросов в векторную базу.

Из YAML (новые намерения и формулировки):
    python -m scripts.add_faq --yaml data/faq.yaml

Из размеченного CSV после mine_escalations.py (колонки text, intent_slug):
    python -m scripts.add_faq --review data/review_2026-11-29.csv
"""
import argparse
import csv

import yaml

from app.kb.store import (
    add_examples, connect, intent_id_by_slug, reembed_all, upsert_intent,
)


def load_yaml(conn, path: str) -> None:
    with open(path, encoding="utf-8") as f:
        items = yaml.safe_load(f) or []
    for item in items:
        intent_id = upsert_intent(conn, item["slug"], item["type"], item.get("answer"))
        n = add_examples(conn, intent_id, item.get("examples", []), source="manual")
        print(f"{item['slug']:<25} +{n} формулировок")


def load_review(conn, path: str) -> None:
    by_slug: dict[str, list[str]] = {}
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            slug = (row.get("intent_slug") or "").strip()
            if slug and slug != "-":  # "-" = не про базу, пропустить
                by_slug.setdefault(slug, []).append(row["text"])

    for slug, texts in by_slug.items():
        intent_id = intent_id_by_slug(conn, slug)
        if intent_id is None:
            print(f"!! намерения '{slug}' нет — сначала добавь его в faq.yaml")
            continue
        n = add_examples(conn, intent_id, texts, source="review")
        print(f"{slug:<25} +{n} формулировок из разбора")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--yaml")
    p.add_argument("--review")
    p.add_argument("--reembed", action="store_true",
                   help="пересчитать все векторы (после смены модели или префикса)")
    args = p.parse_args()
    with connect() as conn:
        if args.reembed:
            print(f"пересчитано векторов: {reembed_all(conn)}")
        if args.yaml:
            load_yaml(conn, args.yaml)
        if args.review:
            load_review(conn, args.review)
