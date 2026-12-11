"""Common API response schemas."""

from typing import Literal

from pydantic import BaseModel


class ErrorResponse(BaseModel):
    """Consistent safe error payload returned by exception handlers."""

    detail: str
    code: str
    request_id: str | None = None


class MessageResponse(BaseModel):
    """Generic status message response."""

    message: str


class DependencyHealth(BaseModel):
    """Availability status of an internal infrastructure dependency."""

    database: Literal["ok", "unavailable"]
    redis: Literal["ok", "unavailable"]


class HealthResponse(BaseModel):
    """Health check response without exposing internal secrets or URIs."""

    status: Literal["healthy", "unhealthy"]
    environment: str
    dependencies: DependencyHealth
