"""Подключает локальный API поддержки к шлюзу на Render (client-chat/server.py).

Компьютер сам открывает WebSocket к Render, поэтому не нужны белый IP, проброс портов и туннели.
Запросы приложения и операторов к https://<сайт>.onrender.com/api/... приходят по этому
соединению и выполняются на локальном API.

    python -m scripts.connect_render

Настройки (переменные окружения или support/.env):
    RENDER_URL          адрес сервиса на Render, например https://stars-operator.onrender.com
    RENDER_AGENT_TOKEN  тот же секрет, что AGENT_TOKEN в настройках сервиса на Render
    LOCAL_API_URL       адрес локального API (по умолчанию http://localhost:8000)
"""
import asyncio
import base64
import json
import logging
import os

import httpx
from dotenv import load_dotenv
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

load_dotenv()
log = logging.getLogger("connect_render")

RENDER_URL = os.getenv("RENDER_URL", "").rstrip("/")
TOKEN = os.getenv("RENDER_AGENT_TOKEN", "")
LOCAL = os.getenv("LOCAL_API_URL", "http://localhost:8000").rstrip("/")
KEEPALIVE = 600  # бесплатный Render засыпает через 15 мин без входящих запросов


class Bridge:
    def __init__(self, ws, http: httpx.AsyncClient) -> None:
        self.ws = ws
        self.http = http
        self.lock = asyncio.Lock()
        self.channels: dict[int, object] = {}  # id → WebSocket к локальному API
        self.tasks: set[asyncio.Task] = set()

    def spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def send(self, msg: dict) -> None:
        async with self.lock:
            await self.ws.send(json.dumps(msg, ensure_ascii=False))

    async def handle_request(self, msg: dict) -> None:
        url = LOCAL + msg["path"] + ("?" + msg["query"] if msg.get("query") else "")
        try:
            r = await self.http.request(msg["method"], url, headers=msg.get("headers") or {},
                                        content=base64.b64decode(msg.get("body") or ""))
            res = {"status": r.status_code, "content_type": r.headers.get("content-type"),
                   "body": base64.b64encode(r.content).decode()}
        except httpx.HTTPError as e:
            log.warning("локальный API недоступен: %s", e)
            res = {"status": 502, "content_type": "application/json",
                   "body": base64.b64encode('{"detail":"API поддержки не запущен"}'.encode()).decode()}
        await self.send({"t": "res", "id": msg["id"], **res})

    async def open_channel(self, msg: dict) -> None:
        cid = msg["id"]
        url = LOCAL.replace("http", "ws", 1) + msg["path"] + ("?" + msg["query"] if msg.get("query") else "")
        try:
            async with connect(url) as local:
                self.channels[cid] = local
                async for data in local:
                    await self.send({"t": "ws_msg", "id": cid, "data": data})
                code = local.close_code
        except InvalidHandshake:
            code = 1008  # локальный API отклонил подключение (например, неверный токен)
        except (OSError, ConnectionClosed) as e:
            code = getattr(e, "rcvd", None) and e.rcvd.code
        finally:
            self.channels.pop(cid, None)
        try:
            await self.send({"t": "ws_close", "id": cid, "code": code or 1000})
        except ConnectionClosed:
            pass

    async def run(self) -> None:
        async for raw in self.ws:
            msg = json.loads(raw)
            t = msg.get("t")
            if t == "req":
                self.spawn(self.handle_request(msg))
            elif t == "ws_open":
                self.spawn(self.open_channel(msg))
            elif t == "ws_msg":
                local = self.channels.get(msg["id"])
                if local:
                    self.spawn(local.send(msg["data"]))
            elif t == "ws_close":
                local = self.channels.get(msg["id"])
                if local:
                    self.spawn(local.close())

    async def close(self) -> None:
        for local in list(self.channels.values()):
            await local.close()
        for task in list(self.tasks):
            task.cancel()


async def keepalive(http: httpx.AsyncClient) -> None:
    while True:
        await asyncio.sleep(KEEPALIVE)
        try:
            await http.get(RENDER_URL + "/health", timeout=30)
        except httpx.HTTPError:
            pass


async def main() -> None:
    if not RENDER_URL or not TOKEN:
        raise SystemExit("Задайте RENDER_URL и RENDER_AGENT_TOKEN (в support/.env)")
    agent_url = RENDER_URL.replace("http", "ws", 1) + "/_agent?token=" + TOKEN
    delay = 1
    async with httpx.AsyncClient(timeout=25) as http:
        asyncio.create_task(keepalive(http))
        while True:
            try:
                # open_timeout побольше: спящий бесплатный Render просыпается до минуты
                async with connect(agent_url, open_timeout=90, max_size=None) as ws:
                    log.warning("Подключено к %s → %s", RENDER_URL, LOCAL)
                    delay = 1
                    bridge = Bridge(ws, http)
                    try:
                        await bridge.run()
                    finally:
                        await bridge.close()
            except InvalidStatus as e:
                if e.response.status_code == 403:
                    raise SystemExit("Render отклонил токен: проверьте AGENT_TOKEN / RENDER_AGENT_TOKEN")
                log.warning("Render ответил %s, повтор через %s с", e.response.status_code, delay)
            except (OSError, ConnectionClosed, InvalidHandshake, asyncio.TimeoutError) as e:
                log.warning("Нет соединения с Render (%s), повтор через %s с", e, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
