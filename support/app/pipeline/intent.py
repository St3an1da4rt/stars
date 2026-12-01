"""decide() — чистая функция, без зависимостей от БД."""

# Порог для совпадений по тексту ответа (ниже чем по примерам,
# т.к. вопрос и текст статьи семантически дальше друг от друга)
_CONTENT_THRESHOLD = 0.68


def decide(results: list[dict], threshold: float, min_margin: float = 0.03) -> str:
    """answer | clarify | no_match.

    Если лучшее совпадение найдено по тексту ответа (source='content'),
    применяется пониженный порог _CONTENT_THRESHOLD.
    """
    if not results:
        return "no_match"

    top = results[0]
    effective = _CONTENT_THRESHOLD if top.get("source") == "content" else threshold

    if top["score"] < effective:
        return "no_match"

    if len(results) > 1 and top["score"] - results[1]["score"] < min_margin:
        return "clarify"

    return "answer"
