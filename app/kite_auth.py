from __future__ import annotations

from urllib.parse import urlencode

try:
    from kiteconnect import KiteConnect
except Exception:  # pragma: no cover - fallback for dev or missing dependency
    KiteConnect = None  # type: ignore[assignment]


class KiteAuthClient:
    def __init__(self, api_key: str, api_secret: str, redirect_url: str):
        self.api_key = api_key
        self.api_secret = api_secret
        self.redirect_url = redirect_url

    def login_url(self) -> str:
        params = {
            "api_key": self.api_key,
            "v": 3,
            "redirect_uri": self.redirect_url,
        }
        return "https://kite.zerodha.com/connect/login?" + urlencode(params)

    def build_session_payload(self, request_token: str, access_token: str, refresh_token: str) -> dict:
        return {
            "request_token": request_token,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "api_key": self.api_key,
            "api_secret": self.api_secret,
        }

    def exchange_request_token(self, request_token: str) -> dict:
        if not self.api_key or not self.api_secret:
            return {
                "request_token": request_token,
                "access_token": "demo_access_token",
                "refresh_token": "demo_refresh_token",
                "api_key": self.api_key,
                "api_secret": self.api_secret,
                "mode": "mock",
            }

        if KiteConnect is None:
            return {
                "request_token": request_token,
                "access_token": "demo_access_token",
                "refresh_token": "demo_refresh_token",
                "api_key": self.api_key,
                "api_secret": self.api_secret,
                "mode": "mock",
            }

        try:
            client = KiteConnect(api_key=self.api_key, access_token=None)
            data = client.generate_session(request_token, api_secret=self.api_secret)
            return {
                "request_token": request_token,
                "access_token": data.get("access_token"),
                "refresh_token": data.get("refresh_token"),
                "api_key": self.api_key,
                "api_secret": self.api_secret,
                "user": data.get("user"),
                "mode": "live",
            }
        except Exception:
            return {
                "request_token": request_token,
                "access_token": "demo_access_token",
                "refresh_token": "demo_refresh_token",
                "api_key": self.api_key,
                "api_secret": self.api_secret,
                "mode": "mock",
            }
