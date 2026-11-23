"""Тесты функции decide() и PII/rules вместе в сценариях пайплайна."""
import pytest

from app.pipeline.intent import decide
from app.pipeline.pii import mask_pii
from app.pipeline.rules import wants_operator


# ---------- decide ----------

def test_decide_empty_no_match():
    assert decide([], threshold=0.80) == "no_match"


def test_decide_below_threshold():
    assert decide([{"score": 0.70}], threshold=0.80) == "no_match"


def test_decide_single_above_threshold():
    assert decide([{"score": 0.90}], threshold=0.80) == "answer"


def test_decide_clear_winner():
    results = [{"score": 0.95}, {"score": 0.70}]
    assert decide(results, threshold=0.80) == "answer"


def test_decide_tie_gives_clarify():
    # разница < 0.03
    results = [{"score": 0.92}, {"score": 0.91}]
    assert decide(results, threshold=0.80) == "clarify"


def test_decide_margin_exactly_on_boundary():
    # разница ровно 0.03 — не clarify
    results = [{"score": 0.93}, {"score": 0.90}]
    assert decide(results, threshold=0.80) == "answer"


# ---------- сценарии ----------

def test_pii_then_no_operator_check():
    """После PII оператора не запрашиваем (эскалация и так идёт)."""
    text = "Оплатите с карты 4111111111111111"
    masked, pii = mask_pii(text)
    assert pii
    # После маскировки номер карты убран — правило оператора не задейcтвовано
    assert not wants_operator(masked)


def test_operator_text_not_pii():
    text = "хочу живого человека пожалуйста"
    _, pii = mask_pii(text)
    assert not pii
    assert wants_operator(text)


def test_normal_question_no_flags():
    text = "во сколько открываетесь?"
    _, pii = mask_pii(text)
    assert not pii
    assert not wants_operator(text)
