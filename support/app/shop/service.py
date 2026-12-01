"""Смоделированный бэкенд кофейни: меню, вход/регистрация, заказы, бонусы.

Это ПРОТОТИП: данные хранятся в памяти и сохраняются в JSON-файл (SHOP_STATE_PATH),
поэтому аккаунты, бонусы и заказы переживают перезапуск. Без пути — только память (тесты).
Код подтверждения SMS фиксированный (DEMO_SMS_CODE) — реальной отправки нет.
Для замены на настоящий магазин достаточно реализовать те же функции поверх его API.
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

DEMO_SMS_CODE = "123456"
SMS_TTL_SEC = 300

# Статусы: уровень → (порог статусных баллов, % начисления бонусов)
LEVELS = [
    ("Green", 0, 3),
    ("Silver", 1000, 5),
    ("Gold", 3000, 7),
]

MENU = [
    {"id": "espresso", "name": "Эспрессо", "category": "Классика", "price": 200, "size": "30 мл",
     "description": "Классический двойной эспрессо"},
    {"id": "americano", "name": "Американо", "category": "Классика", "price": 245, "size": "350 мл",
     "description": "Эспрессо с горячей водой"},
    {"id": "cappuccino", "name": "Капучино", "category": "Классика", "price": 310, "size": "475 мл",
     "description": "Эспрессо, молоко и густая пенка"},
    {"id": "latte", "name": "Латте", "category": "Классика", "price": 315, "size": "475 мл",
     "description": "Нежный эспрессо с молоком"},
    {"id": "raf-vanilla", "name": "Раф ваниль", "category": "Авторские", "price": 355, "size": "400 мл",
     "description": "Шелковистый раф с ванильным сиропом"},
    {"id": "golden-macchiato", "name": "Голден макиато", "category": "Авторские", "price": 370,
     "size": "300 мл", "description": "Макиато с карамельным золотом"},
    {"id": "espresso-tonic", "name": "Эспрессо-тоник", "category": "Холодные", "price": 340,
     "size": "350 мл", "description": "Эспрессо, тоник и лёд"},
    {"id": "cold-brew", "name": "Cold Brew", "category": "Холодные", "price": 330, "size": "400 мл",
     "description": "Кофе холодного заваривания 18 часов"},
    {"id": "matcha-cold", "name": "Холодный матча", "category": "Холодные", "price": 360,
     "size": "400 мл", "description": "Матча на овсяном молоке"},
]
_MENU_BY_ID = {m["id"]: m for m in MENU}


class ShopError(Exception):
    """Ошибка с HTTP-статусом, понятным фронтенду."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def normalize_phone(raw: str) -> str:
    digits = "".join(c for c in raw if c.isdigit())
    if len(digits) == 10:
        digits = "7" + digits
    if len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    if len(digits) != 11 or digits[0] != "7":
        raise ShopError(422, "Введите корректный номер телефона")
    return "+" + digits


def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()


@dataclass
class User:
    id: str
    name: str
    phone: str | None = None
    email: str | None = None
    password_hash: str | None = None
    salt: str | None = None
    status_points: int = 0
    bonus_balance: int = 0
    guest: bool = False
    orders: list = field(default_factory=list)


