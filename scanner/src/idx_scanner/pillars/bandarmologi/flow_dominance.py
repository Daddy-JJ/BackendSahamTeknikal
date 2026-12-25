"""Bandarmologi sub-module 1: Multi-horizon Flow, Dominance & Unified Quadrant."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from idx_scanner.contracts import finite_or_none

DOMINANCE_NEUTRAL_THRESHOLD = 0.05


def classify_market_dominance(
    foreign_net: float | None, trade_value: float | None
) -> tuple[str | None, float | None, str | None]:
    fn = finite_or_none(foreign_net)
    tv = finite_or_none(trade_value)
    if fn is None:
        return None, None, "no_foreign_flow"
    if tv is None or tv <= 0:
        return None, None, "no_turnover"
    ratio = fn / tv
    if abs(ratio) < DOMINANCE_NEUTRAL_THRESHOLD:
        regime = "NETRAL"
    elif ratio > 0:
        regime = "FOREIGN"
    else:
        regime = "DOMESTIC"
    return regime, round(ratio * 100.0, 1), None


def classify_wyckoff_quadrant(price_change_pct: float | None, net_flow: float | None) -> str | None:
    chg = finite_or_none(price_change_pct)
    flow = finite_or_none(net_flow)
    if chg is None or flow is None:
        return None
    if chg >= 0:
        return "markup_akumulasi" if flow > 0 else "markup_distribusi"
    return "markdown_akumulasi" if flow > 0 else "markdown_distribusi"


def compute_flow_summary(
    daily_series: Sequence[Mapping[str, Any]],
    *,
    price_change_pct: float | None = None,
    latest_turnover: float | None = None,
) -> dict[str, Any]:
    """Compute explicitly-keyed 1D/3D/5D/10D/21D/63D flows with zero implicit fallback cloning."""
    ordered = sorted(daily_series, key=lambda r: str(r.get("date") or ""))

    def window_sum(n: int, key: str) -> float | None:
        if len(ordered) < n:
            return None
        vals = [finite_or_none(r.get(key)) for r in ordered[-n:]]
        clean = [v for v in vals if v is not None]
        # Require >=80% valid session coverage (never treat 1/21 non-null as a full 21D sum)
        min_obs = max(1, int((n * 0.8) + 0.9999)) if n > 1 else 1
        return round(sum(clean)) if len(clean) >= min_obs else None

    def buy_ratio(n: int) -> float | None:
        if len(ordered) < n:
            return None
        vals = [finite_or_none(r.get("smart_net")) for r in ordered[-n:]]
        valid = [v for v in vals if v is not None]
        min_obs = max(1, int((n * 0.8) + 0.9999)) if n > 1 else 1
        if len(valid) < min_obs:
            return None
        pos = sum(1 for v in valid if v > 0)
        return round((pos / len(valid)) * 100.0, 1)

    streak = 0
    if ordered:
        last_val = finite_or_none(ordered[-1].get("smart_net"))
        if last_val is not None and last_val != 0:
            sign = 1 if last_val > 0 else -1
            for r in reversed(ordered):
                v = finite_or_none(r.get("smart_net"))
                if v is None:
                    break
                if (sign > 0 and v > 0) or (sign < 0 and v < 0):
                    streak += sign
                else:
                    break

    fn1 = window_sum(1, "foreign_net")
    net1 = window_sum(1, "smart_net")
    dominance, _, _ = classify_market_dominance(fn1, latest_turnover)
    quadrant = classify_wyckoff_quadrant(price_change_pct, net1)

    return {
        "net1d": net1,
        "net3d": window_sum(3, "smart_net"),
        "net5d": window_sum(5, "smart_net"),
        "net10d": window_sum(10, "smart_net"),
        "net21d": window_sum(21, "smart_net"),
        "net63d": window_sum(63, "smart_net"),
        "foreignNet1d": fn1,
        "foreignNet5d": window_sum(5, "foreign_net"),
        "dominanceRegime": dominance,
        "quadrant": quadrant,
        "streakDays": streak if ordered else None,
        "buyDayRatio5d": buy_ratio(5),
        "buyDayRatio10d": buy_ratio(10),
        "buyDayRatio63d": buy_ratio(63),
    }
