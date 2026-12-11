"""Cryptographic security utilities: Argon2id password hashing, JWT, refresh & CSRF tokens."""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from jwt import InvalidTokenError
from pwdlib import PasswordHash

from app.core.config import Settings
from app.core.exceptions import AuthenticationError

_password_hasher = PasswordHash.recommended()
# Precomputed dummy Argon2id hash used to equalize login timing when an email does not exist.
_DUMMY_PASSWORD_HASH = _password_hasher.hash("dummy-timing-equalization-password-000")


@dataclass(frozen=True)
class TokenPayload:
    """Decoded and validated JWT access token claims."""

    user_id: uuid.UUID
    role: str
    jti: str
    expires_at: datetime


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against a stored Argon2id hash."""
    return _password_hasher.verify(plain_password, hashed_password)


def verify_dummy_password(plain_password: str) -> None:
    """Execute a dummy password check to mitigate user enumeration timing leaks."""
    _password_hasher.verify(plain_password, _DUMMY_PASSWORD_HASH)


def create_access_token(
    *,
    user_id: uuid.UUID,
    role: str,
    settings: Settings,
) -> tuple[str, int]:
    """Create a short-lived signed JWT access token and return (token, expires_in_seconds)."""
    now = datetime.now(UTC)
    expires_delta = timedelta(minutes=settings.jwt_access_token_expire_minutes)
    expires_at = now + expires_delta
    payload = {
        "sub": str(user_id),
        "role": role,
        "type": "access",
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return token, int(expires_delta.total_seconds())


def decode_access_token(token: str, settings: Settings) -> TokenPayload:
    """Validate JWT signature, expiry, and claims, returning a typed TokenPayload."""
    try:
        decoded = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "role", "type", "exp", "iat", "jti"]},
        )
    except InvalidTokenError as exc:
        raise AuthenticationError("Invalid or expired access token") from exc

    if decoded.get("type") != "access":
        raise AuthenticationError("Invalid token type")

    try:
        user_id = uuid.UUID(str(decoded["sub"]))
    except ValueError as exc:
        raise AuthenticationError("Invalid token subject") from exc

    role = str(decoded["role"])
    jti = str(decoded["jti"])
    expires_at = datetime.fromtimestamp(int(decoded["exp"]), tz=UTC)
    return TokenPayload(user_id=user_id, role=role, jti=jti, expires_at=expires_at)


def generate_refresh_token() -> str:
    """Generate a high-entropy opaque refresh token."""
    return secrets.token_urlsafe(48)


def hash_refresh_token(raw_token: str) -> str:
    """Hash a high-entropy refresh token using SHA-256 for safe DB storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    """Generate a random CSRF double-submit token."""
    return secrets.token_urlsafe(32)


def verify_csrf_tokens(cookie_token: str | None, header_token: str | None) -> bool:
    """Constant-time validation of double-submit CSRF cookie and header."""
    if not cookie_token or not header_token:
        return False
    return hmac.compare_digest(cookie_token, header_token)