@dataclass
class Order:
    id: int
    user_id: str
    items: list[dict]
    total: int
    bonus_spent: int
    bonus_earned: int
    created_at: float

    def status(self, now: float | None = None) -> str:
        age = (now or time.time()) - self.created_at
        if age < 30:
            return "accepted"
        if age < 120:
            return "preparing"
        return "ready"

    def eta_minutes(self, now: float | None = None) -> int:
        age = (now or time.time()) - self.created_at
        return max(0, int((120 - age) // 60) + 1) if age < 120 else 0


class Shop:
    def __init__(self, state_path: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, User] = {}
        self._by_phone: dict[str, str] = {}
        self._by_email: dict[str, str] = {}
        self._codes: dict[str, tuple[str, float]] = {}
        self._orders: dict[int, Order] = {}
        self._next_order_id = 1001
        self._path = Path(state_path) if state_path else None
        if not self._load():
            self._seed()

    # ---------- сохранение на диск ----------
    def _load(self) -> bool:
        if not self._path or not self._path.exists():
            return False
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            for raw in data["users"]:
                self._put(User(**raw))
            for raw in data["orders"]:
                order = Order(**raw)
                self._orders[order.id] = order
            self._next_order_id = data["next_order_id"]
            return True
        except Exception:
            # битый файл не должен ронять приложение — начинаем с демо-данных
            log.exception("Не удалось прочитать %s, начинаю с демо-данных", self._path)
            self._users.clear(); self._by_phone.clear(); self._by_email.clear(); self._orders.clear()
            return False

    def _save(self) -> None:
        """Атомарная запись: сначала во временный файл, потом rename."""
        if not self._path:
            return
        data = {
            "users": [asdict(u) for u in self._users.values()],
            "orders": [asdict(o) for o in self._orders.values()],
            "next_order_id": self._next_order_id,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            log.exception("Не удалось сохранить состояние магазина в %s", self._path)

    # ---------- подготовка данных ----------
    def _seed(self) -> None:
        salt = "demo-salt"
        test = User(
            id="u-test", name="Тестовый Клиент", phone="+79991234567",
            email="test@starscoffee.ru", salt=salt,
            password_hash=_hash_password("starscoffee2024", salt),
            status_points=1200, bonus_balance=540,
        )
        self._put(test)
        self._save()

    def _put(self, user: User) -> None:
        self._users[user.id] = user
        if user.phone:
            self._by_phone[user.phone] = user.id
        if user.email:
            self._by_email[user.email.lower()] = user.id

    # ---------- меню ----------
    def menu(self) -> list[dict]:
        return [dict(m) for m in MENU]

    # ---------- аутентификация ----------
    def request_code(self, phone_raw: str, mode: str) -> str:
        phone = normalize_phone(phone_raw)
        with self._lock:
            exists = phone in self._by_phone
            if mode == "login" and not exists:
                raise ShopError(404, "Аккаунт с таким номером не найден. Зарегистрируйтесь.")
            if mode == "register" and exists:
                raise ShopError(409, "Этот номер уже зарегистрирован. Войдите в аккаунт.")
            self._codes[phone] = (DEMO_SMS_CODE, time.time() + SMS_TTL_SEC)
        return phone

    def verify_code(self, phone_raw: str, code: str, mode: str, name: str | None) -> User:
        phone = normalize_phone(phone_raw)
        with self._lock:
            saved = self._codes.get(phone)
            if not saved or saved[1] < time.time() or not hmac.compare_digest(saved[0], code.strip()):
                raise ShopError(401, "Неверный или просроченный код")
            del self._codes[phone]
            if mode == "register":
                clean_name = (name or "").strip()
                if not clean_name:
                    raise ShopError(422, "Укажите имя")
                if phone in self._by_phone:
                    raise ShopError(409, "Этот номер уже зарегистрирован")
                user = User(id=f"u-{uuid.uuid4().hex[:10]}", name=clean_name, phone=phone)
                self._put(user)
                self._save()
                return user
            return self._users[self._by_phone[phone]]

    def password_login(self, email: str, password: str) -> User:
        with self._lock:
            user_id = self._by_email.get(email.strip().lower())
            user = self._users.get(user_id) if user_id else None
            if not user or not user.password_hash:
                raise ShopError(401, "Неверная почта или пароль")
            if not hmac.compare_digest(user.password_hash, _hash_password(password, user.salt)):
                raise ShopError(401, "Неверная почта или пароль")
            return user

    def guest(self) -> User:
        with self._lock:
            user = User(id=f"guest-{secrets.token_hex(4)}", name="Гость", guest=True)
            self._put(user)
            self._save()
            return user

    def get_user(self, user_id: str) -> User | None:
        with self._lock:
            return self._users.get(user_id)

    # ---------- лояльность ----------
    @staticmethod
    def level_of(status_points: int) -> tuple[str, int, int | None]:
        """(название уровня, % начисления, порог следующего уровня или None)."""
        current = LEVELS[0]
        for lvl in LEVELS:
            if status_points >= lvl[1]:
                current = lvl
        idx = LEVELS.index(current)
        next_threshold = LEVELS[idx + 1][1] if idx + 1 < len(LEVELS) else None
        return current[0], current[2], next_threshold

    def loyalty(self, user_id: str) -> dict:
        with self._lock:
            user = self._users[user_id]
            level, rate, next_threshold = self.level_of(user.status_points)
            return {
                "bonus_balance": user.bonus_balance,
                "status_points": user.status_points,
                "level": level,
                "earn_percent": rate,
                "next_level_points": next_threshold,
                "card_code": f"SC-{user.id[-6:].upper()}",
            }

    def bonus_balance(self, user_id: str) -> int:
        with self._lock:
            return self._users[user_id].bonus_balance

    # ---------- заказы ----------
    def create_order(self, user_id: str, items: list[dict], use_bonus: bool) -> Order:
        """items: [{"id": str, "qty": int}]. Оплата бонусами — до 100% суммы.

        Правило из FAQ: в одной транзакции либо списание, либо начисление бонусов.
        """
        with self._lock:
            user = self._users.get(user_id)
            if user is None or user.guest:
                raise ShopError(401, "Требуется вход в аккаунт")
            if not items:
                raise ShopError(422, "Корзина пуста")

            lines = []
            total = 0
            for it in items:
                product = _MENU_BY_ID.get(it.get("id"))
                qty = int(it.get("qty", 0))
                if not product or not 1 <= qty <= 20:
                    raise ShopError(422, "Некорректная позиция в корзине")
                line_total = product["price"] * qty
                total += line_total
                lines.append({"id": product["id"], "name": product["name"], "qty": qty,
                              "line_total": line_total})

            bonus_spent = min(user.bonus_balance, total) if use_bonus else 0
            bonus_earned = 0
            if bonus_spent == 0:
                _, rate, _ = self.level_of(user.status_points)
                bonus_earned = total * rate // 100
                user.status_points += total // 10  # 1 статусный балл за 10 ₽

            user.bonus_balance -= bonus_spent
            user.bonus_balance += bonus_earned
            order = Order(
                id=self._next_order_id, user_id=user_id, items=lines, total=total,
                bonus_spent=bonus_spent, bonus_earned=bonus_earned, created_at=time.time(),
            )
            self._next_order_id += 1
            self._orders[order.id] = order
            user.orders.append(order.id)
            self._save()
            return order

    def orders(self, user_id: str) -> list[Order]:
        with self._lock:
            user = self._users.get(user_id)
            if not user:
                return []
            return [self._orders[i] for i in reversed(user.orders)]

    def active_order(self, user_id: str) -> Order | None:
        for order in self.orders(user_id):
            if order.status() != "ready":
                return order
        return None


shop = Shop(os.getenv("SHOP_STATE_PATH", str(Path(__file__).resolve().parents[2] / "data" / "shop_state.json")))
