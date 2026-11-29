"""
Smart Money Scoring (3 Factors) & IHSG Contributors / Draggers Calculator.

Smart Money 3 Factors:
1. Broker Accumulation: confidence >= 60% AND accumulation bias
2. Foreign Inflow: net foreign > 0
3. Bandarmology Alignment: broker trend aligns with price trend

Score Mapping:
  3/3 -> STRONG CONFIRMATION
  2/3 -> CONFIRMED
  1/3 -> PARTIAL
  0/3 -> NOT CONFIRMED
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from statistics import median
from typing import Any, Dict, List, Optional


def sector_to_slug(sector_name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", sector_name.lower().strip()).strip("-")
    return slug or "other"


def compute_smart_money_score(
    *,
    confidence_pct: Optional[float],
    broksum_label: Optional[str],
    accumulation_share_pct: Optional[float] = None,
    distribution_share_pct: Optional[float] = None,
    foreign_net_value: Optional[float] = None,
    price_change_pct: float = 0.0,
    smart_money_net: float = 0.0,
    bandar_value: Optional[float] = None,
    bandar_value_ma10: Optional[float] = None,
    close_price: float = 0.0,
    bandar_avg_cost: Optional[float] = None,
) -> Dict[str, Any]:
    """Compute exact 3-factor Smart Money Confirmation Score (0/3 .. 3/3)."""
    conf = float(confidence_pct or 0.0)
    lbl = str(broksum_label or "").upper()
    acc_pct = float(accumulation_share_pct or 0.0)
    dist_pct = float(distribution_share_pct or 0.0)

    is_acc_bias = "ACCUMULATION" in lbl or (
        smart_money_net > 0 and acc_pct >= dist_pct and "DISTRIBUTION" not in lbl
    )
    factor_broker_acc = conf >= 60.0 and is_acc_bias

    f_net = float(foreign_net_value or 0.0)
    factor_foreign_inflow = f_net > 0.0

    b_val = float(bandar_value if bandar_value is not None else smart_money_net)
    # Alignment: price up accompanied by net accumulation, or rising bandar accumulation trend above MA10
    same_direction_up = price_change_pct > 0 and (smart_money_net > 0 or b_val > 0)
    ma_trend_up = (
        bandar_value_ma10 is not None
        and b_val > 0
        and b_val >= float(bandar_value_ma10)
        and (bandar_avg_cost is None or bandar_avg_cost <= 0 or close_price >= float(bandar_avg_cost) * 0.985)
    )
    factor_alignment = same_direction_up or ma_trend_up

    score = int(factor_broker_acc) + int(factor_foreign_inflow) + int(factor_alignment)
    labels = {
        3: "STRONG CONFIRMATION",
        2: "CONFIRMED",
        1: "PARTIAL",
        0: "NOT CONFIRMED",
    }

    return {
        "score": score,
        "label": labels[score],
        "factors": {
            "broker_accumulation": {
                "passed": factor_broker_acc,
                "confidence_pct": round(conf, 2),
                "label": lbl or "UNKNOWN",
                "rule": "confidence >= 60% dan dominan akumulasi",
            },
            "foreign_inflow": {
                "passed": factor_foreign_inflow,
                "foreign_net": round(f_net),
                "rule": "net foreign > 0",
            },
            "bandarmology_alignment": {
                "passed": factor_alignment,
                "price_change_pct": round(price_change_pct, 2),
                "smart_money_net": round(smart_money_net),
                "bandar_value": round(b_val),
                "rule": "trend broker searah kenaikan harga / di atas modal bandar",
            },
        },
    }


def compute_ihsg_contributors(
    snapshot_records: List[Dict[str, Any]],
    master_by_ticker: Dict[str, Dict[str, Any]],
    ihsg_prev_close: float,
    top_n: int = 15,
) -> Dict[str, Any]:
    """
    Estimate top IHSG index point contributors (Penopang) and draggers (Pemberat)
    using Free-Float Adjusted Market Cap weights when free_float_pct is available,
    falling back to raw market_cap for constituents missing free_float.
    """
    weighted_rows: List[Dict[str, Any]] = []
    total_ff_weight = 0.0

    for rec in snapshot_records:
        ticker = str(rec.get("ticker") or "").upper().strip()
        if not ticker or ticker == "IHSG":
            continue
        chg_pct = rec.get("changePercent")
        close = rec.get("close")
        prev_c = rec.get("previousClose")
        if chg_pct is None or close is None:
            continue
        chg_val = float(chg_pct)
        close_val = float(close)
        prev_val = float(prev_c) if prev_c else (close_val / (1.0 + chg_val / 100.0) if chg_val != -100.0 else close_val)
        meta = master_by_ticker.get(ticker) or {}
        mcap = float(meta.get("market_cap") or 0.0)
        ff_pct = meta.get("free_float_pct")
        if mcap <= 0:
            continue
        ff_ratio = (float(ff_pct) / 100.0) if ff_pct is not None and float(ff_pct) > 0 else 0.50
        # Previous day estimated free-float mcap weight
        prev_ff_mcap = (mcap * ff_ratio) / (1.0 + chg_val / 100.0) if prev_val > 0 and chg_val != -100.0 else (mcap * ff_ratio)
        total_ff_weight += prev_ff_mcap
        weighted_rows.append({
            "ticker": ticker,
            "sector": meta.get("sector") or "Other",
            "close": close_val,
            "change_pct": round(chg_val, 2),
            "trade_value": float(rec.get("tradeValue") or 0.0),
            "market_cap": mcap,
            "free_float_pct": float(ff_pct) if ff_pct is not None else None,
            "prev_ff_mcap": prev_ff_mcap,
            "nbsa": float(rec.get("nbsa") or 0.0),
        })

    if total_ff_weight <= 0 or ihsg_prev_close <= 0:
        return {"gainers": [], "losers": [], "methodology": "Estimasi Free-Float Market Cap Weight"}

    for row in weighted_rows:
        weight_share = row["prev_ff_mcap"] / total_ff_weight
        est_points = ihsg_prev_close * weight_share * (row["change_pct"] / 100.0)
        row["weight_pct"] = round(weight_share * 100.0, 3)
        row["index_points"] = round(est_points, 2)
        del row["prev_ff_mcap"]

    gainers = sorted(
        [r for r in weighted_rows if r["index_points"] > 0],
        key=lambda r: r["index_points"],
        reverse=True,
    )[:top_n]
    losers = sorted(
        [r for r in weighted_rows if r["index_points"] < 0],
        key=lambda r: r["index_points"],
    )[:top_n]

    return {
        "gainers": gainers,
        "losers": losers,
        "methodology": "Estimasi kontribusi poin menggunakan bobot Market Cap × Free Float (%) dari Max Trade MCP terhadap IHSG sesi sebelumnya.",
        "constituents_weighted": len(weighted_rows),
    }


def build_market_breadth_summary(
    *,
    latest_date: str,
    gainers: int,
    losers: int,
    unchanged: int,
    total_volume: float,
    total_turnover: float,
    smart_money_net: float,
    foreign_net: float,
    eod_daily_turnovers: Dict[str, float],
    broksum_daily_history: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Build dashboard breadth JSONB with backward-compatible core fields plus
    relative historical comparisons (prev session, prior calendar week avg daily turnover,
    5-day rolling foreign/smart money averages, and 15D smart money scale benchmark).
    """
    total_tickers = gainers + losers + unchanged
    turnovers = {str(k): float(v) for k, v in eod_daily_turnovers.items() if str(k) <= latest_date}
    turnovers[latest_date] = float(total_turnover)

    brok_by_date: Dict[str, Dict[str, float]] = {}
    for row in broksum_daily_history:
        d = str(row.get("d") or row.get("date") or "").strip()
        if not d or d > latest_date:
            continue
        brok_by_date[d] = {
            "fn": float(row.get("fn") if row.get("fn") is not None else row.get("foreign_net") or 0.0),
            "sn": float(row.get("sn") if row.get("sn") is not None else row.get("smart_money_net") or 0.0),
        }
    brok_by_date[latest_date] = {
        "fn": float(foreign_net),
        "sn": float(smart_money_net),
    }

    all_eod_dates = sorted(turnovers.keys())
    prev_eod_dates = [d for d in all_eod_dates if d < latest_date]
    prev_date = prev_eod_dates[-1] if prev_eod_dates else None

    prev_session: Optional[Dict[str, Any]] = None
    if prev_date:
        prev_brok = brok_by_date.get(prev_date)
        prev_session = {
            "date": prev_date,
            "total_turnover": round(turnovers[prev_date]),
            "smart_money_net": round(prev_brok["sn"]) if prev_brok is not None else None,
            "foreign_net": round(prev_brok["fn"]) if prev_brok is not None else None,
        }

    # Previous completed calendar week (Monday..Sunday strictly before latest_date's week)
    prev_week: Optional[Dict[str, Any]] = None
    try:
        latest_dt = date.fromisoformat(latest_date)
        cur_week_monday = latest_dt - timedelta(days=latest_dt.weekday())
        for w in range(1, 5):
            wk_start = cur_week_monday - timedelta(days=7 * w)
            wk_end = wk_start + timedelta(days=6)
            wk_s, wk_e = wk_start.isoformat(), wk_end.isoformat()
            wk_dates = [d for d in all_eod_dates if wk_s <= d <= wk_e]
            if wk_dates:
                wk_sum = sum(turnovers[d] for d in wk_dates)
                prev_week = {
                    "start_date": wk_dates[0],
                    "end_date": wk_dates[-1],
                    "trading_days": len(wk_dates),
                    "avg_daily_turnover": round(wk_sum / len(wk_dates)),
                    "total_turnover": round(wk_sum),
                }
                break
    except ValueError:
        prev_week = None

    # Rolling 5-trading-day summary (foreign flow, smart money, turnover)
    brok_dates = sorted(brok_by_date.keys())
    r5_dates = brok_dates[-5:]
    rolling_5d: Optional[Dict[str, Any]] = None
    if r5_dates:
        r5_days = [
            {
                "date": d,
                "turnover": round(turnovers.get(d, 0.0)),
                "foreign_net": round(brok_by_date[d]["fn"]),
                "smart_money_net": round(brok_by_date[d]["sn"]),
            }
            for d in r5_dates
        ]
        # Compute consecutive foreign streak on trailing brok_dates
        streak = 0
        latest_fn_sign = 1 if brok_by_date[brok_dates[-1]]["fn"] > 0 else (-1 if brok_by_date[brok_dates[-1]]["fn"] < 0 else 0)
        if latest_fn_sign != 0:
            for d in reversed(brok_dates):
                val = brok_by_date[d]["fn"]
                if (latest_fn_sign > 0 and val > 0) or (latest_fn_sign < 0 and val < 0):
                    streak += latest_fn_sign
                else:
                    break

        n5 = len(r5_days)
        sum_fn5 = sum(x["foreign_net"] for x in r5_days)
        sum_sm5 = sum(x["smart_money_net"] for x in r5_days)
        sum_tv5 = sum(x["turnover"] for x in r5_days)
        rolling_5d = {
            "trading_days": n5,
            "avg_turnover": round(sum_tv5 / n5),
            "avg_foreign_net": round(sum_fn5 / n5),
            "sum_foreign_net": round(sum_fn5),
            "avg_smart_money_net": round(sum_sm5 / n5),
            "sum_smart_money_net": round(sum_sm5),
            "foreign_inflow_days": sum(1 for x in r5_days if x["foreign_net"] > 0),
            "foreign_streak": streak,
            "days": r5_days,
        }

    # Smart money magnitude benchmark over recent broksum history (up to 20 trading days)
    bench_dates = brok_dates[-20:]
    sm_abs_vals = [abs(brok_by_date[d]["sn"]) for d in bench_dates]
    smart_money_benchmark: Optional[Dict[str, Any]] = None
    if sm_abs_vals:
        smart_money_benchmark = {
            "window_days": len(sm_abs_vals),
            "avg_abs_daily": round(sum(sm_abs_vals) / len(sm_abs_vals)),
            "median_abs_daily": round(float(median(sm_abs_vals))),
        }

    return {
        "gainers": gainers,
        "losers": losers,
        "unchanged": unchanged,
        "total_tickers": total_tickers,
        "total_volume": round(total_volume),
        "total_turnover": round(total_turnover),
        "ad_ratio": round(gainers / max(1, losers), 2),
        "smart_money_net": round(smart_money_net),
        "foreign_net": round(foreign_net),
        "prev_session": prev_session,
        "prev_week": prev_week,
        "rolling_5d": rolling_5d,
        "smart_money_benchmark": smart_money_benchmark,
    }
