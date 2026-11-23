"""Юнит-тесты правил эскалации."""
import pytest

from app.pipeline.rules import wants_operator


@pytest.mark.parametrize("text", [
    "мне нужен оператор",
    "соедините с оператором",
    "хочу живого человека",
    "позовите менеджера",
    "хочу поговорить с человеком",
    "есть живой человек?",
    "менеджер пожалуйста",
    "мне нужен реальный человек",
    "ОПЕРАТОР!",
])
def test_wants_operator_positive(text):
    assert wants_operator(text), f"Должно сработать: {text!r}"


@pytest.mark.parametrize("text", [
    "где мой заказ",
    "во сколько вы открываетесь",
    "сколько у меня бонусов",
    "не начислились баллы за покупку",
    "можно оплатить бонусами?",
    "когда будет готов кофе",
])
def test_wants_operator_negative(text):
    assert not wants_operator(text), f"Не должно сработать: {text!r}"
