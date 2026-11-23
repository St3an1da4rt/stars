from dotenv import load_dotenv

load_dotenv(override=False)  # загружает .env в os.environ до любых os.getenv

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.chat import router as chat_router
from app.api.webhooks import router as webhook_router

app = FastAPI(title="Coffee Support Bot", version="0.1.0")

app.include_router(chat_router)
app.include_router(webhook_router)

try:
    app.mount("/static", StaticFiles(directory="static"), name="static")
except RuntimeError:
    pass  # директория static отсутствует (тесты)


@app.get("/health")
async def health():
    return {"status": "ok"}
