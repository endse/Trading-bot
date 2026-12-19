from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.adapters import KiteFeedWatchdog, KiteMarketDataAdapter
from app.risk.kill_switch import KillSwitchController


class _FakeWS:
    def __init__(self) -> None:
        self.connect_calls = 0
        self.subscribed: list[int] = []
        self.modes: list[tuple[str, list[int]]] = []
        self.MODE_FULL = "full"

    def subscribe(self, tokens):
        self.subscribed = list(tokens)

    def set_mode(self, mode, tokens):
        self.modes.append((mode, list(tokens)))

    def connect(self, threaded=False):
        del threaded
        self.connect_calls += 1


def test_adapter_telemetry_drop_counter_and_watchdog_reconnect_halt():
    now_ref = [datetime(2026, 12, 21, 3, 45, tzinfo=timezone.utc)]
    adapter = KiteMarketDataAdapter(
        api_key="k",
        access_token="t",
        instrument_lookup={738561: "RELIANCE"},
        max_queue_size=2,
        stale_threshold_seconds=30,
        clock=lambda: now_ref[0],
    )
    fake_ws = _FakeWS()
    adapter.ws = fake_ws
    adapter.symbol_names = ["RELIANCE"]

    statuses: list[str] = []
    adapter.set_status_handler(lambda snap: statuses.append(snap["status"]))
    ks = KillSwitchController()
    watchdog = KiteFeedWatchdog(
        adapter,
        kill_switch=ks,
        stale_threshold_seconds=30,
        max_reconnect_failures=3,
        clock=lambda: now_ref[0],
    )

    # Connect resets attempts and reports FRESH
    adapter._on_connect(fake_ws, {})
    assert adapter.connected is True
    assert adapter.reconnect_attempts == 0
    assert adapter.health_snapshot()["status"] == "FRESH"
    assert statuses[-1] == "FRESH"

    # Queue saturation counts dropped_packets accurately
    raw_tick = {
        "instrument_token": 738561,
        "last_price": 1500.0,
        "volume_traded": 100,
        "exchange_timestamp": now_ref[0],
    }
    adapter._on_ticks(fake_ws, [raw_tick, {**raw_tick, "volume_traded": 110}, {**raw_tick, "volume_traded": 120}])
    assert adapter.dropped_packets == 1
    assert adapter.tick_queue.qsize() == 2

    # Advance >30s without ticks -> STALE -> watchdog triggers reconnect
    now_ref[0] = now_ref[0] + timedelta(seconds=45)
    stale_check = watchdog.check_health()
    assert stale_check["status"] == "STALE"
    assert stale_check["watchdog_action"] == "RECONNECT_REQUESTED"
    assert fake_ws.connect_calls == 1

    # Simulate exhausted reconnect attempts -> activates kill switch
    adapter._on_error(fake_ws, 1006, "Abnormal closure")
    adapter._on_reconnect(fake_ws, 1)
    adapter._on_reconnect(fake_ws, 2)
    adapter._on_reconnect(fake_ws, 3)
    halt_check = watchdog.check_health()
    assert halt_check["status"] == "DISCONNECTED"
    assert halt_check["watchdog_action"] == "RECONNECT_EXHAUSTED_HALT"
    assert ks.is_active() is True
    assert "exhausted" in ks.status()["reason"].lower()

    # Reconnect clears attempts and restores FRESH status
    adapter._on_connect(fake_ws, {})
    assert adapter.connected is True
    assert adapter.reconnect_attempts == 0
    assert adapter.last_error is None
