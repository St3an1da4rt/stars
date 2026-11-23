"""Юнит-тесты PII-фильтра."""
import pytest

from app.pipeline.pii import _luhn_ok, mask_pii


# ---------- Luhn ----------

def test_luhn_valid_visa():
    assert _luhn_ok("4111111111111111")


def test_luhn_valid_mastercard():
    assert _luhn_ok("5500005555555559")


def test_luhn_invalid_random():
    assert not _luhn_ok("1234567890123456")


def test_luhn_too_short():
    assert not _luhn_ok("123456789012")  # 12 цифр — мало


def test_luhn_valid_with_spaces():
    assert _luhn_ok("4111 1111 1111 1111")


def test_luhn_valid_with_dashes():
    assert _luhn_ok("4111-1111-1111-1111")


# ---------- mask_pii ----------

def test_no_card_in_text():
    text = "Привет! Во сколько вы открываетесь?"
    masked, found = mask_pii(text)
    assert not found
    assert masked == text


def test_card_bare_replaced():
    text = "Мой номер карты 4111111111111111 для оплаты"
    masked, found = mask_pii(text)
    assert found
    assert "**** 1111" in masked
    assert "4111111111111111" not in masked


def test_card_with_spaces_replaced():
    text = "карта 4111 1111 1111 1111 пожалуйста"
    masked, found = mask_pii(text)
    assert found
    assert "1111" not in masked.replace("**** 1111", "")  # оригинал убран


def test_last_four_preserved():
    text = "4111111111111111"
    masked, _ = mask_pii(text)
    assert masked == "**** 1111"


def test_invalid_luhn_not_replaced():
    text = "мой номер 1234567890123456 не карта"
    masked, found = mask_pii(text)
    assert not found
    assert masked == text


def test_multiple_cards():
    text = "первая 4111111111111111 вторая 5500005555555559"
    masked, found = mask_pii(text)
    assert found
    assert "4111111111111111" not in masked
    assert "5500005555555559" not in masked
    assert masked.count("****") == 2
