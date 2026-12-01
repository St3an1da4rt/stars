from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql://support:support@localhost:5432/support"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"

    similarity_threshold: float = 0.70

    chatwoot_url: str = "http://localhost:3000"
    chatwoot_inbox_identifier: str = ""
    chatwoot_account_id: str = "1"
    chatwoot_api_token: str = ""
    chatwoot_webhook_secret: str = "change-me"

    debug_mode: bool = False  # True только в разработке — включает /debug/token
    llm_provider: str = "groq"  # stub | groq
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"

    # Оператор-сайт (client-chat): пароль входа и origin'ы, с которых разрешены запросы к API
    operator_password: str = "af"  # пустой = вход операторов отключён
    cors_origins: str = "http://localhost:8100,http://127.0.0.1:8100,http://app.starscoffee,https://stars-operator.onrender.com"  # через запятую

    # Email-уведомления оператору (best-effort, не обязательны)
    notify_email: str = "cupsilon@yandex.ru"
    smtp_host: str = "smtp.yandex.ru"
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""  # если пусто — используется smtp_user

    embed_model: str = "intfloat/multilingual-e5-small"
    embed_model_version: str = "e5-small-base"


settings = Settings()
