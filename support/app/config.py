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

    orders_api_url: str = "http://localhost:8001"

    embed_model: str = "intfloat/multilingual-e5-small"
    embed_model_version: str = "e5-small-base"


settings = Settings()
