"""Pure Teknikal horizon adapter producing validated PillarOutput (Rating A-D).

Eliminates synthetic -3.5%/+7% fallback targets and removes broker-flow leakage from G_ACC.
Fee-adjusted R:R uses IDX regular fees: 0.15% buy / 0.25% sell.
"""
from __future__ import annotations

from statistics import median
from typing import Any, Sequence

from idx_scanner.contracts import build_source_stamp, validate_pillar_output
from idx_scanner.shared import round_tick, tick_size
from .indicators import (
    classify_pure_price_phase,
    detect_split_warnings,
    ema_series,
    fractal_levels_t3,
    macd_series,
    rsi_series,
    wilder_atr_series,
)

RULES_VERSION = "teknikal-2.0.0"
BUY_FEE = 0.0015
SELL_FEE = 0.0025


def compute_net_rr(entry_high: float, stop_loss: float, target: float) -> tuple[float | None, float | None]:
    risk_gross = entry_high - stop_loss
    reward_gross = target - entry_high
    if risk_gross <= 0 or reward_gross <= 0 or entry_high <= 0:
        return None, None
    rr_gross = reward_gross / risk_gross
    entry_cost = entry_high * (1.0 + BUY_FEE)
    sl_net = stop_loss * (1.0 - SELL_FEE)
    tp_net = target * (1.0 - SELL_FEE)
    risk_net = entry_cost - sl_net
    reward_net = tp_net - entry_cost
    if risk_net <= 0 or reward_net <= 0:
        return round(rr_gross, 2), None
    return round(rr_gross, 2), round(reward_net / risk_net, 2)


