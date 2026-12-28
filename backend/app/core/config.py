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
    redis_key_prefix: str = ""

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
    allow_public_registration: bool | None = None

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
    faiss_num_threads: int = Field(default=1, ge=1, le=16)
    retrieval_index_cache_max_entries: int = Field(default=16, ge=0, le=128)

    db_pool_size: int = Field(default=5, ge=1, le=20)
    db_max_overflow: int = Field(default=5, ge=0, le=20)
    checkpoint_pool_min_size: int = Field(default=1, ge=1, le=8)
    checkpoint_pool_max_size: int = Field(default=4, ge=1, le=16)
    worker_db_pool_size: int = Field(default=2, ge=1, le=10)
    worker_db_max_overflow: int = Field(default=2, ge=0, le=10)

    celery_broker_url: str | None = None
    celery_result_backend: str | None = None
    celery_worker_concurrency: int = Field(default=1, ge=1, le=8)
    celery_worker_prefetch_multiplier: int = Field(default=1, ge=1, le=8)
    celery_worker_max_tasks_per_child: int = Field(default=25, ge=1, le=1000)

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
    llm_request_timeout_seconds: int = Field(default=15, ge=5, le=180)
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    llm_fallback_enabled: bool = True
    llm_prewarm_on_startup: bool = True

    agent_max_steps: int = Field(default=14, ge=3, le=30)
    agent_max_tool_calls: int = Field(default=6, ge=0, le=12)
    agent_max_tool_result_chars: int = Field(default=8000, ge=500, le=32000)
    agent_max_execution_seconds: int = Field(default=60, ge=5, le=300)
    agent_max_input_chars: int = Field(default=4000, ge=100, le=20000)
    agent_max_concurrent_runs: int = Field(default=4, ge=1, le=32)

    # Phase 4: Knowledge Assistant (Agentic RAG)
    knowledge_retrieval_top_k: int = Field(default=5, ge=1, le=20)
    knowledge_max_context_chars: int = Field(default=16000, ge=1000, le=50000)
    knowledge_max_query_rewrites: int = Field(default=1, ge=0, le=2)
    knowledge_max_answer_tokens: int = Field(default=1024, ge=128, le=4096)
    knowledge_retrieval_mode: Literal["hybrid", "vector", "keyword"] = "hybrid"

    # Phase 5: Business Operations Agent (Read-Only Tools & Refund Policy)
    business_refund_window_days: int = Field(default=30, ge=1, le=365)

    # Phase 6: Persistent Conversations, Context Bounds & Human Approvals
    conversation_max_context_messages: int = Field(default=12, ge=2, le=50)
    conversation_max_context_chars: int = Field(default=24000, ge=2000, le=100000)
    conversation_max_message_chars: int = Field(default=4000, ge=200, le=20000)
    approval_expiration_hours: int = Field(default=24, ge=1, le=168)

    # Phase 7: Multi-Step Research Agent & Tavily Web Search
    tavily_api_key: SecretStr | None = None
    research_enabled: bool = True
    research_search_depth: Literal["basic"] = "basic"
    research_max_search_calls: int = Field(default=4, ge=1, le=10)
    research_max_iterations: int = Field(default=2, ge=1, le=4)
    research_max_queries_per_iteration: int = Field(default=2, ge=1, le=4)
    research_max_results_per_search: int = Field(default=5, ge=1, le=10)
    research_max_concurrent_searches: int = Field(default=2, ge=1, le=4)
    research_global_max_concurrent_searches: int = Field(default=4, ge=1, le=12)
    research_search_timeout_seconds: int = Field(default=8, ge=2, le=30)
    research_max_search_retries: int = Field(default=1, ge=0, le=3)
    research_max_sources: int = Field(default=12, ge=1, le=30)
    research_max_source_content_chars: int = Field(default=2000, ge=300, le=6000)
    research_max_context_chars: int = Field(default=24000, ge=2000, le=60000)
    research_max_report_tokens: int = Field(default=4096, ge=500, le=8192)
    research_max_execution_seconds: int = Field(default=120, ge=15, le=300)
    research_user_max_searches_per_hour: int = Field(default=40, ge=1, le=500)
    research_global_daily_search_budget: int = Field(default=250, ge=1, le=5000)
    research_global_monthly_search_budget: int = Field(default=1000, ge=1, le=100000)

    # Phase 8: Security Guardrails, Rate Limiting & Runtime Reliability
    max_request_body_bytes: int = Field(default=1_048_576, ge=4096, le=20_971_520)
    guardrails_block_prompt_injection: bool = True
    guardrails_block_input_secrets: bool = True
    guardrails_minimize_external_llm_context: bool = True
    enable_pii_redaction: bool = True
    guardrails_redact_output_pii: bool = False
    rate_limit_enabled: bool = True
    rate_limit_fail_closed: bool = True
    rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)
    rate_limit_login_per_window: int = Field(default=20, ge=1, le=500)
    rate_limit_register_per_window: int = Field(default=15, ge=1, le=500)
    rate_limit_refresh_per_window: int = Field(default=30, ge=1, le=500)
    rate_limit_agent_per_window: int = Field(default=30, ge=1, le=500)
    rate_limit_research_per_window: int = Field(default=15, ge=1, le=200)
    rate_limit_upload_per_window: int = Field(default=20, ge=1, le=200)
    rate_limit_approval_per_window: int = Field(default=30, ge=1, le=200)
    rate_limit_eval_per_window: int = Field(default=30, ge=1, le=200)
    rate_limit_change_password_per_window: int = Field(default=10, ge=1, le=200)
    rate_limit_admin_user_per_window: int = Field(default=30, ge=1, le=500)
    trust_proxy_headers: bool = False
    trusted_proxy_ips: list[str] = Field(default_factory=lambda: ["127.0.0.1", "::1"])
    checkpoint_acquire_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    redis_operation_timeout_seconds: float = Field(default=3.0, ge=0.5, le=15.0)
    ai_readiness_wait_seconds: float = Field(default=2.0, ge=0.0, le=15.0)

    # Phase 9 Stage 1: Observability & optional Langfuse adapter (disabled by default)
    observability_enabled: bool = True
    observability_max_buffer_events: int = Field(default=500, ge=50, le=10000)
    observability_max_payload_chars: int = Field(default=2048, ge=256, le=16384)
    langfuse_enabled: bool = False
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    langfuse_include_text_payloads: bool = False
    langfuse_timeout_seconds: float = Field(default=3.0, ge=0.5, le=15.0)
    langfuse_max_queue_size: int = Field(default=256, ge=16, le=4096)
    langfuse_flush_interval_seconds: float = Field(default=2.0, ge=0.2, le=30.0)

    # Phase 9 Stage 3A/3B: Durable Telemetry Persistence & Evaluation Execution
    telemetry_persistence_enabled: bool = False
    telemetry_max_queue_size: int = Field(default=1000, ge=50, le=10000)
    telemetry_flush_interval_seconds: float = Field(default=1.0, ge=0.1, le=30.0)
    telemetry_flush_batch_size: int = Field(default=100, ge=10, le=1000)
    eval_max_concurrent_runs: int = Field(default=2, ge=1, le=8)
    eval_execution_timeout_seconds: float = Field(default=60.0, ge=5.0, le=600.0)
    eval_lease_seconds: int = Field(default=30, ge=10, le=300)
    eval_heartbeat_interval_seconds: float = Field(default=10.0, ge=2.0, le=60.0)

    @field_validator("trusted_proxy_ips", mode="before")
    @classmethod
    def parse_trusted_proxies(cls, value: Any) -> list[str]:
        """Accept JSON array or comma-separated IP/CIDR list."""
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("TRUSTED_PROXY_IPS JSON must be a list")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        raise ValueError("Invalid TRUSTED_PROXY_IPS format")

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
            import ipaddress
            from urllib.parse import urlparse

            if self.debug:
                raise ValueError("DEBUG must be false in production")
            if self.cookie_secure is False:
                raise ValueError("COOKIE_SECURE cannot be false in production")
            if "CHANGE_ME" in secret or secret.startswith("YOUR_"):
                raise ValueError("JWT_SECRET_KEY cannot use placeholder text in production")
            if not self.backend_cors_origins or "*" in self.backend_cors_origins:
                raise ValueError("Wildcard or empty CORS origins are forbidden in production")

            db_parsed = urlparse(self.database_url)
            db_pass = db_parsed.password or ""
            if not db_pass or "CHANGE_ME" in db_pass or db_pass.startswith("YOUR_"):
                raise ValueError(
                    "DATABASE_URL must use a strong non-placeholder password in production"
                )

            for label, raw_redis in (
                ("REDIS_URL", self.redis_url),
                ("CELERY_BROKER_URL", self.celery_broker_url),
                ("CELERY_RESULT_BACKEND", self.celery_result_backend),
            ):
                if raw_redis is None:
                    continue
                r_parsed = urlparse(raw_redis)
                r_pass = r_parsed.password or ""
                if (
                    r_parsed.scheme not in {"redis", "rediss"}
                    or not r_parsed.hostname
                    or not r_pass
                    or "CHANGE_ME" in r_pass
                    or r_pass.startswith("YOUR_")
                ):
                    raise ValueError(
                        f"{label} must specify authenticated Redis credentials in production"
                    )

            if self.trust_proxy_headers:
                if not self.trusted_proxy_ips:
                    raise ValueError(
                        "TRUSTED_PROXY_IPS cannot be empty when TRUST_PROXY_HEADERS is enabled"
                    )
                for entry in self.trusted_proxy_ips:
                    if entry in {"*", "0.0.0.0/0", "::/0"}:
                        raise ValueError("Overly broad TRUSTED_PROXY_IPS wildcard is forbidden")
                    try:
                        net = ipaddress.ip_network(entry, strict=False)
                        if net.prefixlen == 0:
                            raise ValueError("Overly broad TRUSTED_PROXY_IPS CIDR is forbidden")
                    except ValueError as exc:
                        raise ValueError(f"Invalid TRUSTED_PROXY_IPS entry: {entry}") from exc
        return self

    @property
    def is_public_registration_allowed(self) -> bool:
        """Return whether open employee self-registration is enabled."""
        if self.allow_public_registration is not None:
            return self.allow_public_registration
        return self.app_env != "production"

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
    def checkpoint_database_url(self) -> str:
        """Return standard libpq PostgreSQL URI for LangGraph AsyncPostgresSaver."""
        return self.database_url.replace("postgresql+psycopg://", "postgresql://", 1)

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
