"""Сквозные сценарии: WebSocket-чат, эскалация, оператор. Нужны PostgreSQL и embedding-модель.

Если БД недоступна — все тесты модуля пропускаются. Диалоги тестовых пользователей
удаляются после каждого теста.
"""
import json
import random
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import settings

OPERATOR_PASSWORD = "test-operator-pass"


def _db_available() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=2):
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="PostgreSQL недоступна")


@pytest.fixture(scope="module")
def client():
    # Оператор-вход включаем только на время тестов
    original = settings.operator_password
    settings.operator_password = OPERATOR_PASSWORD
    from app.main import app
    with TestClient(app) as c:
        yield c
    settings.operator_password = original


@pytest.fixture
def guest_ids():
    ids: list[str] = []
    yield ids
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute("DELETE FROM dialogs WHERE user_id = ANY(%s)", (ids,))


def _guest(client, guest_ids) -> tuple[str, str]:
    data = client.post("/api/shop/auth/guest").json()
    guest_ids.append(data["user"]["id"])
    return data["token"], data["user"]["id"]


def _recv(ws) -> dict:
    """Следующее событие, пропуская служебные status (режим диалога для шапки)."""
    while True:
        msg = ws.receive_json()
        if msg["type"] != "status":
            return msg


def _open(ws) -> dict:
    """После подключения приходят history и status. Возвращает status."""
    assert ws.receive_json()["type"] == "history"
    status = ws.receive_json()
    assert status["type"] == "status"
    return status


def _say(ws, text: str) -> dict:
    ws.send_text(json.dumps({"text": text}))
    return _recv(ws)


def _operator_token(client) -> dict:
    token = client.post("/api/operator/login", json={"password": OPERATOR_PASSWORD}).json()["token"]
    return {"Authorization": f"Bearer {token}"}, token


