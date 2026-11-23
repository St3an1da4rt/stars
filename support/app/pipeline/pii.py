"""PII-фильтр: маскирование номеров карт (regex + алгоритм Луна)."""
import re

# Числа 13–19 цифр, возможно с пробелами/дефисами между цифрами
_CARD_RE = re.compile(r'(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)')


def _luhn_ok(raw: str) -> bool:
    digits = [int(c) for c in raw if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return total % 10 == 0


def mask_pii(text: str) -> tuple[str, bool]:
    """Маскирует номера карт, прошедшие Луна. Возвращает (замаскированный_текст, найдено_pii)."""
    found = False

    def _replace(m: re.Match) -> str:
        nonlocal found
        raw = m.group()
        if _luhn_ok(raw):
            found = True
            last4 = re.sub(r'\D', '', raw)[-4:]
            return f"**** {last4}"
        return raw

    return _CARD_RE.sub(_replace, text), found
