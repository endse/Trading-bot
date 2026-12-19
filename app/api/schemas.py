from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Generic, Optional, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class APIError(BaseModel):
    code: str
    message: str
    details: Any = None


class APIMeta(BaseModel):
    request_id: str
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    next_cursor: Optional[str] = None
    has_more: Optional[bool] = None


class APIResponse(BaseModel, Generic[T]):
    success: bool
    data: Optional[T] = None
    meta: APIMeta
    error: Optional[APIError] = None


class APIAppError(Exception):
    """Structured API domain error mapped cleanly by app exception handlers."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: Any = None,
        headers: Optional[Dict[str, str]] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers or {}
