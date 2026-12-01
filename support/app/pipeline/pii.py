"""PII-фильтр: секретные данные маскируются ДО сохранения, логов, эмбеддингов и LLM.

Что ловим:
  • номера карт (13–19 цифр, проверка Луна)           → **** 1234
  • номер счёта (20 цифр)                              → **** 1234
  • CVC / CVV / CSC рядом с ключевым словом           → ***
  • срок действия карты рядом с ключевым словом        → **/**
  • пароль / PIN / код из SMS (значение с цифрами)    → ***
  • серия и номер паспорта рядом с ключевым словом     → ***
  • телефон (+7 / 8 …)                                 → +7 *** ***-**-34
"""
import re

# Числа 13–19 цифр, возможно с пробелами/дефисами между цифрами
_CARD_RE = re.compile(r'(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)')
_ACCOUNT_RE = re.compile(r'(?<!\d)\d{20}(?!\d)')
_PHONE_RE = re.compile(r'(?<!\d)(?:\+7|8|7)[\s\-(]*\d{3}[\s\-)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)')

_CVC_RE = re.compile(
    r'(?i)\b(cvc2?|cvv2?|csc|cvn|cvc/cvv|код\s+(?:cvv|cvc|с\s+обратной\s+стороны))\b'
    r'(?P<sep>[^\d\n]{0,20}?)(?P<val>\d{3,4})(?!\d)'
)
_EXPIRY_RE = re.compile(
    r'(?i)\b(срок(?:\s+действия)?|годен\s+до|действ\w*\s+до|exp(?:iry|iration)?(?:\s+date)?|valid\s*thru)\b'
    r'[^\d\n]{0,20}?(0[1-9]|1[0-2])\s*[/.\-]\s*(\d{2}|\d{4})(?!\d)'
)
_SECRET_RE = re.compile(
    r'(?i)\b(пароль|password|pin|пин-?код|смс-?код|код\s+из\s+смс|код\s+подтверждения)\b'
    r'\s*[:=\-–]?\s*(?=\S*\d)(?P<val>\S+)'
)
_PASSPORT_RE = re.compile(
    r'(?i)\b(паспорт\w*|серия\s+и\s+номер)\b[^\d\n]{0,20}?(?P<val>\d[\d ]{7,}\d)'
)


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


def _last4(raw: str) -> str:
    return re.sub(r'\D', '', raw)[-4:]


def scan_pii(text: str) -> tuple[str, list[str]]:
    """Маскирует все найденные секреты. Возвращает (текст, список_типов_найденного)."""
    kinds: list[str] = []

    def card(m: re.Match) -> str:
        raw = m.group()
        if _luhn_ok(raw):
            kinds.append("card")
            return f"**** {_last4(raw)}"
        return raw

    text = _CARD_RE.sub(card, text)

    def account(m: re.Match) -> str:
        kinds.append("account")
        return f"**** {m.group()[-4:]}"

    text = _ACCOUNT_RE.sub(account, text)

    def keep_prefix_mask_value(kind: str, group: str):
        def _repl(m: re.Match) -> str:
            kinds.append(kind)
            return m.group(0).replace(m.group(group), "***")
        return _repl

    text = _PASSPORT_RE.sub(keep_prefix_mask_value("passport", "val"), text)
    text = _CVC_RE.sub(keep_prefix_mask_value("cvc", "val"), text)

    def expiry(m: re.Match) -> str:
        kinds.append("expiry")
        return m.group(1) + " **/**"

    text = _EXPIRY_RE.sub(expiry, text)
    text = _SECRET_RE.sub(keep_prefix_mask_value("password", "val"), text)

    def phone(m: re.Match) -> str:
        kinds.append("phone")
        digits = re.sub(r'\D', '', m.group())
        return f"+7 *** ***-**-{digits[-2:]}"

    text = _PHONE_RE.sub(phone, text)
    return text, kinds


def mask_pii(text: str) -> tuple[str, bool]:
    """Совместимый интерфейс: (замаскированный_текст, найдено_ли_что_то)."""
    masked, kinds = scan_pii(text)
    return masked, bool(kinds)