def test_faq_template_answered_as_is(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        reply = _say(ws, "во сколько вы открываетесь?")
    assert reply["from"] == "bot"
    assert "8:00 до 22:00" in reply["text"]


def test_feedback_offered_only_for_faq_answers(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        answer = _say(ws, "во сколько вы открываетесь?")
        unclear = _say(ws, "фыв апр олдж хрю")
    assert answer["show_feedback"] is True
    assert unclear["show_feedback"] is False
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        history = ws.receive_json()["messages"]
    flags = {m["text"]: m.get("show_feedback", False) for m in history if m["from"] == "bot"}
    assert flags[answer["text"]] is True and flags[unclear["text"]] is False


def test_card_number_goes_to_operator_masked(client, guest_ids):
    token, user_id = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        reply = _say(ws, "оплатил картой 4111 1111 1111 1111, списалось дважды")
    assert "оператор" in reply["text"].lower()

    headers, _ = _operator_token(client)
    queue = client.get("/api/operator/dialogs", headers=headers).json()["items"]
    dialog = next(d for d in queue if d["user_id"] == user_id)
    assert dialog["reason"] == "pii"
    detail = client.get(f"/api/operator/dialogs/{dialog['id']}", headers=headers).json()
    texts = " ".join(m["text"] for m in detail["messages"])
    assert "4111" not in texts and "**** 1111" in texts


def test_two_unclear_messages_escalate(client, guest_ids):
    token, user_id = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        first = _say(ws, "фыв апр олдж хрю")
        assert "Переформулируйте" in first["text"]
        second = _say(ws, "zxqv plorf vrumm")
        assert "оператор" in second["text"].lower()

    headers, _ = _operator_token(client)
    queue = client.get("/api/operator/dialogs", headers=headers).json()["items"]
    assert any(d["user_id"] == user_id and d["reason"] == "no_match" for d in queue)


def test_operator_reply_and_close_flow(client, guest_ids):
    token, user_id = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        _say(ws, "оператор")  # явная просьба → очередь
        headers, op_token = _operator_token(client)
        dialog = next(d for d in client.get("/api/operator/dialogs", headers=headers).json()["items"]
                      if d["user_id"] == user_id)

        reply = client.post(f"/api/operator/dialogs/{dialog['id']}/messages",
                            json={"text": "Здравствуйте! Чем помочь?"}, headers=headers)
        assert reply.status_code == 201 and reply.json()["delivered"] is True
        event = _recv(ws)
        assert event["type"] == "message"
        assert event["from"] == "operator"
        assert event["text"] == "Здравствуйте! Чем помочь?"

        # клиентские сообщения уходят не боту, а в очередь (бот молчит — ack)
        assert _say(ws, "спасибо, а сколько стоит латте?") == {"type": "ack"}

        assert client.post(f"/api/operator/dialogs/{dialog['id']}/close",
                           headers=headers).status_code == 204
        assert _recv(ws)["type"] == "closed"
        assert client.post(f"/api/operator/dialogs/{dialog['id']}/messages",
                           json={"text": "ещё"}, headers=headers).status_code == 409


def test_operator_api_requires_operator_token(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    r = client.get("/api/operator/dialogs", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert client.post("/api/operator/login", json={"password": "wrong"}).status_code == 401


def test_client_cannot_use_operator_websocket(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    with pytest.raises(Exception):
        with client.websocket_connect(f"/ws/operator?token={token}"):
            pass


def test_order_status_via_bot_for_registered_user(client, guest_ids):
    phone = "+7 900 " + "".join(random.choice("0123456789") for _ in range(7))
    client.post("/api/shop/auth/sms/request", json={"phone": phone, "mode": "register"})
    data = client.post("/api/shop/auth/sms/verify",
                       json={"phone": phone, "code": "123456", "mode": "register",
                             "name": "Тест " + uuid.uuid4().hex[:4]}).json()
    token, user_id = data["token"], data["user"]["id"]
    guest_ids.append(user_id)
    auth = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/shop/orders", json={"items": [{"id": "latte", "qty": 1}]},
                       headers=auth).status_code == 201

    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        reply = _say(ws, "где мой заказ")
    assert reply["text"].startswith("Ваш заказ #")


def test_new_dialog_offers_suggestions(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        status = _open(ws)
    assert status["mode"] == "bot"
    assert "Связаться с оператором" in status["suggestions"]


def test_no_match_offers_operator_button(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        reply = _say(ws, "фыв апр олдж хрю")
    assert reply["options"][-1] == "Связаться с оператором"


def test_operator_button_text_escalates(client, guest_ids):
    """Кнопка быстрого ответа шлёт обычный текст — он должен вести к оператору."""
    token, user_id = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        ws.send_text(json.dumps({"text": "Связаться с оператором"}))
        assert ws.receive_json()["type"] == "message"
        assert ws.receive_json() == {"type": "status", "mode": "operator"}


def test_queue_preview_shows_client_question_and_waiting_flag(client, guest_ids):
    token, user_id = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        _say(ws, "оператор, у меня вопрос по возврату")
    headers, _ = _operator_token(client)
    queue = client.get("/api/operator/dialogs", headers=headers).json()["items"]
    item = next(d for d in queue if d["user_id"] == user_id)
    assert item["last_text"] == "оператор, у меня вопрос по возврату"
    assert item["needs_reply"] is True
    assert queue[0]["needs_reply"] is True  # ожидающие — наверху

    client.post(f"/api/operator/dialogs/{item['id']}/messages", json={"text": "Слушаю"},
                headers=headers)
    queue = client.get("/api/operator/dialogs", headers=headers).json()["items"]
    assert next(d for d in queue if d["user_id"] == user_id)["needs_reply"] is False


def test_reconnect_reports_operator_mode(client, guest_ids):
    token, _ = _guest(client, guest_ids)
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        _open(ws)
        _say(ws, "позовите оператора")
    with client.websocket_connect(f"/ws/chat?token={token}") as ws:
        status = _open(ws)
    assert status["mode"] == "operator"
    assert status["suggestions"] == []
