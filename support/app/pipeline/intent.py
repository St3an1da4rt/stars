"""decide() — чистая функция, без зависимостей от БД."""


def decide(results: list[dict], threshold: float, min_margin: float = 0.03) -> str:
    """answer | clarify | no_match."""
    if not results or results[0]["score"] < threshold:
        return "no_match"
    if len(results) > 1 and results[0]["score"] - results[1]["score"] < min_margin:
        return "clarify"
    return "answer"
