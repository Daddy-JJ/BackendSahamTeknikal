"""Bandarmologi sub-module 3: Pure Microstructure L2 (Order Book & Tick OFI).

NO fundamental scoring mixed into sensing_score (fixes radar_engine.py 15pt leak!).
"""
from __future__ import annotations

from typing import Any, Mapping

from idx_scanner.contracts import finite_or_none


def compute_pure_l2_sensing_score(
    *,
    obi5: float | None,
    obi10: float | None,
    spread_bps: float | None,
    tick_foreign_net_rp: float | None,
) -> float | None:
    """Compute pure L2 flow score (0-100) strictly from Order Book & Tick inputs."""
    components: list[tuple[float, float]] = []
    if obi5 is not None:
        # Map [-1, 1] -> [0, 100]
        components.append((max(0.0, min(100.0, (obi5 + 1.0) * 50.0)), 0.35))
    if obi10 is not None:
        components.append((max(0.0, min(100.0, (obi10 + 1.0) * 50.0)), 0.25))
    if spread_bps is not None:
        # Lower spread -> higher score (0 bps = 100, >=120 bps = 0)
        components.append((max(0.0, min(100.0, 100.0 - (spread_bps / 120.0) * 100.0)), 0.15))
    if tick_foreign_net_rp is not None:
        f_score = 70.0 if tick_foreign_net_rp > 0 else (30.0 if tick_foreign_net_rp < 0 else 50.0)
        components.append((f_score, 0.25))
    if not components:
        return None
    total_w = sum(w for _, w in components)
    # Coverage guard: require >=2 valid L2 inputs AND >=50% weight coverage
    # (prevents 1-metric inflation like tick-only rows appearing as 90+ Strong Acc).
    if len(components) < 2 or total_w < 0.50:
        return None
    return round(sum(val * w for val, w in components) / total_w, 1)


def summarize_microstructure_l2(layer2_row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not layer2_row:
        return None
    obi5 = finite_or_none(layer2_row.get("obi5"))
    obi10 = finite_or_none(layer2_row.get("obi10"))
    spread_bps = finite_or_none(layer2_row.get("spread_bps"))
    impact = finite_or_none(layer2_row.get("impact_buy_100m"))
    tick_fn = finite_or_none(layer2_row.get("tick_foreign_net_rp"))
    return {
        "obi5": obi5,
        "obi10": obi10,
        "spreadBps": spread_bps,
        "impactBuy100m": impact,
        "tickForeignNetRp": tick_fn,
        "sensingScore": compute_pure_l2_sensing_score(
            obi5=obi5, obi10=obi10, spread_bps=spread_bps, tick_foreign_net_rp=tick_fn
        ),
        "asOfOb": str(layer2_row.get("as_of_ob"))[:10] if layer2_row.get("as_of_ob") else None,
        "asOfTick": str(layer2_row.get("as_of_tick"))[:10] if layer2_row.get("as_of_tick") else None,
    }
