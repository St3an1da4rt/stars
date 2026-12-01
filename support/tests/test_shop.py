"""Прототип магазина: вход, регистрация, бонусы и правила заказа (без БД)."""
import pytest

from app.shop.service import DEMO_SMS_CODE, Shop, ShopError, normalize_phone


@pytest.fixture
def shop():
    return Shop()


def test_normalize_phone_variants():
    assert normalize_phone("8 (999) 123-45-67") == "+79991234567"
    assert normalize_phone("+7 999 123 45 67") == "+79991234567"
    assert normalize_phone("9991234567") == "+79991234567"


def test_normalize_phone_rejects_garbage():
    with pytest.raises(ShopError):
        normalize_phone("123")


def test_password_login_seed_account(shop):
    user = shop.password_login("test@starscoffee.ru", "starscoffee2024")
    assert user.name == "Тестовый Клиент"


def test_password_login_wrong_password(shop):
    with pytest.raises(ShopError) as exc:
        shop.password_login("test@starscoffee.ru", "nope")
    assert exc.value.status == 401


def test_sms_login_requires_registration_first(shop):
    with pytest.raises(ShopError) as exc:
        shop.request_code("+7 900 000 00 01", "login")
    assert exc.value.status == 404


def test_register_then_login_by_sms(shop):
    shop.request_code("+7 900 000 00 02", "register")
    user = shop.verify_code("+7 900 000 00 02", DEMO_SMS_CODE, "register", "Анна")
    assert user.name == "Анна"
    shop.request_code("+7 900 000 00 02", "login")
    again = shop.verify_code("+7 900 000 00 02", DEMO_SMS_CODE, "login", None)
    assert again.id == user.id


def test_register_existing_phone_conflicts(shop):
    with pytest.raises(ShopError) as exc:
        shop.request_code("+79991234567", "register")
    assert exc.value.status == 409


def test_wrong_code_rejected(shop):
    shop.request_code("+7 900 000 00 03", "register")
    with pytest.raises(ShopError):
        shop.verify_code("+7 900 000 00 03", "000000", "register", "Олег")


def test_code_is_single_use(shop):
    shop.request_code("+7 900 000 00 04", "register")
    shop.verify_code("+7 900 000 00 04", DEMO_SMS_CODE, "register", "Мария")
    with pytest.raises(ShopError):
        shop.verify_code("+7 900 000 00 04", DEMO_SMS_CODE, "login", None)


def test_level_thresholds(shop):
    assert shop.level_of(0)[0] == "Green"
    assert shop.level_of(1000)[0] == "Silver"
    assert shop.level_of(3000)[0] == "Gold"
    assert shop.level_of(99999)[2] is None  # максимальный уровень


def test_order_earns_bonus_and_points(shop):
    user = shop.password_login("test@starscoffee.ru", "starscoffee2024")
    before = user.bonus_balance
    order = shop.create_order(user.id, [{"id": "latte", "qty": 2}], use_bonus=False)
    assert order.total == 630
    assert order.bonus_earned == 630 * 5 // 100  # Silver — 5%
    assert user.bonus_balance == before + order.bonus_earned


def test_bonus_payment_disables_earning(shop):
    """Правило из FAQ: в одной транзакции либо списание, либо начисление."""
    user = shop.password_login("test@starscoffee.ru", "starscoffee2024")
    order = shop.create_order(user.id, [{"id": "latte", "qty": 1}], use_bonus=True)
    assert order.bonus_spent == 315
    assert order.bonus_earned == 0


def test_bonus_spend_capped_by_balance(shop):
    user = shop.password_login("test@starscoffee.ru", "starscoffee2024")
    user.bonus_balance = 100
    order = shop.create_order(user.id, [{"id": "cold-brew", "qty": 1}], use_bonus=True)
    assert order.bonus_spent == 100
    assert user.bonus_balance == 0


def test_guest_cannot_order(shop):
    guest = shop.guest()
    with pytest.raises(ShopError) as exc:
        shop.create_order(guest.id, [{"id": "latte", "qty": 1}], use_bonus=False)
    assert exc.value.status == 401


def test_invalid_items_rejected(shop):
    user = shop.password_login("test@starscoffee.ru", "starscoffee2024")
    with pytest.raises(ShopError):
        shop.create_order(user.id, [{"id": "no-such-drink", "qty": 1}], use_bonus=False)
    with pytest.raises(ShopError):
        shop.create_order(user.id, [{"id": "latte", "qty": 0}], use_bonus=False)
    with pytest.raises(ShopError):
        shop.create_order(user.id, [], use_bonus=False)


def test_order_status_progresses_with_time(shop):
    user = shop.password_login("test@starscoffee.ru", "starscoffee2024")
    order = shop.create_order(user.id, [{"id": "espresso", "qty": 1}], use_bonus=False)
    assert order.status(now=order.created_at + 5) == "accepted"
    assert order.status(now=order.created_at + 60) == "preparing"
    assert order.status(now=order.created_at + 600) == "ready"


def test_state_survives_restart(tmp_path):
    path = tmp_path / "shop.json"
    first = Shop(path)
    first.request_code("+7 900 000 00 09", "register")
    user = first.verify_code("+7 900 000 00 09", DEMO_SMS_CODE, "register", "Пётр")
    order = first.create_order(user.id, [{"id": "latte", "qty": 1}], use_bonus=False)

    second = Shop(path)  # «перезапуск»
    restored = second.get_user(user.id)
    assert restored.name == "Пётр"
    assert restored.bonus_balance == order.bonus_earned
    assert [o.id for o in second.orders(user.id)] == [order.id]
    # нумерация заказов продолжается, а не начинается заново
    assert second.create_order(user.id, [{"id": "latte", "qty": 1}], False).id == order.id + 1


def test_corrupted_state_falls_back_to_demo(tmp_path):
    path = tmp_path / "shop.json"
    path.write_text("{ не json", encoding="utf-8")
    shop = Shop(path)
    assert shop.password_login("test@starscoffee.ru", "starscoffee2024")


def test_without_path_nothing_written(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Shop(None).guest()
    assert list(tmp_path.iterdir()) == []
