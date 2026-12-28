"""Authentication request and response schemas."""

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.security import validate_password_policy
from app.schemas.user import UserRead


def normalize_display_name(value: str) -> str:
    """Trim whitespace and reject blank display names."""
    cleaned = " ".join(value.split())
    if len(cleaned) < 2:
        raise ValueError("Full name must be at least 2 characters")
    return cleaned


class RegisterRequest(BaseModel):
    """Employee self-registration payload (role escalation fields strictly forbidden)."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    full_name: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("full_name")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        """Trim whitespace and reject blank display names."""
        return normalize_display_name(value)

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        """Enforce baseline password complexity (letters and digits)."""
        return validate_password_policy(value)


class LoginRequest(BaseModel):
    """User login credentials payload."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class AuthResponse(BaseModel):
    """Authentication response carrying short-lived access token and user profile."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    user: UserRead


class AuthConfigResponse(BaseModel):
    """Public authentication policy configuration exposed to UI routes."""

    public_registration_enabled: bool


class ChangePasswordRequest(BaseModel):
    """Authenticated self-service password change request."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_new_password_strength(cls, value: str) -> str:
        """Enforce consistent password complexity on new passwords."""
        return validate_password_policy(value)

    @model_validator(mode="after")
    def validate_confirmation_matches(self) -> "ChangePasswordRequest":
        """Ensure new password confirmation matches exactly."""
        if self.new_password != self.confirm_password:
            raise ValueError("Password confirmation does not match new password")
        return self
