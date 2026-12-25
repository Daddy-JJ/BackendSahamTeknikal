"""Pure Teknikal indicators — canonical Wilder RMA(14), SMA-seeded EMA, strict t-3 fractal.

NO broker/bandar or fundamental imports allowed in this module.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Sequence


def sma_series(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    running = sum(values[:period])
    out[period - 1] = running / period
    for i in range(period, len(values)):
        running += values[i] - values[i - period]
        out[i] = running / period
    return out


def ema_series(values: Sequence[float], period: int) -> list[float | None]:
    """SMA-seeded EMA matching frontend TS parity."""
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1.0)
    prev = seed
    for i in range(period, len(values)):
        prev = (values[i] - prev) * k + prev
        out[i] = prev
    return out


def wilder_atr_series(bars: Sequence[dict[str, Any]], period: int = 14) -> list[float | None]:
    """Wilder RMA Average True Range (single canonical ATR formula across both repos)."""
    n = len(bars)
    out: list[float | None] = [None] * n
    if period <= 0 or n < period + 1:
        return out
    trs: list[float] = [0.0]
    for i in range(1, n):
        h = float(bars[i]["high"])
        l = float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    first = sum(trs[1 : period + 1]) / period
    out[period] = first
    prev = first
    for i in range(period + 1, n):
        prev = ((prev * (period - 1)) + trs[i]) / period
        out[i] = prev
    return out


def rsi_series(closes: Sequence[float], period: int = 14) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if period <= 0 or n < period + 1:
        return out
    gains = [0.0]
    losses = [0.0]
    for i in range(1, n):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_g = sum(gains[1 : period + 1]) / period
    avg_l = sum(losses[1 : period + 1]) / period
    out[period] = 100.0 if avg_l == 0 else 100.0 - (100.0 / (1.0 + avg_g / avg_l))
    for i in range(period + 1, n):
        avg_g = ((avg_g * (period - 1)) + gains[i]) / period
        avg_l = ((avg_l * (period - 1)) + losses[i]) / period
        out[i] = 100.0 if avg_l == 0 else 100.0 - (100.0 / (1.0 + avg_g / avg_l))
    return out


def macd_series(
    closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> dict[str, list[float | None]]:
    n = len(closes)
    ema_f = ema_series(closes, fast)
    ema_s = ema_series(closes, slow)
    macd_line: list[float | None] = [None] * n
    for i in range(n):
        if ema_f[i] is not None and ema_s[i] is not None:
            macd_line[i] = ema_f[i] - ema_s[i]  # type: ignore[operator]
    valid_indices = [i for i, v in enumerate(macd_line) if v is not None]
    sig_line: list[float | None] = [None] * n
    hist: list[float | None] = [None] * n
    if len(valid_indices) >= signal:
        vals = [float(macd_line[i]) for i in valid_indices]  # type: ignore[arg-type]
        sig_vals = ema_series(vals, signal)
        for idx, sv in zip(valid_indices, sig_vals):
            if sv is not None:
                sig_line[idx] = sv
                hist[idx] = float(macd_line[idx]) - sv  # type: ignore[arg-type]
    return {"macd": macd_line, "signal": sig_line, "histogram": hist}


def fractal_levels_t3(bars: Sequence[dict[str, Any]]) -> dict[str, float | None]:
    """Anti-lookahead Williams 5-bar fractal confirmed at bar t-3 (pivot requires 2 bars right + margin)."""
    n = len(bars)
    if n < 6:
        return {"support": None, "resistance": None}
    last_sup: float | None = None
    last_res: float | None = None
    # Confirm pivot k strictly when k + 3 <= n - 1 (zero lookahead)
    for k in range(2, n - 3):
        hi = float(bars[k]["high"])
        lo = float(bars[k]["low"])
        if (
            hi >= float(bars[k - 1]["high"])
            and hi >= float(bars[k - 2]["high"])
            and hi >= float(bars[k + 1]["high"])
            and hi >= float(bars[k + 2]["high"])
        ):
            last_res = hi
        if (
            lo <= float(bars[k - 1]["low"])
            and lo <= float(bars[k - 2]["low"])
            and lo <= float(bars[k + 1]["low"])
            and lo <= float(bars[k + 2]["low"])
        ):
            last_sup = lo
    return {"support": last_sup, "resistance": last_res}


def detect_split_warnings(bars: Sequence[dict[str, Any]], threshold_pct: float = 35.0) -> list[str]:
    warnings: list[str] = []
    for i in range(1, len(bars)):
        prev_c = float(bars[i - 1].get("close") or 0)
        cur_c = float(bars[i].get("close") or 0)
        if prev_c > 0 and cur_c > 0 and isfinite(prev_c) and isfinite(cur_c):
            jump = abs((cur_c - prev_c) / prev_c) * 100.0
            if jump > threshold_pct:
                d = str(bars[i].get("date") or "")
                warnings.append(f"Lompatan harga {jump:.1f}% pada {d} (potensi split/aksi korporasi belum ter-adjust).")
    return warnings


def classify_pure_price_phase(
    close: float,
    ema20: float | None,
    ema50: float | None,
    ema200: float | None,
    prev_ema20: float | None,
) -> str:
    """100% pure OHLCV/EMA phase classification (ZERO broker/bandarmologi input)."""
    if ema20 is None or ema50 is None:
        return "UNCLASSIFIED"
    slope_up = prev_ema20 is not None and ema20 >= prev_ema20
    if close > ema20 and ema20 > ema50 and (ema200 is None or close > ema200) and slope_up:
        return "MARKUP"
    if close < ema20 and ema20 < ema50 and (ema200 is None or close < ema200):
        return "MARKDOWN"
    if close >= ema50 and not slope_up:
        return "DISTRIBUTION"
    if close <= ema50 and slope_up:
        return "ACCUMULATION"
    return "CONSOLIDATING"
