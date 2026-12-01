from dotenv import load_dotenv

load_dotenv(override=False)  # загружает .env в os.environ до любых os.getenv

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.chat import router as chat_router
from app.api.operator import router as operator_router
from app.api.operator import ws_router as operator_ws_router
from app.config import settings
from app.shop.api import router as shop_router

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Прогреваем embedding-модель заранее, чтобы первый запрос не тормозил
    log.info("Загрузка embedding-модели...")
    await asyncio.to_thread(_warmup_embedder)
    log.info("Embedding-модель готова.")
    yield


def _warmup_embedder() -> None:
    from app.kb.embedder import get_model
    get_model()


app = FastAPI(title="Stars Coffee — приложение и служба поддержки", version="0.2.0",
              lifespan=lifespan)

# Оператор-сайт живёт на другом origin'е: разрешаем только перечисленные в CORS_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    # Chrome: разрешить https-сайту оператора (Render) обращаться к API на localhost
    allow_private_network=True,
)

app.include_router(shop_router)
app.include_router(chat_router)
app.include_router(operator_router)
app.include_router(operator_ws_router)

try:
    app.mount("/static", StaticFiles(directory="static"), name="static")
except RuntimeError:
    pass  # директория static отсутствует (тесты)


@app.get("/")
async def index():
    return RedirectResponse("/static/chat.html")


@app.get("/health")
async def health():
    return {"status": "ok"}
