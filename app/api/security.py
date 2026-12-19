from __future__ import annotations

import hmac
import time
from collections import deque
from threading import Lock
from typing import Callable, Deque, Dict

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.schemas import APIAppError
from app.config import Settings

bearer_scheme = HTTPBearer(auto_error=False)


class SlidingWindowRateLimiter:
    """Thread-safe 1-second sliding-window rate limiter per client key."""

    def __init__(self, limit_provider: Callable[[], int], window_seconds: float = 1.0):
        self._limit_provider = limit_provider
        self._window_seconds = window_seconds
        self._lock = Lock()
        self._buckets: Dict[str, Deque[float]] = {}

    def check(self, key: str) -> None:
        limit = max(1, int(self._limit_provider()))
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(self._window_seconds - (now - q[0])) + 1)
                raise APIAppError(
                    status_code=429,
                    code="RATE_LIMITED",
                    message=f"Rate limit exceeded ({limit} req/{self._window_seconds:.0f}s)",
                    headers={"Retry-After": str(retry_after)},
                )
            q.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


def verify_operator_bearer(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
    settings_obj: Settings,
) -> None:
    """Verify timing-safe Bearer authentication (fail-closed in prod)."""
    expected = (settings_obj.harness_admin_token or "").strip()
    if not expected:
        if settings_obj.app_env == "prod":
            raise APIAppError(
                status_code=401,
                code="AUTH_REQUIRED",
                message="Operator authentication is required in production",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return

    if credentials is None or not credentials.credentials:
        raise APIAppError(
            status_code=401,
            code="AUTH_REQUIRED",
            message="Missing Bearer authorization token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not hmac.compare_digest(credentials.credentials.encode("utf-8"), expected.encode("utf-8")):
        raise APIAppError(
            status_code=403,
            code="INVALID_TOKEN",
            message="Invalid operator bearer token",
        )


def make_auth_and_rate_limit_dep(
    settings_getter: Callable[[], Settings],
    rate_limiter: SlidingWindowRateLimiter,
):
    def _dep(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    ) -> None:
        verify_operator_bearer(request, credentials, settings_getter())
        client_host = request.client.host if request.client else "unknown"
        rate_limiter.check(f"{client_host}:{request.url.path}")

    return _dep
