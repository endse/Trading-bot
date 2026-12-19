from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict

from app.storage import RedisStateStore
from app.time_utils import ensure_utc

logger = logging.getLogger(__name__)

KILLSWITCH_KEY = "harness:killswitch:global"
KILLSWITCH_META_KEY = "harness:killswitch:meta"


class KillSwitchController:
    """Atomic global kill-switch backed by Redis (`harness:killswitch:global`).

    When ``fail_closed_on_redis_error=True`` (used in live/shadow safety guards),
    any unreachable Redis store or read error reports the kill-switch as ACTIVE.
    """

    def __init__(
        self,
        redis_store: RedisStateStore | None = None,
        *,
        fail_closed_on_redis_error: bool = False,
    ) -> None:
        self._redis = redis_store
        self.fail_closed_on_redis_error = fail_closed_on_redis_error
        self._active: bool = False
        self._reason: str = "Normal operation"
        self._source: str = "operator"
        self._updated_at: str | None = None
        self._fail_closed_triggered: bool = False

    def _now_iso(self, ts: datetime | None) -> str:
        return ensure_utc(ts).isoformat() if ts is not None else datetime.now(timezone.utc).isoformat()

    def _read_redis_flag(self) -> tuple[str | None, bool]:
        """Return (raw_flag, redis_error_occurred)."""
        if self._redis is None:
            return None, self.fail_closed_on_redis_error
        try:
            if not self._redis.ping():
                return None, True
            raw = self._redis.get_raw(KILLSWITCH_KEY)
            return raw, False
        except Exception as exc:
            logger.warning("KillSwitch Redis read failed: %s", exc)
            return None, True

    def is_active(self) -> bool:
        if self._active:
            return True
        raw_flag, redis_err = self._read_redis_flag()
        if redis_err and self.fail_closed_on_redis_error:
            self._fail_closed_triggered = True
            return True
        self._fail_closed_triggered = False
        if raw_flag == "1":
            return True
        return False

    def activate(
        self,
        reason: str,
        *,
        triggered_by: str = "system",
        ts: datetime | None = None,
    ) -> Dict[str, Any]:
        updated = self._now_iso(ts)
        clean_reason = (reason or "Emergency halt").strip()[:200]
        self._active = True
        self._reason = clean_reason
        self._source = triggered_by
        self._updated_at = updated
        meta = {
            "active": True,
            "reason": clean_reason,
            "source": triggered_by,
            "updated_at": updated,
        }
        if self._redis is not None:
            try:
                self._redis.set_raw(KILLSWITCH_KEY, "1")
                self._redis.set_state(KILLSWITCH_META_KEY, meta)
            except Exception as exc:
                logger.warning("KillSwitch Redis activate write failed: %s", exc)
        return self.status()

    def reset(
        self,
        reason: str = "Operator reset",
        *,
        triggered_by: str = "operator",
        ts: datetime | None = None,
    ) -> Dict[str, Any]:
        updated = self._now_iso(ts)
        clean_reason = (reason or "Operator reset").strip()[:200]
        self._active = False
        self._reason = clean_reason
        self._source = triggered_by
        self._updated_at = updated
        self._fail_closed_triggered = False
        meta = {
            "active": False,
            "reason": clean_reason,
            "source": triggered_by,
            "updated_at": updated,
        }
        if self._redis is not None:
            try:
                self._redis.set_raw(KILLSWITCH_KEY, "0")
                self._redis.set_state(KILLSWITCH_META_KEY, meta)
            except Exception as exc:
                logger.warning("KillSwitch Redis reset write failed: %s", exc)
        return self.status()

    def status(self) -> Dict[str, Any]:
        active = self.is_active()
        reason = self._reason
        source = self._source
        updated_at = self._updated_at

        if self._fail_closed_triggered and not self._active:
            reason = "Redis unreachable — fail-closed kill-switch engaged"
            source = "fail_closed"
        elif self._redis is not None:
            try:
                if self._redis.ping():
                    meta = self._redis.get_state(KILLSWITCH_META_KEY)
                    if isinstance(meta, dict):
                        if not self._active and active:
                            reason = str(meta.get("reason") or reason)
                            source = str(meta.get("source") or source)
                            updated_at = meta.get("updated_at") or updated_at
                        elif self._updated_at is None and meta.get("updated_at"):
                            reason = str(meta.get("reason") or reason)
                            source = str(meta.get("source") or source)
                            updated_at = meta.get("updated_at")
            except Exception:
                pass

        return {
            "active": active,
            "reason": reason,
            "source": source,
            "updated_at": updated_at,
            "fail_closed_triggered": self._fail_closed_triggered,
        }
