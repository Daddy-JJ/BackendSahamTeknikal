"""Bandarmologi sub-module 2: Position 21D, Net Tilt & Absorption Scenario (R1/MAX).

IMPORTANT: R1/MAX are absorption SCENARIOS ONLY — never Trading Plan TP/BUY signals.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from idx_scanner.contracts import finite_or_none
from idx_scanner.shared import get_broker_info, round_tick


def classify_cost_zone(cost_gap_pct: float | None) -> str | None:
    gap = finite_or_none(cost_gap_pct)
    if gap is None:
        return None
    if gap < -2.0:
        return "DISKON_UNDERWATER"
    if gap <= 5.0:
        return "IDEAL"
    if gap <= 12.0:
        return "TERKEJAR"
    return "OVEREXTENDED"


def compute_net_tilt(top_buy_vals: Sequence[float], top_sell_abs_vals: Sequence[float]) -> float | None:
    """Two-sided conservation guard: imbalance > 65% marks tilt unavailable."""
    tb = sum(max(0.0, float(v)) for v in top_buy_vals)
    ts = sum(max(0.0, float(v)) for v in top_sell_abs_vals)
    denom = tb + ts
    if denom <= 0:
        return None
    imbalance = abs(tb - ts) / denom
    if imbalance > 0.65:
        return None
    return round((tb - ts) / denom, 3)


def compute_projection_scenario_only(
    *,
    leader_net_cost: float | None,
    close: float | None,
    atr14: float | None,
) -> dict[str, Any]:
    """ATR-capped R1/MAX absorption scenario map (NEVER used as Trade Plan TP/BUY)."""
    cost = finite_or_none(leader_net_cost)
    px = finite_or_none(close)
    atr = finite_or_none(atr14)
    flags: list[str] = []
    if cost is None or cost <= 0 or px is None or px <= 0:
        return {"valid": False, "r1": None, "max": None, "flags": ["NO_LEADER_COST"]}

    premium = max(cost * 0.05, atr if atr and atr > 0 else 0.0)
    if atr is None or atr <= 0:
        flags.append("ATR_UNAVAILABLE_PREMIUM_BASE_ONLY")

    raw_r1 = cost + premium
    raw_max = cost + premium * 1.6
    if atr and atr > 0:
        raw_r1 = min(raw_r1, cost + 2.0 * atr, px + 3.0 * atr)
        raw_max = min(raw_max, cost + 3.0 * atr, px + 5.0 * atr)

    r1 = round_tick(raw_r1, "down")
    mx = round_tick(raw_max, "down")
    if r1 is None or r1 <= px:
        flags.append("R1_BELOW_MARKET")
        r1 = None
    if mx is None or mx <= px or (r1 is not None and mx < r1):
        flags.append("MAX_BELOW_MARKET")
        mx = None
    if px < cost:
        flags.append("BANDAR_UNDERWATER")
    elif ((px - cost) / cost) * 100.0 > 12.0:
        flags.append("PRICE_ABOVE_BANDAR_COST")

    return {"valid": r1 is not None, "r1": r1, "max": mx, "flags": flags}


def build_position_21d_summary(
    *,
    sessions_observed: int,
    leader_row: Mapping[str, Any] | None,
    total_window_volume_lots: float | None,
    close: float | None,
    atr14: float | None,
    top5_net_tilt: float | None = None,
    flow_pulse_phase: str = "UNAVAILABLE",
) -> dict[str, Any]:
    if sessions_observed <= 0:
        return {
            "status": "no_data",
            "leaderCode": None,
            "leaderName": None,
            "leaderCategory": None,
            "leaderNetCost": None,
            "leaderNetLot": None,
            "leaderSharePct": None,
            "costGapPct": None,
            "costZone": None,
            "top5NetTilt": top5_net_tilt,
            "flowPulsePhase": "UNAVAILABLE",
            "projectionScenarioOnly": None,
        }

    status = "mature" if sessions_observed >= 21 else "histori_singkat"
    if not leader_row:
        return {
            "status": status,
            "leaderCode": None,
            "leaderName": None,
            "leaderCategory": None,
            "leaderNetCost": None,
            "leaderNetLot": None,
            "leaderSharePct": None,
            "costGapPct": None,
            "costZone": None,
            "top5NetTilt": top5_net_tilt,
            "flowPulsePhase": flow_pulse_phase,
            "projectionScenarioOnly": None,
        }

    code = str(leader_row.get("broker_code") or leader_row.get("code") or "").upper()
    info = get_broker_info(code)
    net_lot = finite_or_none(leader_row.get("net_lot"))
    gross_lot = finite_or_none(leader_row.get("gross_lot"))
    net_cost = finite_or_none(leader_row.get("net_cost"))
    # Guard net cost against churning/market-maker brokers (require gross_lot!)
    if gross_lot is None or gross_lot <= 0 or net_lot is None or abs(net_lot) < 0.10 * gross_lot:
        net_cost = None

    win_vol = finite_or_none(total_window_volume_lots)
    share_pct = round((net_lot / win_vol) * 100.0, 2) if (net_lot and win_vol and win_vol > 0) else None
    px = finite_or_none(close)
    cost_gap = round(((px - net_cost) / net_cost) * 100.0, 2) if (px and net_cost and net_cost > 0) else None

    return {
        "status": status,
        "leaderCode": code or None,
        "leaderName": info["name"],
        "leaderCategory": info["category"],
        "leaderNetCost": round_tick(net_cost, "nearest") if net_cost else None,
        "leaderNetLot": round(net_lot) if net_lot is not None else None,
        "leaderSharePct": share_pct,
        "costGapPct": cost_gap,
        "costZone": classify_cost_zone(cost_gap),
        "top5NetTilt": top5_net_tilt,
        "flowPulsePhase": flow_pulse_phase,
        "projectionScenarioOnly": compute_projection_scenario_only(
            leader_net_cost=net_cost, close=px, atr14=atr14
        ),
    }
