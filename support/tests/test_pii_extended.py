"""Расширенный PII-фильтр: CVC, срок действия, пароли, паспорт, счёт, телефон.

Главное требование: секреты маскируются, а обычные вопросы НЕ срабатывают (иначе
каждый второй клиент уйдёт к оператору).
"""
import pytest

from app.pipeline.pii import scan_pii


@pytest.mark.parametrize("text, kind", [
    ("карта 4111 1111 1111 1111", "card"),
    ("cvc 123", "cvc"),
    ("CVV: 4567", "cvc"),
    ("код cvv 321 с обратной стороны", "cvc"),
    ("срок действия 12/27", "expiry"),
    ("valid thru 08/2029", "expiry"),
    ("пароль: qwerty2024", "password"),
    ("код из смс 123456", "password"),
    ("паспорт 4510 123456", "passport"),
    ("счёт 40817810099910004312", "account"),
    ("мой телефон +7 (999) 123-45-67", "phone"),
    ("звоните 89991234567", "phone"),
])
def test_secret_detected(text, kind):
    masked, kinds = scan_pii(text)
    assert kind in kinds, f"не нашли {kind} в {text!r} → {masked!r}"


@pytest.mark.parametrize("text, forbidden", [
    ("cvc 123", "123"),
    ("срок действия 12/27", "12/27"),
    ("пароль: qwerty2024", "qwerty2024"),
    ("паспорт 4510 123456", "123456"),
    ("счёт 40817810099910004312", "40817810099910004312"),
    ("мой телефон +7 (999) 123-45-67", "123-45-67"),
])
def test_secret_value_removed(text, forbidden):
    masked, _ = scan_pii(text)
    assert forbidden not in masked, masked


@pytest.mark.parametrize("text", [
    "во сколько вы открываетесь?",
    "сколько стоит капучино 310 рублей",
    "забыл пароль как восстановить",   # ключевое слово без значения
    "купил 3 кофе за 900",              # числа без контекста
    "заказ 1002 готов?",
    "акция до 12/05 действует?",        # дата без ключевого слова срока
    "хочу латте на 2 человек",
])
def test_normal_text_not_flagged(text):
    masked, kinds = scan_pii(text)
    assert kinds == [], f"ложное срабатывание на {text!r}: {kinds}"
    assert masked == text


def test_mixed_message_keeps_question_readable():
    masked, kinds = scan_pii("мой cvc 123, карта 4111111111111111, почему не списалось?")
    assert {"cvc", "card"} <= set(kinds)
    assert "почему не списалось?" in masked
