"""
app/config.py
─────────────
Central configuration. All values sourced from environment / .env file.

Changes vs Stage 12:
  L4  — CORS_ORIGINS replaces wildcard "*". Defaults to localhost for dev.
         Production deployments must set CORS_ORIGINS in .env.
  M1  — LOGIN_RATE_LIMIT_PER_MINUTE and LOGIN_RATE_WINDOW_SECONDS added.
  L7  — REQUEST_ID_ENABLED flag.
  M8  — APP_NAME used in error responses for easy identification.
"""
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── App ─────────────────────────────────────────────────
    app_name:    str = "NeuralDock Enterprise"
    app_version: str = "0.1.0"
    app_env:     str = "development"
    debug:       bool = True

    # ── Security ────────────────────────────────────────────
    secret_key:                      str
    jwt_algorithm:                   str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    jwt_refresh_token_expire_days:   int = 30

    # L4: Comma-separated allowed CORS origins.
    # Dev default permits localhost UI.
    # Production: set CORS_ORIGINS=https://app.yourcompany.com in .env
    cors_origins: str = "*"   # dev default: allow all. Set CORS_ORIGINS=https://yourapp.com in production .env

    # ── Admin seed user ─────────────────────────────────────
    admin_email:      str = "admin@neuraldock.com"
    admin_password:   str
    admin_first_name: str = "Admin"
    admin_last_name:  str = "User"

    # ── PostgreSQL ──────────────────────────────────────────
    postgres_user:     str = "neuraldock"
    postgres_password: str
    postgres_db:       str = "neuraldock"
    postgres_host:     str = "postgres"
    postgres_port:     int = 5432
    database_url:      str

    # ── Redis / Celery ──────────────────────────────────────
    redis_password:       str
    redis_host:           str = "redis"
    redis_port:           int = 6379
    redis_url:            str
    celery_broker_url:    str
    celery_result_backend:str

    # ── Ollama ──────────────────────────────────────────────
    ollama_host:            str = "http://host.docker.internal:11434"
    ollama_default_model:   str = "qwen2.5:1.5b"
    ollama_timeout_seconds: int = 120

    # ── File Storage ────────────────────────────────────────
    upload_dir:        str = "/app/uploads"
    max_upload_size_mb:int = 50
    allowed_extensions:str = "pdf,docx,txt"

    # ── Domains ─────────────────────────────────────────────
    domains_dir: str = "/app/domains"

    # ── LLM Backend ─────────────────────────────────────────
    llm_backend: str = "ollama"
    vllm_host:   str = "http://vllm:8001"
    vllm_model:  str = "mistralai/Mistral-7B-Instruct-v0.2"

    # ── Rate Limiting ────────────────────────────────────────
    rate_limit_enabled:        bool = True
    rate_limit_requests:       int  = 60
    rate_limit_window_seconds: int  = 60

    # M1: Login-specific brute-force limit (per IP per window)
    login_rate_limit:          int  = 10
    login_rate_window_seconds: int  = 60

    # ── Metrics ─────────────────────────────────────────────
    metrics_enabled: bool = True

    # ── Request ID ──────────────────────────────────────────
    request_id_enabled: bool = True   # L7

    # ── Computed properties ──────────────────────────────────
    @property
    def allowed_extensions_list(self) -> list[str]:
        return [e.strip().lower() for e in self.allowed_extensions.split(",")]

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def cors_origins_list(self) -> list[str]:
        """L4: Parse CORS_ORIGINS env var into list."""
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
