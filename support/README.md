# Coffee Support Bot — MVP

Бот поддержки кофейни: отвечает на частые вопросы, передаёт остальное живому оператору в Chatwoot.

---

## Быстрый старт

```bash
cp .env.example .env              # заполни JWT_SECRET и Chatwoot-поля
cp .chatwoot.env.example .chatwoot.env  # заполни SECRET_KEY_BASE и SMTP
docker compose up -d
```

При первом старте PostgreSQL выполнит `app/db/schema.sql` автоматически.

Первый запуск Chatwoot — инициализация БД:
```bash
docker compose exec chatwoot bundle exec rails db:chatwoot_prepare
```

После этого открой `http://localhost:3000`, создай аккаунт и inbox (см. ниже).

---

## Настройка inbox в Chatwoot

1. Settings → Inboxes → **Add Inbox → API**
2. Webhook URL: `http://<твой-API>/webhooks/chatwoot/<CHATWOOT_WEBHOOK_SECRET>`
3. После создания: **Configuration** → скопируй `Inbox identifier` → вставь в `.env`  
   как `CHATWOOT_INBOX_IDENTIFIER=...`
4. Profile Settings → Access Token → вставь в `.env` как `CHATWOOT_API_TOKEN=...`
5. Settings → Integrations → Webhooks → добавь тот же URL ещё раз  
   (нужен для события `conversation_status_changed`).
6. `docker compose restart api`

---

## Пополнение базы знаний

```bash
# Загрузить/обновить FAQ из data/faq.yaml (идемпотентно)
docker compose exec api python -m scripts.add_faq --yaml data/faq.yaml

# Загрузить размеченный CSV после mine_escalations.py
docker compose exec api python -m scripts.add_faq --review data/review.csv
```

Формат `faq.yaml`:
```yaml
- slug: opening_hours
  type: template          # template | llm | action
  answer: "Работаем ежедневно с 8:00 до 22:00."
  examples:
    - когда вы открываетесь
    - до скольки работаете
```

---

## Пайплайн обработки сообщения

```
входящий текст
  │
  ├─ 1. PII-фильтр (regex + Луна) → замена на **** 1234; если найдено → эскалация pii
  ├─ 2. Правила: «оператор» / «живой человек» → эскалация user_request
  ├─ 3. Векторный поиск (pgvector HNSW, intfloat/multilingual-e5-small)
  ├─ 4. decide(): answer | clarify | no_match
  │       └─ после 2 уточнений без ответа → эскалация no_match
  └─ 5. Ответ: template / llm (RAG) / action (get_order_status, get_bonus_balance)
```

Пока диалог в статусе `operator`, бот молчит и пересылает сообщения в Chatwoot.  
Оператор отвечает → вебхук доставляет ответ клиенту по WebSocket.

---

## Тестовый веб-клиент

Открой `http://localhost:8000/static/chat.html`.  
Введи любой `user_id` — эндпоинт `/debug/token` выдаст JWT для теста.

> **Удали `/debug/token` перед выходом в прод.**

---

## Запуск тестов

```bash
pip install pytest pydantic-settings python-jose python-dotenv
pytest
```

---

## Переменные окружения (`.env`)

| Переменная | Описание |
|---|---|
| `DATABASE_URL` | PostgreSQL DSN |
| `REDIS_URL` | Redis DSN |
| `JWT_SECRET` | Секрет подписи токена (≥ 32 симв.) |
| `SIMILARITY_THRESHOLD` | Порог косинусного сходства (0.80) |
| `CHATWOOT_URL` | URL инстанса Chatwoot |
| `CHATWOOT_INBOX_IDENTIFIER` | Идентификатор inbox (API-тип) |
| `CHATWOOT_API_TOKEN` | Токен доступа оператора |
| `CHATWOOT_WEBHOOK_SECRET` | Секрет вебхука |
| `LLM_PROVIDER` | `stub` (тесты) или `yandex` |
| `YANDEX_API_KEY` | Ключ YandexGPT |
| `YANDEX_FOLDER_ID` | Folder ID в Яндекс Облаке |
| `ORDERS_API_URL` | URL mock-API заказов |

---

## Улучшение со временем

```bash
# Кластеризовать эскалации no_match за последние 7 дней
docker compose exec api python -m scripts.mine_escalations --days 7 --out data/review.csv
# Разметить data/review.csv (колонка intent_slug) и загрузить:
docker compose exec api python -m scripts.add_faq --review data/review.csv

# Дообучить эмбеддинги на накопленных данных (--apply пересчитывает все векторы)
docker compose exec api python -m scripts.finetune_embeddings --out models/coffee-e5-v2 --apply
```
