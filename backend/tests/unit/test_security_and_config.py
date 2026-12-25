"""Unit tests for configuration invariants, password hashing, JWTs, and log redaction."""

import json
import logging
import uuid
from typing import Any

import pytest
from app.core.config import Settings
from app.core.exceptions import AuthenticationError
from app.core.logging import JsonLogFormatter, correlation_id_ctx
from app.core.security import (
    create_access_token,
    decode_access_token,
    generate_csrf_token,
    hash_password,
    hash_refresh_token,
    verify_csrf_tokens,
    verify_dummy_password,
    verify_password,
    verify_password_and_update,
)
from app.security.rate_limiter import resolve_client_ip
from pydantic import ValidationError
from starlette.requests import Request


def test_password_hashing_and_verification() -> None:
    plain = "SecurePass123!"
    hashed = hash_password(plain)

    assert hashed != plain
    assert hashed.startswith("$argon2")
    assert verify_password(plain, hashed) is True
    assert verify_password("WrongPass123!", hashed) is False


def test_access_token_roundtrip_and_tampering_rejected() -> None:
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        redis_url="redis://localhost:6379/0",
        jwt_secret_key="unit-test-secret-key-with-more-than-32-characters",
    )
    user_id = uuid.uuid4()
    token, expires_in = create_access_token(user_id=user_id, role="employee", settings=settings)

    assert expires_in == 900
    payload = decode_access_token(token, settings)
    assert payload.user_id == user_id
    assert payload.role == "employee"

    tampered = f"{token[:-4]}xxxx"
    with pytest.raises(AuthenticationError):
        decode_access_token(tampered, settings)


def test_refresh_token_hashing_is_deterministic_and_non_plaintext() -> None:
    raw = "sample-random-token-value"
    digest = hash_refresh_token(raw)
    assert digest != raw
    assert len(digest) == 64
    assert digest == hash_refresh_token(raw)


def test_csrf_double_submit_comparison() -> None:
    token = generate_csrf_token()
    assert verify_csrf_tokens(token, token) is True
    assert verify_csrf_tokens(token, "wrong") is False
    assert verify_csrf_tokens(None, token) is False


def test_production_config_rejects_weak_defaults() -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            debug=True,
            database_url="postgresql+psycopg://u:p@localhost:5432/db",
            redis_url="redis://localhost:6379/0",
            jwt_secret_key="a" * 40,
            backend_cors_origins=["https://smartcopilot-ai.duckdns.org"],
        )

    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            debug=False,
            database_url="postgresql+psycopg://u:p@localhost:5432/db",
            redis_url="redis://localhost:6379/0",
            jwt_secret_key="a" * 40,
            backend_cors_origins=["*"],
        )

    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            debug=False,
            database_url="postgresql+psycopg://u:p@localhost:5432/db",
            redis_url="redis://localhost:6379/0",
            jwt_secret_key="short",
            backend_cors_origins=["https://smartcopilot-ai.duckdns.org"],
        )


def test_json_log_formatter_redacts_secrets() -> None:
    formatter = JsonLogFormatter()
    token = correlation_id_ctx.set("req-123")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Header Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig",
            args=(),
            exc_info=None,
        )
        record.password = "SuperSecret123"
        record.jwt_token = "raw-jwt"
        record.safe_field = "visible"

        formatted = json.loads(formatter.format(record))
        assert formatted["request_id"] == "req-123"
        assert formatted["password"] == "[REDACTED]"
        assert formatted["jwt_token"] == "[REDACTED]"
        assert formatted["safe_field"] == "visible"
        assert "eyJhbGciOiJIUzI1NiJ9" not in formatted["message"]
        assert "Bearer [REDACTED]" in formatted["message"]
    finally:
        correlation_id_ctx.reset(token)


def test_argon2_upgrade_from_legacy_64mib_parameters_and_lazy_dummy_verify() -> None:
    from argon2 import PasswordHasher

    legacy_hash = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4).hash(
        "LegacyPass123!"
    )
    ok_bad, new_bad = verify_password_and_update("WrongPass123!", legacy_hash)
    assert ok_bad is False
    assert new_bad is None

    ok_good, new_good = verify_password_and_update("LegacyPass123!", legacy_hash)
    assert ok_good is True
    assert new_good is not None
    assert "m=19456,t=2,p=1" in new_good
    assert verify_password("LegacyPass123!", new_good) is True

    # Upgraded hash needs no further re-hash
    ok_again, new_again = verify_password_and_update("LegacyPass123!", new_good)
    assert ok_again is True
    assert new_again is None


