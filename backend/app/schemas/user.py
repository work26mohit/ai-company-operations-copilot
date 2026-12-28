"""User request and response schemas."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.core.security import validate_password_policy
from app.models.user import UserRole


class UserRead(BaseModel):
    """Safe public representation of a user account (never includes password hash)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str
    role: UserRole
    is_active: bool
    must_change_password: bool = False
    created_at: datetime
    updated_at: datetime


class UserListResponse(BaseModel):
    """Paginated list of users for administrative views."""

    items: list[UserRead]
    total: int


class AdminUserListResponse(BaseModel):
    """Paginated employee/user management response for administrators."""

    items: list[UserRead]
    total: int
    limit: int
    offset: int


class AdminCreateEmployeeRequest(BaseModel):
    """Administrator payload for provisioning an employee account."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=120)
    email: EmailStr
    temporary_password: str = Field(..., min_length=8, max_length=128)
    confirm_temporary_password: str = Field(..., min_length=8, max_length=128)
    must_change_password: bool = True

    @field_validator("full_name")
    @classmethod
    def normalize_full_name(cls, value: str) -> str:
        """Trim whitespace and reject blank display names."""
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise ValueError("Full name must be at least 2 characters")
        return cleaned

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        """Normalize email address to trimmed lowercase."""
        return str(value).strip().lower()

    @field_validator("temporary_password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        """Enforce baseline platform password strength on temporary credentials."""
        return validate_password_policy(value)

    @model_validator(mode="after")
    def validate_password_match(self) -> "AdminCreateEmployeeRequest":
        """Require matching temporary password confirmation."""
        if self.temporary_password != self.confirm_temporary_password:
            raise ValueError("Temporary password confirmation does not match")
        return self


class AdminUserStatusUpdateRequest(BaseModel):
    """Administrator payload to activate or deactivate an employee account."""

    model_config = ConfigDict(extra="forbid")

    is_active: bool


class AdminResetPasswordRequest(BaseModel):
    """Administrator payload to reset an employee password with step-up verification."""

    model_config = ConfigDict(extra="forbid")

    admin_current_password: str = Field(..., min_length=1, max_length=128)
    new_temporary_password: str = Field(..., min_length=8, max_length=128)
    confirm_temporary_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_temporary_password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        """Enforce platform password policy on temporary reset passwords."""
        return validate_password_policy(value)

    @model_validator(mode="after")
    def validate_password_match(self) -> "AdminResetPasswordRequest":
        """Require matching temporary password confirmation."""
        if self.new_temporary_password != self.confirm_temporary_password:
            raise ValueError("Temporary password confirmation does not match")
        return self


class AdminResetPasswordResponse(BaseModel):
    """Safe confirmation returned after resetting an employee's temporary password."""

    message: str
    user: UserRead