def _normalize_valid_bars(bars: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter non-finite, zero/negative, inverted OHLC, and deduplicate by date."""
    from math import isfinite

    by_date: dict[str, dict[str, Any]] = {}
    for b in bars:
        d = str(b.get("date") or "")[:10]
        if not d:
            continue
        try:
            o = float(b["open"])
            h = float(b["high"])
            l = float(b["low"])
            c = float(b["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (isfinite(o) and isfinite(h) and isfinite(l) and isfinite(c)):
            continue
        if min(o, h, l, c) <= 0 or l > h or l > min(o, c) or h < max(o, c):
            continue
        by_date[d] = {**b, "date": d, "open": o, "high": h, "low": l, "close": c}
    return [by_date[k] for k in sorted(by_date)]


def evaluate_teknikal_pillar(
    bars: Sequence[dict[str, Any]],
    *,
    horizon: str = "trading",
    as_of_date: str | None = None,
    stale: bool = False,
    win_rate_ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if horizon not in ("trading", "investasi"):
        raise ValueError(f"Unsupported horizon: {horizon}")

    ordered = _normalize_valid_bars(bars)
    if len(ordered) < 25:
        return validate_pillar_output(
            {
                "pillar": "teknikal",
                "horizon": horizon,
                "rulesVersion": RULES_VERSION,
                "status": "NO_DATA",
                "rating": None,
                "headline": "Riwayat harga kurang dari 25 sesi bursa.",
                "metrics": {"phase": "UNCLASSIFIED", "splitWarnings": [], "activeSignals": [], "levels": None},
                "claims": [{"kind": "FAKTA", "text": f"Tersedia {len(ordered)} sesi (minimal 25 sesi)."}],
                "blockers": ["DATA_EOD_KURANG"],
                "warnings": [],
                "source": build_source_stamp(
                    provider="max-trade",
                    as_of=as_of_date or (str(ordered[-1]["date"])[:10] if ordered else None),
                    stale=True,
                    provenance="PARTIAL",
                    null_reason="Riwayat EOD kurang dari 25 sesi bursa",
                ),
            }
        )

    closes = [float(b["close"]) for b in ordered]
    last_bar = ordered[-1]
    prev_bar = ordered[-2]
    close = closes[-1]
    prev_close = closes[-2]
    chg_pct = ((close - prev_close) / prev_close * 100.0) if prev_close > 0 else None
    last_date = as_of_date or str(last_bar["date"])[:10]

    ema20_s = ema_series(closes, 20)
    ema50_s = ema_series(closes, 50)
    ema200_s = ema_series(closes, 200)
    atr_s = wilder_atr_series(ordered, 14)
    rsi_s = rsi_series(closes, 14)
    macd = macd_series(closes)
    fr = fractal_levels_t3(ordered)
    split_warnings = detect_split_warnings(ordered[-60:])

    ema20 = ema20_s[-1]
    prev_ema20 = ema20_s[-2] if len(ema20_s) >= 2 else None
    ema50 = ema50_s[-1]
    ema200 = ema200_s[-1]
    atr14 = atr_s[-1]
    atr_pct = (atr14 / close * 100.0) if atr14 and close > 0 else None
    rsi14 = rsi_s[-1]
    macd_hist = macd["histogram"][-1]
    prev_macd_hist = macd["histogram"][-2] if len(macd["histogram"]) >= 2 else None

    recent_20 = ordered[-20:]
    vals_20 = [float(b.get("tradeValue") or (float(b["close"]) * float(b.get("volume") or 0))) for b in recent_20]
    med_val_20 = float(median(vals_20)) if vals_20 else 0.0
    vols_20 = [float(b.get("volume") or 0) for b in ordered[-21:-1]]
    avg_vol_20 = (sum(vols_20) / len(vols_20)) if vols_20 else 0.0
    cur_vol = float(last_bar.get("volume") or 0)
    vol_ratio = (cur_vol / avg_vol_20) if avg_vol_20 > 0 else None

    phase = classify_pure_price_phase(close, ema20, ema50, ema200, prev_ema20)

    # Pure technical signals (ZERO broker/bandarmologi input)
    # Use fractal confirmed strictly as of t-1 so breakouts only fire on a FRESH cross.
    fr_prev = fractal_levels_t3(ordered[:-1])
    active_signals: list[dict[str, Any]] = []
    if fr_prev["resistance"] is not None and prev_close <= fr_prev["resistance"] < close:
        is_ext = ((close - fr_prev["resistance"]) / fr_prev["resistance"] * 100.0) > 4.0
        active_signals.append(
            {
                "type": "FRACTAL_BREAKOUT",
                "source": "EOD_3RULE",
                "date": last_date,
                "confirmed": bool(vol_ratio is not None and vol_ratio >= 1.2),
                "extended": is_ext,
            }
        )
    if (
        len(ordered) >= 200
        and ema200 is not None
        and close > ema200
        and macd_hist is not None
        and prev_macd_hist is not None
        and macd_hist > 0
        and prev_macd_hist <= 0
    ):
        active_signals.append(
            {
                "type": "MACD_EMA200",
                "source": "EOD_3RULE",
                "date": last_date,
                "confirmed": True,
                "extended": False,
            }
        )
    # Pure low-base expansion (G_ACC price-only leg; broker confirmation lives in Orchestrator)
    if len(ordered) >= 60:
        hi60 = max(float(b["high"]) for b in ordered[-60:])
        lo60 = min(float(b["low"]) for b in ordered[-60:])
        rng_pos = (close - lo60) / (hi60 - lo60) if hi60 > lo60 else 0.5
        if rng_pos <= 0.35 and chg_pct is not None and chg_pct >= 1.0 and (vol_ratio or 0) >= 1.3:
            active_signals.append(
                {
                    "type": "G_ACC_PRICE_PATTERN",
                    "source": "EOD_3RULE",
                    "date": last_date,
                    "confirmed": True,
                    "extended": False,
                }
            )

    # Structural levels — STRICTLY tick-snapped, NEVER synthetic -3.5%/+7%
    support = round_tick(fr["support"], "down") if fr["support"] else None
    recent_high_20 = max(float(b["high"]) for b in ordered[-21:-1])
    resistance = round_tick(fr["resistance"] or recent_high_20, "up")
    t_size = tick_size(close)

    levels: dict[str, Any] = {
        "tickSize": t_size,
        "entryZone": None,
        "stopLoss": None,
        "tp1": None,
        "tp2": None,
        "nullReason": None,
    }
    entry_low = round_tick(max(support or close * 0.985, close * 0.985), "down")
    entry_high = round_tick(close, "up")
    sl_anchor = support if (support and support < entry_low) else (round_tick(close - 1.8 * atr14, "down") if atr14 else None)
    if entry_low and entry_high and sl_anchor and sl_anchor < entry_low:
        entry_center = round_tick((entry_low + entry_high) / 2.0, "nearest") or entry_high
        risk = entry_high - sl_anchor
        # Use observed resistance when above entry; else measured move 2R/3R (breakout case only)
        if resistance and resistance > entry_high:
            tp1_raw = float(resistance)
            tp1_src = "RESISTANCE_OBSERVED"
        else:
            tp1_raw = entry_high + 2.0 * risk
            tp1_src = "BREAKOUT_MEASURED_2R"
        tp1_p = round_tick(tp1_raw, "up")
        tp2_p = round_tick(entry_high + 3.0 * risk, "up")
        if tp1_p and tp1_p > entry_high:
            rr_g1, rr_n1 = compute_net_rr(float(entry_high), float(sl_anchor), float(tp1_p))
            rr_g2, rr_n2 = compute_net_rr(float(entry_high), float(sl_anchor), float(tp2_p)) if (tp2_p and tp2_p > tp1_p) else (None, None)
            levels = {
                "tickSize": t_size,
                "entryZone": {"low": entry_low, "high": entry_high, "center": entry_center, "source": "SUPPORT_OR_CLOSE"},
                "stopLoss": {
                    "price": sl_anchor,
                    "pctFromEntry": round((sl_anchor - entry_high) / entry_high * 100.0, 2),
                    "atrMultiple": round((entry_high - sl_anchor) / atr14, 2) if atr14 and atr14 > 0 else None,
                    "source": "STRUCTURAL_SUPPORT_OR_ATR14",
                },
                "tp1": {
                    "price": tp1_p,
                    "pctFromEntry": round((tp1_p - entry_high) / entry_high * 100.0, 2),
                    "rrGross": rr_g1,
                    "rrNet": rr_n1,
                    "source": tp1_src,
                },
                "tp2": (
                    {
                        "price": tp2_p,
                        "pctFromEntry": round((tp2_p - entry_high) / entry_high * 100.0, 2),
                        "rrGross": rr_g2,
                        "rrNet": rr_n2,
                        "source": "MEASURED_3R",
                    }
                    if tp2_p and tp2_p > tp1_p
                    else None
                ),
                "nullReason": None,
            }
        else:
            levels["nullReason"] = "Target di bawah harga entry — level tidak valid."
    else:
        levels["nullReason"] = "Support struktural / ATR14 tidak memadai untuk SL valid."

    # Horizon-specific deterministic gating (Rating A-D)
    blockers: list[str] = []
    warnings: list[str] = list(split_warnings)
    min_liq = 5_000_000_000 if horizon == "trading" else 1_000_000_000
    if med_val_20 < min_liq:
        blockers.append(f"Likuiditas median 20H (Rp {med_val_20 / 1e9:.1f} M) di bawah batas Rp {min_liq / 1e9:.0f} M.")

    if horizon == "trading":
        if phase == "MARKDOWN":
            blockers.append("Struktur harga MARKDOWN (di bawah EMA20/EMA50).")
        tp1_info = levels.get("tp1")
        sl_info = levels.get("stopLoss")
        if sl_info is None:
            blockers.append("Stop Loss struktural tidak tersedia.")
        elif abs(float(sl_info["pctFromEntry"])) > 10.0:
            blockers.append(f"Risiko SL ({sl_info['pctFromEntry']}%) melebihi batas trading 10%.")
        if tp1_info is None or float(tp1_info.get("rrNet") or 0) < 1.5:
            blockers.append("R:R net (setelah fee 0.15%/0.25%) di bawah 1.5.")

        qualified_signals = [s for s in active_signals if s.get("confirmed") and not s.get("extended")]
        if blockers:
            status, rating = ("BLOCK", "D") if phase == "MARKDOWN" or med_val_20 < min_liq else ("WATCH", "C")
        elif qualified_signals and phase in ("MARKUP", "ACCUMULATION", "CONSOLIDATING"):
            status, rating = "PASS", "A"
        elif phase in ("MARKUP", "ACCUMULATION"):
            status, rating = "WATCH", "B"
        else:
            status, rating = "WATCH", "C"
    else:
        # Investasi horizon: structural discount/reclaim, no hard 10% SL cap
        if med_val_20 < min_liq:
            status, rating = "WATCH", "C"
            warnings.append("Likuiditas tipis untuk akumulasi besar.")
        elif (ema200 is not None and close >= ema200) or phase in ("MARKUP", "ACCUMULATION"):
            status, rating = "PASS", "A" if any(s["type"] == "MACD_EMA200" for s in active_signals) else "B"
        elif phase == "MARKDOWN":
            status, rating = "WATCH", "C"
            warnings.append("Harga masih di bawah EMA200 — tunggu stabilisasi struktur.")
        else:
            status, rating = "WATCH", "B"

    if stale:
        warnings.append("Snapshot EOD mungkin tertunda (stale).")

    headline = f"Fase {phase} · {len(active_signals)} sinyal aktif" if active_signals else f"Fase {phase} · belum ada trigger aktif"
    return validate_pillar_output(
        {
            "pillar": "teknikal",
            "horizon": horizon,
            "rulesVersion": RULES_VERSION,
            "status": status,
            "rating": rating,
            "headline": headline,
            "metrics": {
                "phase": phase,
                "close": round(close, 2),
                "changePct": round(chg_pct, 2) if chg_pct is not None else None,
                "rsi14": round(rsi14, 1) if rsi14 is not None else None,
                "atr14": round(atr14, 2) if atr14 is not None else None,
                "atrPct": round(atr_pct, 2) if atr_pct is not None else None,
                "ema20": round(ema20, 2) if ema20 is not None else None,
                "ema50": round(ema50, 2) if ema50 is not None else None,
                "ema200": round(ema200, 2) if ema200 is not None else None,
                "macdHistogram": round(macd_hist, 3) if macd_hist is not None else None,
                "volumeRatio": round(vol_ratio, 2) if vol_ratio is not None else None,
                "medianValue20d": round(med_val_20),
                "support": support,
                "resistance": resistance,
                "activeSignals": active_signals,
                "winRateRef": win_rate_ref,
                "splitWarnings": split_warnings,
                "levels": levels,
            },
            "claims": [
                {"kind": "FAKTA", "text": f"Close {round(close):,} ({chg_pct:+.2f}%) pada {last_date}." if chg_pct is not None else f"Close {round(close):,} pada {last_date}."},
                {"kind": "ESTIMASI", "text": f"Fase harga murni OHLCV/EMA: {phase} (tanpa campur broksum)."},
            ],
            "blockers": blockers,
            "warnings": warnings,
            "source": build_source_stamp(
                provider="max-trade",
                as_of=last_date,
                stale=stale,
                provenance="DERIVED",
                null_reason=None,
            ),
        }
    )
