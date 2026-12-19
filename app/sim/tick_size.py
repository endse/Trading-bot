from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Literal, Mapping

PriceLike = Decimal | int | float | str
QuantizeSide = Literal["BUY", "SELL", "NEAREST"]

# Effective April 15, 2025 (reviewed monthly by NSE and active throughout 2026).
NSE_EQUITY_TICK_TIERS: tuple[tuple[Decimal | None, Decimal], ...] = (
    (Decimal("250"), Decimal("0.01")),
    (Decimal("1000"), Decimal("0.05")),
    (Decimal("5000"), Decimal("0.10")),
    (Decimal("10000"), Decimal("0.50")),
    (Decimal("20000"), Decimal("1.00")),
    (None, Decimal("5.00")),
)

INDEX_OPTION_TICK_SIZE = Decimal("0.05")


def to_decimal(value: PriceLike) -> Decimal:
    """Convert a numeric or string value to Decimal without binary-float drift."""
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, bool):
        raise ValueError("Boolean values are not valid monetary prices")
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        result = Decimal(str(value))
    elif isinstance(value, str):
        try:
            result = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal value: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported decimal input type: {type(value).__name__}")

    if not result.is_finite():
        raise ValueError(f"Price/tick value must be finite, got {value!r}")
    return result


def tick_size_for_price(price: PriceLike, *, instrument_type: str = "EQ") -> Decimal:
    """Return the Apr-2025/2026 NSE price-tiered tick size for a reference price.

    Boundaries:
      - ``< 250`` -> ``0.01``
      - ``250 <= price <= 1000`` -> ``0.05``
      - ``1000 < price <= 5000`` -> ``0.10``
      - ``5000 < price <= 10000`` -> ``0.50``
      - ``10000 < price <= 20000`` -> ``1.00``
      - ``> 20000`` -> ``5.00``
    Index options retain ``0.05``.
    """
    if instrument_type.upper() == "OPTIDX":
        return INDEX_OPTION_TICK_SIZE

    ref_price = to_decimal(price)
    if ref_price <= Decimal("0"):
        raise ValueError(f"Reference price must be positive, got {ref_price}")

    if ref_price < Decimal("250"):
        return Decimal("0.01")
    for upper_bound, tick in NSE_EQUITY_TICK_TIERS[1:]:
        if upper_bound is None or ref_price <= upper_bound:
            return tick
    return Decimal("5.00")


def resolve_tick_size(
    symbol: str,
    ref_price: PriceLike,
    *,
    tick_overrides: Mapping[str, PriceLike] | None = None,
    instrument_type: str = "EQ",
) -> Decimal:
    """Resolve authoritative tick size from daily ``/instruments`` overrides or band fallback."""
    sym = symbol.strip().upper()
    if tick_overrides and sym in tick_overrides:
        override = to_decimal(tick_overrides[sym])
        if override <= Decimal("0"):
            raise ValueError(f"Override tick size for {sym} must be positive, got {override}")
        return override
    return tick_size_for_price(ref_price, instrument_type=instrument_type)


def quantize_price(
    price: PriceLike,
    *,
    tick_size: PriceLike | None = None,
    side: QuantizeSide = "NEAREST",
    instrument_type: str = "EQ",
) -> Decimal:
    """Snap a price onto a valid NSE tick grid using exact Decimal arithmetic.

    Passive BUY rounds down (``ROUND_FLOOR``), passive SELL rounds up (``ROUND_CEILING``),
    and ``NEAREST`` uses ``ROUND_HALF_UP``.
    """
    raw_price = to_decimal(price)
    if raw_price <= Decimal("0"):
        raise ValueError(f"Order price must be positive, got {raw_price}")

    tick = (
        tick_size_for_price(raw_price, instrument_type=instrument_type)
        if tick_size is None
        else to_decimal(tick_size)
    )
    if tick <= Decimal("0"):
        raise ValueError(f"Tick size must be positive, got {tick}")

    if side == "BUY":
        rounding = ROUND_FLOOR
    elif side == "SELL":
        rounding = ROUND_CEILING
    elif side == "NEAREST":
        rounding = ROUND_HALF_UP
    else:
        raise ValueError(f"Unsupported quantization side: {side!r}")

    steps = (raw_price / tick).to_integral_value(rounding=rounding)
    quantized = (steps * tick).quantize(tick)
    if quantized <= Decimal("0"):
        raise ValueError(f"Quantized price must remain positive (got {quantized} from {raw_price} @ tick {tick})")
    return quantized


def is_valid_tick_price(price: PriceLike, tick_size: PriceLike) -> bool:
    """Return True iff ``price`` is strictly positive and an exact multiple of ``tick_size``."""
    try:
        dec_price = to_decimal(price)
        dec_tick = to_decimal(tick_size)
    except ValueError:
        return False
    if dec_price <= Decimal("0") or dec_tick <= Decimal("0"):
        return False
    return (dec_price % dec_tick) == Decimal("0")
