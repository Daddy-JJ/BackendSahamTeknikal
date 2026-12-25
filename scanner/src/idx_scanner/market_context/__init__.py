"""Sibling Market Context layer (NOT per-ticker Fundamental, NO broker owner proxy)."""
from __future__ import annotations

from typing import Any, Sequence


def compute_sentiment_6_factor(
    *,
    breadth_pct: float | None,
    above_ma50_pct: float | None,
    foreign_net_5d_idr: float | None,
    turnover_ratio_vs_20d: float | None,
    volatility_pct: float | None,
    new_high_ratio_pct: float | None,
) -> dict[str, Any]:
    """6-component market sentiment gauge (0-100); returns null cleanly if all inputs missing."""
    scores: list[tuple[str, float]] = []
    if breadth_pct is not None:
        scores.append(("breadth", max(0.0, min(100.0, breadth_pct))))
    if above_ma50_pct is not None:
        scores.append(("trend_ma50", max(0.0, min(100.0, above_ma50_pct))))
    if foreign_net_5d_idr is not None:
        # +/- Rp 3T maps cleanly to 0..100 around 50
        f_score = max(0.0, min(100.0, 50.0 + (foreign_net_5d_idr / 3e12) * 50.0))
        scores.append(("foreign_5d", f_score))
    if turnover_ratio_vs_20d is not None:
        scores.append(("liquidity", max(0.0, min(100.0, turnover_ratio_vs_20d * 50.0))))
    if volatility_pct is not None:
        # Lower vol = calmer/greedier
        scores.append(("volatility", max(0.0, min(100.0, 100.0 - volatility_pct * 15.0))))
    if new_high_ratio_pct is not None:
        scores.append(("momentum_hl", max(0.0, min(100.0, new_high_ratio_pct))))

    coverage = f"{len(scores)}/6"
    if len(scores) < 4:
        return {
            "score": None,
            "label": "INSUFFICIENT_DATA",
            "coverage": coverage,
            "components": {k: round(v, 1) for k, v in scores},
        }

    avg = round(sum(v for _, v in scores) / len(scores), 1)
    if avg < 20:
        label = "Extreme Fear"
    elif avg < 40:
        label = "Fear"
    elif avg < 60:
        label = "Netral"
    elif avg < 80:
        label = "Greed"
    else:
        label = "Extreme Greed"

    return {
        "score": avg,
        "label": label,
        "coverage": coverage,
        "components": {k: round(v, 1) for k, v in scores},
    }


def classify_rrg_quadrant(ret_20d_pct: float | None, flow_pressure: float | None) -> str | None:
    if ret_20d_pct is None or flow_pressure is None:
        return None
    if ret_20d_pct >= 0 and flow_pressure >= 0:
        return "Leading"
    if ret_20d_pct < 0 and flow_pressure >= 0:
        return "Improving"
    if ret_20d_pct >= 0 and flow_pressure < 0:
        return "Weakening"
    return "Lagging"


def tag_conglomerates(members: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stamp curated conglomerate metadata explicitly so it is never mistaken for KSEI affiliation."""
    return [
        {
            **m,
            "provenance": "curated_json",
            "disclaimer": "Kurasi grup usaha, bukan data afiliasi resmi KSEI.",
        }
        for m in members
    ]
