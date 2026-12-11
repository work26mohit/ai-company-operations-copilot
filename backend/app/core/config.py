"""Centralized application configuration loaded from environment variables."""

import json
from functools import lru_cache
from typing import Any, Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application runtime settings validated via Pydantic v2."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "AI Company Operations Copilot"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    database_url: str = Field(..., min_length=10)
    redis_url: str = Field(..., min_length=6)

    jwt_secret_key: SecretStr = Field(...)
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_access_token_expire_minutes: int = Field(
        default=15,
        ge=1,
        le=120,
        validation_alias=AliasChoices(
            "JWT_ACCESS_TOKEN_EXPIRE_MINUTES",
            "ACCESS_TOKEN_EXPIRE_MINUTES",
        ),
    )
    jwt_refresh_token_expire_days: int = Field(
        default=7,
        ge=1,
        le=90,
        validation_alias=AliasChoices(
            "JWT_REFRESH_TOKEN_EXPIRE_DAYS",
            "REFRESH_TOKEN_EXPIRE_DAYS",
        ),
    )

    cookie_secure: bool | None = None
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    refresh_cookie_name: str = "copilot_refresh_token"
    csrf_cookie_name: str = "copilot_csrf_token"

    backend_cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # Bootstrap CLI only (optional at web runtime)
    initial_admin_email: str | None = None
    initial_admin_full_name: str | None = None
    initial_admin_password: SecretStr | None = None

    # Phase 2: Document storage, chunking, embeddings, and hybrid retrieval
    data_dir: str = "./data"
    max_upload_size_mb: int = Field(default=10, ge=1, le=50)

    embedding_provider: Literal["gemini"] = "gemini"
    gemini_api_key: SecretStr | None = None
    embedding_model: str = "gemini-embedding-001"
    embedding_dimension: int = Field(default=768, ge=128, le=3072)
    embedding_batch_size: int = Field(default=32, ge=1, le=100)
    embedding_request_timeout_seconds: int = Field(default=30, ge=5, le=120)
    embedding_max_retries: int = Field(default=4, ge=1, le=10)
    embedding_rate_limit_max_wait_seconds: int = Field(default=65, ge=1, le=120)
    stale_processing_timeout_minutes: int = Field(default=15, ge=1, le=1440)

    chunk_size_chars: int = Field(default=1200, ge=200, le=6000)
    chunk_overlap_chars: int = Field(default=200, ge=0, le=1000)

    retrieval_default_top_k: int = Field(default=5, ge=1, le=50)
    retrieval_max_top_k: int = Field(default=20, ge=1, le=50)
    rrf_k: int = Field(default=60, ge=1, le=200)

    celery_broker_url: str | None = None
    celery_result_backend: str | None = None

    # Phase 3: LiteLLM gateway, LangChain, and LangGraph foundation
    groq_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    llm_primary_model: str = Field(
        default="gemini/gemini-3.5-flash-lite",
        validation_alias=AliasChoices("LLM_PRIMARY_MODEL", "LITELLM_PRIMARY_MODEL"),
    )
    llm_fallback_model: str | None = Field(
        default="groq/openai/gpt-oss-20b",
        validation_alias=AliasChoices("LLM_FALLBACK_MODEL", "LITELLM_FALLBACK_MODEL"),
    )
    llm_temperature: float = Field(default=0.2, ge=0.0, le=1.0)
    llm_max_output_tokens: int = Field(default=1024, ge=64, le=8192)
    llm_request_timeout_seconds: int = Field(default=45, ge=5, le=180)
    llm_max_retries: int = Field(default=2, ge=0, le=5)
    llm_fallback_enabled: bool = True

    agent_max_steps: int = Field(default=10, ge=3, le=30)
    agent_max_tool_calls: int = Field(default=4, ge=0, le=12)
    agent_max_execution_seconds: int = Field(default=60, ge=5, le=300)
    agent_max_input_chars: int = Field(default=4000, ge=100, le=20000)

    @field_validator("backend_cors_origins", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: Any) -> list[str]:
        """Accept JSON array or comma-separated origin list."""
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("BACKEND_CORS_ORIGINS JSON must be a list")
                return [str(item).strip().rstrip("/") for item in parsed if str(item).strip()]
            return [item.strip().rstrip("/") for item in stripped.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip().rstrip("/") for item in value if str(item).strip()]
        raise ValueError("Invalid BACKEND_CORS_ORIGINS format")

    @model_validator(mode="after")
    def validate_security_invariants(self) -> "Settings":
        """Enforce production-safe configuration and chunking invariants."""
        secret = self.jwt_secret_key.get_secret_value()
        if len(secret) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long")

        if self.chunk_overlap_chars >= self.chunk_size_chars:
            raise ValueError("CHUNK_OVERLAP_CHARS must be strictly less than CHUNK_SIZE_CHARS")

        if self.app_env == "production":
            if self.debug:
                raise ValueError("DEBUG must be false in production")
            if "CHANGE_ME" in secret or secret.startswith("YOUR_"):
                raise ValueError("JWT_SECRET_KEY cannot use placeholder text in production")
            if not self.backend_cors_origins or "*" in self.backend_cors_origins:
                raise ValueError("Wildcard or empty CORS origins are forbidden in production")
        return self

    @property
    def is_cookie_secure(self) -> bool:
        """Return whether auth cookies require HTTPS."""
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.app_env == "production"

    @property
    def sync_database_url(self) -> str:
        """Return PostgreSQL URL for synchronous Alembic migrations and Celery worker."""
        return self.database_url

    @property
    def effective_celery_broker_url(self) -> str:
        """Return Celery broker URL defaulting to REDIS_URL."""
        return self.celery_broker_url or self.redis_url

    @property
    def effective_celery_result_backend(self) -> str:
        """Return Celery result backend URL defaulting to REDIS_URL."""
        return self.celery_result_backend or self.redis_url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
