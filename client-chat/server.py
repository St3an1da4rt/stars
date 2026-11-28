"""Оператор-сайт службы поддержки + шлюз к API поддержки.

1. Отдаёт страницу оператора (/).
2. Шлюз: API поддержки (бот, БД, модель) работает на компьютере, а не здесь. Компьютер сам
   подключается к этому серверу по WebSocket (/_agent, скрипт support/scripts/connect_render.py),
   и запросы приложения и операторов к /api/*, /ws/* и т. п. пересылаются через это соединение.
   Так у API появляется постоянный публичный https-адрес без белого IP и туннелей.

Переменные окружения:
    AGENT_TOKEN      — общий секрет для подключения компьютера с API (без него шлюз выключен)
    SUPPORT_API_URL  — адрес API для страницы оператора; по умолчанию — этот же сайт (через шлюз)

Локальный запуск:
    SUPPORT_API_URL=http://localhost:8000 uvicorn server:app --port 8100
"""
import asyncio
import base64
import hmac
import itertools
import logging
import os
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

log = logging.getLogger("gateway")

SUPPORT_API_URL = os.getenv("SUPPORT_API_URL", "").rstrip("/")
AGENT_TOKEN = os.getenv("AGENT_TOKEN", "")
PAGE = Path(__file__).parent / "static" / "operator.html"
REQUEST_TIMEOUT = 30
# Пересылаются только маршруты ниже (/api/*, /chat/history, /feedback/*, /ws/chat, /ws/operator);
# /debug, /webhooks, /static и прочее в API снаружи недоступны.

app = FastAPI(title="Оператор — Stars Coffee")
# Приложение (http://app.starscoffee) и сайт оператора ходят сюда из браузера.
# Авторизация — Bearer-токеном, не cookie, поэтому открытый CORS безопасен.
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False,
                   allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
                   allow_headers=["Authorization", "Content-Type"])


class Agent:
    """Единственное подключение от компьютера с API и мультиплексирование поверх него."""

    def __init__(self) -> None:
        self.ws: WebSocket | None = None
        self.lock = asyncio.Lock()
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future] = {}       # id HTTP-запроса → ответ
        self.sockets: dict[int, WebSocket] = {}             # id WS-канала → клиент

    @property
    def online(self) -> bool:
        return self.ws is not None

    async def send(self, msg: dict) -> None:
        if self.ws is None:
            raise ConnectionError("агент не подключён")
        async with self.lock:
            await self.ws.send_json(msg)

    async def drop(self, ws: WebSocket) -> None:
        if self.ws is not ws:
            return
        self.ws = None
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(ConnectionError("агент отключился"))
        self.pending.clear()
        for client in list(self.sockets.values()):
            try:
                await client.close(code=1012)
            except Exception:
                pass
        self.sockets.clear()


agent = Agent()


@app.get("/", response_class=HTMLResponse)
def operator_page(request: Request) -> HTMLResponse:
    # По умолчанию API — этот же сайт (через шлюз). За прокси Render схема приходит в X-Forwarded-Proto.
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    api = SUPPORT_API_URL or f"{proto}://{request.url.netloc}"
    html = PAGE.read_text(encoding="utf-8").replace("__SUPPORT_API_URL__", api)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@app.get("/health")
def health() -> dict:
    # Приложение проверяет /health при смене адреса: ok только если API действительно доступен
    return {"status": "ok" if agent.online or SUPPORT_API_URL else "no_api", "api_connected": agent.online}


@app.websocket("/_agent")
async def agent_endpoint(ws: WebSocket):
    token = ws.query_params.get("token", "")
    if not AGENT_TOKEN or not hmac.compare_digest(token, AGENT_TOKEN):
        await ws.close(code=1008)
        return
    await ws.accept()
    if agent.ws is not None:  # новое подключение вытесняет старое (переподключение после обрыва)
        old = agent.ws
        await agent.drop(old)
        try:
            await old.close(code=1012)
        except Exception:
            pass
    agent.ws = ws
    log.warning("API-агент подключён")
    try:
        while True:
            msg = await ws.receive_json()
            t, cid = msg.get("t"), msg.get("id")
            if t == "res":
                fut = agent.pending.pop(cid, None)
                if fut and not fut.done():
                    fut.set_result(msg)
            elif t == "ws_msg":
                client = agent.sockets.get(cid)
                if client:
                    try:
                        await client.send_text(msg["data"])
                    except Exception:
                        agent.sockets.pop(cid, None)
            elif t == "ws_close":
                client = agent.sockets.pop(cid, None)
                if client:
                    try:
                        await client.close(code=msg.get("code") or 1000)
                    except Exception:
                        pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await agent.drop(ws)
        log.warning("API-агент отключился")


def _unavailable() -> JSONResponse:
    return JSONResponse({"detail": "Сервер поддержки сейчас недоступен"}, status_code=503)


async def _proxy_http(request: Request, path: str) -> Response:
    if not agent.online:
        return _unavailable()
    cid = next(agent.ids)
    fut = asyncio.get_running_loop().create_future()
    agent.pending[cid] = fut
    headers = {k: v for k, v in request.headers.items() if k in ("authorization", "content-type")}
    try:
        await agent.send({"t": "req", "id": cid, "method": request.method, "path": path,
                          "query": request.url.query, "headers": headers,
                          "body": base64.b64encode(await request.body()).decode()})
        res = await asyncio.wait_for(fut, REQUEST_TIMEOUT)
    except asyncio.TimeoutError:
        return JSONResponse({"detail": "Сервер поддержки не ответил вовремя"}, status_code=504)
    except ConnectionError:
        return _unavailable()
    finally:
        agent.pending.pop(cid, None)
    return Response(base64.b64decode(res.get("body") or ""), status_code=res["status"],
                    media_type=res.get("content_type"))


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "DELETE"])
async def proxy_api(request: Request, rest: str):
    return await _proxy_http(request, "/api/" + rest)


@app.delete("/chat/history")
async def proxy_history(request: Request):
    return await _proxy_http(request, "/chat/history")


@app.post("/feedback/{message_id}")
async def proxy_feedback(request: Request, message_id: str):
    return await _proxy_http(request, f"/feedback/{message_id}")


async def _proxy_ws(ws: WebSocket, path: str) -> None:
    if not agent.online:
        await ws.close(code=1013)
        return
    await ws.accept()
    cid = next(agent.ids)
    agent.sockets[cid] = ws
    try:
        await agent.send({"t": "ws_open", "id": cid, "path": path, "query": ws.url.query})
        while True:
            data = await ws.receive_text()
            await agent.send({"t": "ws_msg", "id": cid, "data": data})
    except (WebSocketDisconnect, ConnectionError, RuntimeError):
        pass
    finally:
        if agent.sockets.pop(cid, None) is not None:
            try:
                await agent.send({"t": "ws_close", "id": cid})
            except ConnectionError:
                pass


@app.websocket("/ws/chat")
async def proxy_ws_chat(ws: WebSocket):
    await _proxy_ws(ws, "/ws/chat")


@app.websocket("/ws/operator")
async def proxy_ws_operator(ws: WebSocket):
    await _proxy_ws(ws, "/ws/operator")