def test_production_config_rejects_missing_redis_auth_insecure_cookie_and_broad_proxies() -> None:
    base: dict[str, Any] = {
        "app_env": "production",
        "debug": False,
        "database_url": (
            "postgresql+psycopg://copilot_app:StrongProdPass123@postgres:5432/copilot_db_prod"
        ),
        "redis_url": "redis://:StrongRedisPass123@redis:6379/0",
        "jwt_secret_key": "x" * 48,
        "backend_cors_origins": ["https://smartcopilot-ai.duckdns.org"],
        "cookie_secure": True,
        "trust_proxy_headers": True,
        "trusted_proxy_ips": ["172.28.0.10"],
    }

    valid = Settings.model_validate(base)
    assert valid.is_cookie_secure is True
    assert valid.is_public_registration_allowed is False

    # Missing Redis password rejected
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "redis_url": "redis://redis:6379/0"})

    # Placeholder Redis password rejected
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "redis_url": "redis://:CHANGE_ME_REDIS@redis:6379/0"})

    # Unauthenticated Celery override rejected
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "celery_broker_url": "redis://redis:6379/0"})

    # Insecure cookie in production rejected
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "cookie_secure": False})

    # Placeholder DB password rejected
    with pytest.raises(ValidationError):
        Settings.model_validate(
            {
                **base,
                "database_url": (
                    "postgresql+psycopg://copilot_app:CHANGE_ME_DB@postgres:5432/copilot_db_prod"
                ),
            }
        )

    # Empty or wildcard trusted proxies rejected when TRUST_PROXY_HEADERS=true
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "trusted_proxy_ips": []})
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "trusted_proxy_ips": ["0.0.0.0/0"]})
    with pytest.raises(ValidationError):
        Settings.model_validate({**base, "trusted_proxy_ips": ["::/0"]})


def test_json_log_formatter_redacts_url_credentials() -> None:
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="app.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=(
            "Failed connecting redis://:S3cret%40Redis@redis:6379/0 and "
            "postgresql+psycopg://copilot_app:DbSecret99@postgres:5432/copilot_db_prod"
        ),
        args=(),
        exc_info=None,
    )
    formatted = json.loads(formatter.format(record))
    assert "S3cret" not in formatted["message"]
    assert "DbSecret99" not in formatted["message"]
    assert "redis://:[REDACTED]@redis:6379/0" in formatted["message"]
    assert (
        "postgresql+psycopg://copilot_app:[REDACTED]@postgres:5432/copilot_db_prod"
        in formatted["message"]
    )


def test_resolve_client_ip_trusted_proxy_and_spoofing_protection() -> None:
    def _req(peer: str, xff: str | None = None) -> Request:
        headers = [(b"x-forwarded-for", xff.encode("latin-1"))] if xff is not None else []
        return Request({"type": "http", "client": (peer, 12345), "headers": headers})

    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        redis_url="redis://:p@localhost:6379/1",
        jwt_secret_key="unit-test-secret-key-with-more-than-32-characters",
        trust_proxy_headers=True,
        trusted_proxy_ips=["172.28.0.10", "fd00:10::/64"],
    )

    # Direct trusted IPv4 proxy forwards real IPv4 client
    assert resolve_client_ip(_req("172.28.0.10", "203.0.113.5"), settings) == "203.0.113.5"

    # Spoofed leftmost X-Forwarded-For is ignored in favor of rightmost non-proxy hop
    assert (
        resolve_client_ip(_req("172.28.0.10", "1.2.3.4, 198.51.100.7, 172.28.0.10"), settings)
        == "198.51.100.7"
    )

    # Untrusted peer (even inside same bridge subnet) cannot spoof X-Forwarded-For
    assert resolve_client_ip(_req("172.28.0.99", "8.8.8.8"), settings) == "172.28.0.99"

    # IPv6 client behind trusted IPv4 proxy, and IPv4 client behind trusted IPv6 CIDR proxy
    assert resolve_client_ip(_req("172.28.0.10", "2001:0db8::0001"), settings) == "2001:db8::1"
    assert resolve_client_ip(_req("fd00:10::5", "198.51.100.42"), settings) == "198.51.100.42"

    # Malformed rightmost forwarded header falls back safely to peer IP
    assert resolve_client_ip(_req("172.28.0.10", "not-an-ip"), settings) == "172.28.0.10"
    assert resolve_client_ip(_req("172.28.0.10", "203.0.113.5, garbage"), settings) == "172.28.0.10"


    # Lazy dummy hash equalization executes without error
    verify_dummy_password("AnyPassword123!")
