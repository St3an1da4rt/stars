"""Оператор-сайт службы поддержки (отдельный от приложения кофейни).

Сам сайт не хранит данные: вся переписка, очередь и авторизация — в API поддержки
(support/app/api/operator.py). Этот сервер только отдаёт страницу оператора и
подставляет адрес API.

Запуск:
    SUPPORT_API_URL=http://localhost:8000 uvicorn server:app --port 8100
Открыть: http://localhost:8100
"""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

SUPPORT_API_URL = os.getenv("SUPPORT_API_URL", "http://localhost:8000").rstrip("/")
PAGE = Path(__file__).parent / "static" / "operator.html"

app = FastAPI(title="Оператор — Stars Coffee")


@app.get("/", response_class=HTMLResponse)
def operator_page() -> HTMLResponse:
    html = PAGE.read_text(encoding="utf-8").replace("__SUPPORT_API_URL__", SUPPORT_API_URL)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "support_api": SUPPORT_API_URL}
