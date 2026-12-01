-- Схема базы поддержки. Запуск: psql "$DATABASE_URL" -f app/db/schema.sql
CREATE EXTENSION IF NOT EXISTS vector;

-- Намерение = "о чём вопрос" + как на него отвечать
CREATE TABLE IF NOT EXISTS intents (
    id          SERIAL PRIMARY KEY,
    slug        TEXT UNIQUE NOT NULL,                 -- opening_hours, order_status ...
    answer_type TEXT NOT NULL CHECK (answer_type IN ('template', 'llm', 'action')),
    answer      TEXT,                                 -- текст шаблона / статья для LLM / имя действия
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Формулировки вопросов и их векторы (384 = размер multilingual-e5-small)
CREATE TABLE IF NOT EXISTS intent_examples (
    id            SERIAL PRIMARY KEY,
    intent_id     INT NOT NULL REFERENCES intents(id) ON DELETE CASCADE,
    text          TEXT NOT NULL,
    embedding     vector(384) NOT NULL,
    model_version TEXT NOT NULL,                      -- какой моделью посчитан вектор
    source        TEXT NOT NULL DEFAULT 'manual',     -- manual | review | log
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (intent_id, text)
);
CREATE INDEX IF NOT EXISTS intent_examples_hnsw
    ON intent_examples USING hnsw (embedding vector_cosine_ops);

-- Диалог клиента и его связь с Chatwoot
CREATE TABLE IF NOT EXISTS dialogs (
    id                       BIGSERIAL PRIMARY KEY,
    user_id                  TEXT NOT NULL,           -- из JWT приложения, не из текста!
    status                   TEXT NOT NULL DEFAULT 'bot' CHECK (status IN ('bot', 'operator', 'closed')),
    clarifications           INT NOT NULL DEFAULT 0,
    chatwoot_source_id       TEXT,                    -- contact_identifier в Client API
    chatwoot_conversation_id INT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dialogs_cw_conv ON dialogs (chatwoot_conversation_id);

-- Причина последней эскалации оператору (pii | user_request | no_match). Для уже существующих БД — ALTER.
ALTER TABLE dialogs ADD COLUMN IF NOT EXISTS escalation_reason TEXT;
CREATE INDEX IF NOT EXISTS dialogs_status ON dialogs (status);

-- Все сообщения. Текст хранится УЖЕ замаскированным.
CREATE TABLE IF NOT EXISTS messages (
    id                BIGSERIAL PRIMARY KEY,
    dialog_id         BIGINT NOT NULL REFERENCES dialogs(id) ON DELETE CASCADE,
    role              TEXT NOT NULL CHECK (role IN ('user', 'bot', 'operator')),
    text              TEXT NOT NULL,
    matched_intent_id INT REFERENCES intents(id),
    score             REAL,
    escalated         BOOLEAN NOT NULL DEFAULT FALSE,
    escalation_reason TEXT,                           -- pii | user_request | no_match
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Отслеживает какие пары вопрос→оператор уже добавлены в KB
CREATE TABLE IF NOT EXISTS auto_kb_processed (
    user_msg_id  BIGINT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    intent_slug  TEXT,          -- в какой intent добавлено (NULL = пропущено как некачественное)
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Кнопки "помогло / не помогло" под ответом бота
CREATE TABLE IF NOT EXISTS feedback (
    message_id BIGINT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    helpful    BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
