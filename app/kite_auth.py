from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken

try:
    from kiteconnect import KiteConnect
except Exception:  # pragma: no cover - fallback for dev or missing dependency
    KiteConnect = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class KiteAuthError(RuntimeError):
    """Raised when live Kite authentication cannot be completed."""


def encrypt_session(payload: Dict[str, Any], key: str) -> str:
    """Encrypt a Kite session payload with a URL-safe base64 Fernet key."""
    if not key:
        raise KiteAuthError("Missing KITE_SESSION_ENC_KEY for session encryption")
    fernet = Fernet(key.encode("ascii"))
    serialized = json.dumps(payload, default=str).encode("utf-8")
    return fernet.encrypt(serialized).decode("ascii")


def decrypt_session(token: str, key: str) -> Dict[str, Any]:
    """Decrypt a Fernet-encrypted Kite session payload."""
    if not key:
        raise KiteAuthError("Missing KITE_SESSION_ENC_KEY for session decryption")
    fernet = Fernet(key.encode("ascii"))
    try:
        raw = fernet.decrypt(token.encode("ascii"))
    except InvalidToken as exc:
        raise KiteAuthError("Invalid or rotated Kite session encryption key") from exc
    return json.loads(raw.decode("utf-8"))


def public_session_summary(payload: Dict[str, Any], *, persisted: bool = False) -> Dict[str, Any]:
    """Build a secret-free HTTP-safe summary of a Kite session."""
    return {
        "status": "session_created",
        "mode": payload.get("mode"),
        "request_token": payload.get("request_token"),
        "user_id": payload.get("user_id"),
        "session_persisted": persisted,
    }


class KiteAuthClient:
    def __init__(
        self,
        api_key: str,
        api_secret: str,
        redirect_url: str,
        *,
        allow_mock_auth: bool = False,
    ):
        self.api_key = api_key
        self.api_secret = api_secret
        self.redirect_url = redirect_url
        self.allow_mock_auth = allow_mock_auth

    def login_url(self) -> str:
        params = {
            "api_key": self.api_key,
            "v": 3,
            "redirect_uri": self.redirect_url,
        }
        return "https://kite.zerodha.com/connect/login?" + urlencode(params)

    def build_session_payload(
        self,
        request_token: str,
        access_token: str,
        refresh_token: str = "",
        *,
        user_id: str | None = None,
        mode: str = "live",
    ) -> dict[str, Any]:
        return {
            "request_token": request_token,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "api_key": self.api_key,
            "user_id": user_id,
            "mode": mode,
            "login_ts": datetime.now(timezone.utc).isoformat(),
        }

    def exchange_request_token(self, request_token: str) -> dict[str, Any]:
        if not self.api_key or not self.api_secret:
            if self.allow_mock_auth:
                return self.build_session_payload(
                    request_token=request_token,
                    access_token="demo_access_token",
                    refresh_token="demo_refresh_token",
                    user_id="DEMO_USER",
                    mode="mock",
                )
            raise KiteAuthError("Missing KITE_API_KEY or KITE_API_SECRET for live Kite auth")

        if KiteConnect is None:
            if self.allow_mock_auth:
                return self.build_session_payload(
                    request_token=request_token,
                    access_token="demo_access_token",
                    refresh_token="demo_refresh_token",
                    user_id="DEMO_USER",
                    mode="mock",
                )
            raise KiteAuthError("kiteconnect SDK is not installed")

        try:
            client = KiteConnect(api_key=self.api_key, access_token=None)
            data = client.generate_session(request_token, api_secret=self.api_secret)
            return self.build_session_payload(
                request_token=request_token,
                access_token=str(data.get("access_token") or ""),
                refresh_token=str(data.get("refresh_token") or ""),
                user_id=data.get("user_id") or data.get("user"),
                mode="live",
            )
        except Exception as exc:
            logger.exception("Kite generate_session failed for request_token=%s", request_token[:6])
            if self.allow_mock_auth:
                return self.build_session_payload(
                    request_token=request_token,
                    access_token="demo_access_token",
                    refresh_token="demo_refresh_token",
                    user_id="DEMO_USER",
                    mode="mock",
                )
            raise KiteAuthError(f"Kite session exchange failed: {exc}") from exc
