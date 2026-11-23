# ТЗ: MVP службы поддержки кофейни

## Идея
В мобильном приложении кофейни (Flutter / React Native) есть кнопка «Служба поддержки» → чат.
Бот отвечает на частые вопросы сам, остальное передаёт живому оператору в Chatwoot.
Нагрузка на старте: 500+ обращений в день (один сервер + Docker Compose достаточно).

## Стек (решено)
- Python 3.11+, FastAPI (REST + WebSocket), uvicorn
- PostgreSQL + pgvector (всё в одной БД: диалоги, сообщения, намерения, векторы)
- Redis — состояние диалога, rate limit
- Эмбеддинги: `intfloat/multilingual-e5-small` (384 dim, CPU, префикс `query: ` с обеих сторон)
- LLM: российская (YandexGPT / GigaChat) или Qwen через vLLM — за единым интерфейсом-адаптером, выбор через env
- Хелпдеск: Chatwoot (self-hosted), inbox типа API
- Docker Compose: api, postgres(pgvector), redis, chatwoot

## Пайплайн обработки сообщения клиента (строго в этом порядке)
1. **PII-фильтр** (до сохранения, логов, эмбеддингов и LLM): номера карт — regex + проверка Луна →
   замена на `**** 1234`. Если найдено → сохраняем замаскированный текст и эскалируем (reason=`pii`).
2. **Правила**: явная просьба оператора («оператор», «живой человек», «менеджер»…) → эскалация (reason=`user_request`).
   Плюс намерение `call_operator` в векторной базе на нестандартные формулировки.
3. **Векторный поиск** по `intent_examples` (cosine, pgvector HNSW), top-k, лучший пример на намерение.
4. **Решение** `decide()`:
   - top1 < порога (env `SIMILARITY_THRESHOLD`, старт 0.80, потом калибруется) → `no_match`
   - top1 − top2 < 0.03 → `clarify` (уточняющий вопрос, варианты = 2 ближайших намерения)
   - иначе → `answer`
   - после 2 уточнений без совпадения → эскалация (reason=`no_match`). Счётчик в `dialogs.clarifications`.
5. **Ответ по типу намерения**:
   - `template` — отдать текст как есть
   - `llm` — RAG: статья из `answer` + замаскированный вопрос → LLM; промпт запрещает отвечать вне статьи,
     если ответа нет → эскалация
   - `action` — вызов функции бэкенда: `get_order_status`, `get_bonus_balance`, `escalate`.
     **user_id берётся только из JWT**, никогда из текста сообщения.
6. Под каждым ответом бота — кнопки «помогло / не помогло» → таблица `feedback`.
7. Пока диалог в статусе `operator`, бот молчит и просто пересылает сообщения в Chatwoot.

## Chatwoot
- Client API (от имени клиента, авторизация `inbox_identifier` + `source_id`):
  `POST /public/api/v1/inboxes/{inbox}/contacts` → `source_id`;
  `POST .../contacts/{source_id}/conversations` → `conversation_id`;
  `POST .../conversations/{id}/messages` `{content}`.
- Application API (header `api_access_token`): приватная заметка оператору
  (`message_type: outgoing, private: true`) с причиной, ближайшим намерением и историей с ботом;
  метки `esc-pii / esc-user-request / esc-no-match`.
- Вебхук `POST /webhooks/chatwoot/{secret}`: `message_created` + `message_type == outgoing` + не private →
  сохранить как сообщение оператора → отправить клиенту по WebSocket, иначе пуш (FCM, пока заглушка).
  `conversation_status_changed` → resolved → диалог `closed`.

## Улучшение со временем
- `scripts/add_faq.py --yaml data/faq.yaml` — загрузка намерений и формулировок (идемпотентно).
- `scripts/mine_escalations.py` — эскалации `no_match` за N дней, кластеризация (Agglomerative, cosine),
  CSV для ручной разметки `intent_slug` + ответ оператора рядом.
- `scripts/add_faq.py --review file.csv` — загрузка размеченного.
- `scripts/finetune_embeddings.py` — дообучение e5 (MultipleNegativesRankingLoss) на парах
  «запрос ↔ формулировка того же намерения», сравнение до/после на отложенных 15%,
  подбор порога (верные − 3×неверные), `--apply` пересчитывает все векторы базы новой моделью.

## Уже написано (в этой папке) — использовать и доработать
`app/db/schema.sql`, `app/kb/embedder.py`, `app/kb/store.py` (add_examples, search, decide),
`app/integrations/chatwoot.py` (escalate), `app/api/webhooks.py`, `app/realtime.py`,
`scripts/*`, `data/faq.yaml`. Код не запускался — проверить и починить.

## Что нужно сделать для MVP
1. `app/pipeline/pii.py` (маскирование + Луна) и `app/pipeline/rules.py` — с юнит-тестами.
2. `app/llm/` — базовый интерфейс + один рабочий адаптер (YandexGPT) + заглушка для тестов.
3. `app/actions/` — `get_order_status`, `get_bonus_balance` поверх мок-API заказов.
4. `app/api/chat.py` — WebSocket `/ws/chat` с JWT, связывающий весь пайплайн; эндпоинт фидбека.
5. `app/main.py`, конфиг через pydantic-settings, `.env.example`.
6. `docker-compose.yml` (api, postgres+pgvector, redis, chatwoot) и миграция схемы при старте.
7. Тесты пайплайна (pytest), простой тестовый веб-клиент чата (одна HTML-страница) вместо мобильного приложения.
8. README: как запустить, как настроить inbox в Chatwoot, как пополнять базу.

Вне MVP: мобильный UI, FCM, админка для разметки, дообучение по расписанию.
