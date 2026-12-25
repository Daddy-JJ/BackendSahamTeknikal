"""Bandarmologi horizon adapter producing validated PillarOutput (Rating A-D).

Separates Flow/Dominance, Position 21D, Microstructure L2 & Broker P/L.
Enforces shared brokers.idx.json intermediary disclaimer.
NEVER emits synthetic SL/TP trade plans.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from idx_scanner.contracts import build_source_stamp, validate_pillar_output
from idx_scanner.shared import BROKER_DISCLAIMER
from .flow_dominance import compute_flow_summary
from .microstructure_l2 import summarize_microstructure_l2
from .position_21d import build_position_21d_summary

RULES_VERSION = "bandar-2.0.0"


def evaluate_bandarmologi_pillar(
    *,
    daily_flow_series: Sequence[Mapping[str, Any]],
    horizon: str = "trading",
    price_change_pct: float | None = None,
    latest_turnover: float | None = None,
    close: float | None = None,
    atr14: float | None = None,
    leader_row: Mapping[str, Any] | None = None,
    window_volume_lots: float | None = None,
    top5_net_tilt: float | None = None,
    flow_pulse_phase: str = "UNAVAILABLE",
    layer2_row: Mapping[str, Any] | None = None,
    broker_pnl_summary: dict[str, Any] | None = None,
    as_of_date: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    if horizon not in ("trading", "investasi"):
        raise ValueError(f"Unsupported horizon: {horizon}")

    ordered = sorted(daily_flow_series, key=lambda r: str(r.get("date") or ""))
    if not ordered:
        return validate_pillar_output(
            {
                "pillar": "bandarmologi",
                "horizon": horizon,
                "rulesVersion": RULES_VERSION,
                "status": "NO_DATA",
                "rating": None,
                "headline": "Data broker flow belum tersedia.",
                "metrics": {
                    "flowSummary": compute_flow_summary([]),
                    "position21d": None,
                    "microstructureL2": summarize_microstructure_l2(layer2_row),
                    "brokerPnlSummary": broker_pnl_summary,
                    "intermediaryDisclaimer": BROKER_DISCLAIMER,
                },
                "claims": [{"kind": "FAKTA", "text": "Tidak ada baris broksum teramati."}],
                "blockers": ["DATA_BROKSUM_KOSONG"],
                "warnings": [BROKER_DISCLAIMER],
                "source": build_source_stamp(
                    provider="max-trade",
                    as_of=as_of_date,
                    stale=True,
                    provenance="PARTIAL",
                    null_reason="Data broker summary belum tersedia",
                ),
            }
        )

    last_date = as_of_date or str(ordered[-1]["date"])[:10]
    flow = compute_flow_summary(ordered, price_change_pct=price_change_pct, latest_turnover=latest_turnover)
    pos21 = build_position_21d_summary(
        sessions_observed=len(ordered),
        leader_row=leader_row,
        total_window_volume_lots=window_volume_lots,
        close=close,
        atr14=atr14,
        top5_net_tilt=top5_net_tilt,
        flow_pulse_phase=flow_pulse_phase,
    )
    l2 = summarize_microstructure_l2(layer2_row)

    blockers: list[str] = []
    warnings: list[str] = [BROKER_DISCLAIMER]
    if len(ordered) < 10:
        warnings.append(f"Histori Singkat ({len(ordered)} sesi) — belum cukup untuk konfirmasi tren 21 sesi.")

    if horizon == "trading":
        if flow["quadrant"] in ("markdown_distribusi", "markup_distribusi"):
            blockers.append(f"Arus negatif / distribusi ({flow['quadrant']}).")
        if flow_pulse_phase == "REVERSING":
            blockers.append("Denyut arus berbalik arah (REVERSING).")
        if pos21["costZone"] == "OVEREXTENDED":
            blockers.append("Harga >12% di atas estimasi net cost akumulator (rawan chasing).")
        if l2 and l2.get("spreadBps") is not None and float(l2["spreadBps"]) > 60.0:
            warnings.append(f"Spread order book lebar ({l2['spreadBps']:.0f} bps).")

        persistent_ok = (
            (flow["buyDayRatio5d"] or 0) >= 60.0
            and (flow["buyDayRatio10d"] is None or flow["buyDayRatio10d"] >= 60.0)
            and (flow["streakDays"] or 0) > 0
        )
        if blockers:
            status, rating = ("BLOCK", "D") if flow["quadrant"] == "markdown_distribusi" else ("WATCH", "C")
        elif persistent_ok and (flow["net5d"] or 0) > 0:
            status, rating = "PASS", "A" if flow_pulse_phase == "ACCELERATING" else "B"
        elif (flow["net5d"] or 0) > 0:
            status, rating = "WATCH", "B"
        else:
            status, rating = "WATCH", "C"
    else:
        # Investasi horizon: 21D/63D persistence, L2 informational only
        strong_dist = (flow["buyDayRatio63d"] is not None and flow["buyDayRatio63d"] <= 35.0) or (
            (flow["net21d"] or 0) < 0 and (flow["net63d"] or 0) < 0
        )
        if strong_dist:
            blockers.append("Distribusi berkelanjutan 21H/63H.")
            status, rating = "BLOCK", "D"
        elif (flow["buyDayRatio63d"] or 0) >= 70.0 and (flow["net63d"] or 0) > 0:
            status, rating = "PASS", "A"
        elif (flow["net21d"] or 0) > 0:
            status, rating = "PASS", "B"
        else:
            status, rating = "WATCH", "C"

    if stale:
        warnings.append("Snapshot broker flow tertunda (stale).")

    return validate_pillar_output(
        {
            "pillar": "bandarmologi",
            "horizon": horizon,
            "rulesVersion": RULES_VERSION,
            "status": status,
            "rating": rating,
            "headline": f"Dominasi {flow['dominanceRegime'] or '—'} · Kuadran {flow['quadrant'] or '—'} · Pulse {flow_pulse_phase}",
            "metrics": {
                "flowSummary": flow,
                "position21d": pos21,
                "microstructureL2": l2,
                "brokerPnlSummary": broker_pnl_summary,
                "intermediaryDisclaimer": BROKER_DISCLAIMER,
            },
            "claims": [
                {"kind": "FAKTA", "text": f"Teramati {len(ordered)} sesi broker flow hingga {last_date}."},
                {"kind": "ESTIMASI", "text": "Klasifikasi institusi/asing berbasis metadata broker perantara, bukan identitas pemilik dana."},
            ],
            "blockers": blockers,
            "warnings": warnings,
            "source": build_source_stamp(
                provider="max-trade",
                as_of=last_date,
                stale=stale,
                provenance="PROXY" if not l2 else "DERIVED",
                null_reason=None,
            ),
        }
    )
