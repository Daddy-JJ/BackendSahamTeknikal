"""Canonical IDX price fraction (tick size), guarded rounding & ARA/ARB helper."""
from __future__ import annotations

from math import ceil, floor, isfinite
from typing import Literal

TICK_BANDS: tuple[tuple[float, int], ...] = (
    (200.0, 1),
    (500.0, 2),
    (2000.0, 5),
    (5000.0, 10),
)
TICK_ABOVE_5000 = 25


def tick_size(price: float) -> int:
    """Return IDX regular-board tick size in Rupiah for a positive price."""
    for upper, tick in TICK_BANDS:
        if price < upper:
            return tick
    return TICK_ABOVE_5000


def round_tick(
    price: float | None,
    direction: Literal["nearest", "up", "down"] = "nearest",
    _depth: int = 0,
) -> int | None:
    """Snap price to a legal IDX tick with cross-band recursion guard."""
    if price is None or not isfinite(price) or price <= 0:
        return None
    if _depth > 3:
        return max(1, int(round(price)))

    t = tick_size(price)
    if direction == "up":
        snapped = int(ceil((price - 1e-9) / t) * t)
    elif direction == "down":
        snapped = int(floor((price + 1e-9) / t) * t)
    else:
        snapped = int(round(price / t) * t)

    snapped = max(1, snapped)
    # Re-snap if rounding crossed into a different tick band (e.g., 199.6 -> 200 or 4996 -> 5000)
    if tick_size(snapped) != t:
        return round_tick(float(snapped), direction=direction, _depth=_depth + 1)
    return snapped


def compute_ara_arb(prev_close: float | None, arb_pct: float = 0.15) -> dict[str, int | float | None]:
    """Compute next-session IDX regular-board symmetrical/configured ARA & ARB bounds.

    ARA tiers (BEI): <200 -> 35%, 200..5000 -> 25%, >5000 -> 20%.
    Default arb_pct = 0.15 (configurable for asymmetric IDX policy periods).
    """
    if prev_close is None or not isfinite(prev_close) or prev_close <= 0:
        return {"ara": None, "arb": None, "ara_pct": None, "arb_pct": None}
    if prev_close <= 200:
        ara_pct = 0.35
    elif prev_close <= 5000:
        ara_pct = 0.25
    else:
        ara_pct = 0.20

    ara = round_tick(prev_close * (1.0 + ara_pct), direction="down")
    arb_floor = 50.0 if prev_close >= 50.0 else 1.0
    raw_arb = max(arb_floor, prev_close * (1.0 - abs(arb_pct)))
    arb = round_tick(raw_arb, direction="up")
    return {
        "ara": ara,
        "arb": arb,
        "ara_pct": round(ara_pct * 100.0, 1),
        "arb_pct": round(-abs(arb_pct) * 100.0, 1),
    }
