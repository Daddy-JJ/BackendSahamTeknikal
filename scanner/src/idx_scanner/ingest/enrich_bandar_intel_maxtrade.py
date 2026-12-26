"""Polite Bandarmologi enrichment from Maxlong MCP (`eod.maxlong.my.id/mcp`) -> Supabase.

Upgrades `daily_bandar_intel` for all 67 tracked tickers on their latest date:
  1. Fetches 21-session broker summary history (`get_broksum_ticker_brokers`, `includeDaily=True`)
     for all 56 `histori_singkat` tickers + refreshes the 11 `mature` leaders.
  2. Promotes tickers with >= 21 observed sessions & valid net/gross ratio to `mature`.
  3. Computes live `3D`/`5D`/`21D` `windowsIdr`, `avgCost`/`netCost` (with 10% churning guard),
     `costGapPct`, `cost_zone`, ATR-capped `projection_scenario_only` (R1/MAX scenario ONLY),
     and real `flow_pulse_phase` (`ACCELERATING` / `FADING` / `REVERSING` / `UNAVAILABLE`).

Does NOT touch or fabricate Order Book L2 / Tick (`daily_layer2_snapshots`, `as_of_ob`, `as_of_tick`),
because Maxlong MCP only provides EOD + broker summary + foreign flow + ownership data.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

from idx_scanner.ingest.backfill_fundamentals_maxtrade import _call_maxtrade
from idx_scanner.ingest.sync_modular_2x4 import (
    DEFAULT_ENV,
    load_env_file,
    normalize_eod_bar,
    upsert_batches,
)
from idx_scanner.pillars.bandarmologi import classify_cost_zone, compute_projection_scenario_only
from idx_scanner.pillars.teknikal.indicators import wilder_atr_series
from idx_scanner.shared.brokers import get_broker_category, get_broker_info, is_retail_proxy

PHASE_LABELS_ID = {
    "ACCELERATING": "Akselerasi",
    "FADING": "Melemah",
    "REVERSING": "Berbalik Arah",
    "UNAVAILABLE": "Belum Terukur",
}


def _clean_date(val: Any) -> str | None:
    s = str(val or "").strip()[:10]
    return s if len(s) == 10 and s[4] == "-" and s[7] == "-" else None


def _compute_flow_pulse_phase(d3: float | None, d5: float | None, d21: float | None) -> str:
    """Classify short-term accumulator momentum strictly into canonical enum."""
    if d3 is None or d5 is None or d21 is None or d21 == 0:
        return "UNAVAILABLE"
    if d21 > 0:
        if d3 < 0 or d5 < 0:
            return "REVERSING"
        avg3 = d3 / 3.0
        avg5 = d5 / 5.0
        avg21 = d21 / 21.0
        if avg3 >= avg21 * 1.15 and avg5 >= avg21 * 1.02:
            return "ACCELERATING"
        if avg5 <= avg21 * 0.85 or avg3 <= avg21 * 0.70:
            return "FADING"
        return "UNAVAILABLE"
    return "UNAVAILABLE"


def _build_leader_from_record(rec: dict[str, Any], expected_sessions: int = 21) -> tuple[dict[str, Any], dict[str, float | None], float | None]:
    daily = sorted(
        [d for d in (rec.get("daily") or []) if _clean_date(d.get("date"))],
        key=lambda x: str(x["date"]),
    )
    daily21 = daily[-expected_sessions:]
    code = str(rec.get("code") or "").strip().upper()
    info = get_broker_info(code)
    cat = get_broker_category(code)

    buy_val = sum(float(x.get("buyValue") or 0.0) for x in daily21)
    sell_val = sum(float(x.get("sellValue") or 0.0) for x in daily21)
    buy_lot = sum(float(x.get("buyVolume") or 0.0) for x in daily21)
    sell_lot = sum(float(x.get("sellVolume") or 0.0) for x in daily21)
    net_val = buy_val - sell_val
    gross_val = buy_val + sell_val
    net_lot = buy_lot - sell_lot
    gross_lot = buy_lot + sell_lot

    net_buy_days = sum(1 for x in daily21 if float(x.get("netValue") or 0.0) > 0)
    net_sell_days = sum(1 for x in daily21 if float(x.get("netValue") or 0.0) < 0)
    flat_days = len(daily21) - net_buy_days - net_sell_days

    vwap_buy = round(buy_val / (buy_lot * 100.0), 2) if buy_lot > 0 else None
    vwap_sell = round(sell_val / (sell_lot * 100.0), 2) if sell_lot > 0 else None
    cost_valid = bool(gross_lot > 0 and net_lot > 0 and abs(net_lot) >= 0.10 * gross_lot and vwap_buy is not None)
    net_cost = round(net_val / (net_lot * 100.0), 2) if (cost_valid and net_lot > 0) else vwap_buy
    # Sanity guard: reject absurd netCost (> 3x vwap_buy or <= 0) caused by intraday flips
    if net_cost is not None and vwap_buy is not None and (net_cost <= 0 or net_cost > vwap_buy * 3.0 or net_cost < vwap_buy * 0.3):
        net_cost = vwap_buy

    d3 = round(sum(float(x.get("netValue") or 0.0) for x in daily21[-3:])) if len(daily21) >= 3 else None
    d5 = round(sum(float(x.get("netValue") or 0.0) for x in daily21[-5:])) if len(daily21) >= 5 else None
    d21 = round(net_val) if daily21 else None
    purity = round(abs(net_val) / gross_val, 4) if gross_val > 0 else None

    obs = len(daily21)
    # Compute consistency over the SAME 21-session window as netBuyDays/observedSessions
    consistency = round(net_buy_days / obs, 4) if obs else 0.0

    leader = {
        "brokerCode": code,
        "brokerName": info["name"],
        "brokerCategory": cat,
        "brokerOrigin": cat,
        "isRetailApp": is_retail_proxy(code),
        "buyLot": round(buy_lot, 1),
        "sellLot": round(sell_lot, 1),
        "netLot": round(net_lot, 1),
        "buyValue": round(buy_val, 1),
        "sellValue": round(sell_val, 1),
        "grossValue": round(gross_val, 1),
        "netValue": d21,
        "vwapBuy": vwap_buy,
        "vwapSell": vwap_sell,
        "avgCost": vwap_buy,
        "netCost": net_cost if cost_valid else None,
        "costValid": cost_valid,
        "observedSessions": obs,
        "expectedSessions": expected_sessions,
        "coverage": round(min(1.0, obs / float(expected_sessions)), 4),
        "netBuyDays": net_buy_days,
        "netSellDays": net_sell_days,
        "flatDays": flat_days,
        "consistency": consistency,
    }
    return leader, {"3": d3, "5": d5, "21": d21}, purity


def enrich_bandar_intel(
    *,
    env_path: Path = DEFAULT_ENV,
    pace: float = 0.65,
    only_short: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    env = load_env_file(env_path)
    sb_url = env["SUPABASE_URL"].rstrip("/")
    sb_key = env["SUPABASE_SERVICE_ROLE_KEY"]
    mcp_url = env.get("MAX_TRADE_MCP_URL") or os.environ.get("MAX_TRADE_MCP_URL") or "https://eod.maxlong.my.id/mcp"
    mcp_token = env.get("MAX_TRADE_MCP_TOKEN") or os.environ.get("MAX_TRADE_MCP_TOKEN")
    if not mcp_token:
        raise RuntimeError("MAX_TRADE_MCP_TOKEN not found in env.")

    hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}

    with httpx.Client(timeout=35.0) as client:
        latest_bi_date = client.get(
            f"{sb_url}/rest/v1/daily_bandar_intel?select=as_of_date&order=as_of_date.desc&limit=1",
            headers=hdr,
        ).json()[0]["as_of_date"]

        bi_rows: list[dict[str, Any]] = client.get(
            f"{sb_url}/rest/v1/daily_bandar_intel?select=*&as_of_date=eq.{latest_bi_date}&limit=200",
            headers=hdr,
        ).json()

        # Fetch EOD close + Wilder ATR14 from Supabase cache (handles 8-element tuples!)
        tickers = sorted({str(r["ticker"]).upper() for r in bi_rows})
        eod_stats: dict[str, dict[str, float | None]] = {}
        for i in range(0, len(tickers), 35):
            chunk = ",".join(tickers[i : i + 35])
            resp = client.get(
                f"{sb_url}/rest/v1/idx_eod_bars_cache?select=ticker,bars_json&ticker=in.({chunk})",
                headers=hdr,
            )
            resp.raise_for_status()
            for row in resp.json():
                tk = str(row["ticker"]).upper()
                norm_bars = [
                    nb for b in (row.get("bars_json") or [])
                    if (nb := normalize_eod_bar(b)) is not None and nb.get("close") is not None
                ]
                norm_bars.sort(key=lambda x: str(x["date"]))
                if not norm_bars:
                    continue
                close_px = float(norm_bars[-1]["close"])
                atr_s = wilder_atr_series(norm_bars[-40:], 14)
                atr14 = float(atr_s[-1]) if atr_s and atr_s[-1] is not None else None
                eod_stats[tk] = {"close": close_px, "atr14": round(atr14, 2) if atr14 else None}

        targets = [r for r in bi_rows if (not only_short or r.get("history_status") != "mature")]
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "as_of_date": latest_bi_date,
                "total_rows": len(bi_rows),
                "target_calls": len(targets),
                "currently_mature": sum(1 for r in bi_rows if r.get("history_status") == "mature"),
                "currently_short": sum(1 for r in bi_rows if r.get("history_status") != "mature"),
            }

        start_21d = (date.fromisoformat(latest_bi_date) - timedelta(days=40)).isoformat()
        pending: list[dict[str, Any]] = []
        calls = 0
        promoted = 0
        phase_counts: dict[str, int] = {}
        errors: list[str] = []

        def flush() -> None:
            if pending:
                upsert_batches(
                    client, sb_url, hdr, "daily_bandar_intel", pending, "ticker,as_of_date,rules_version"
                )
                pending.clear()

        for idx, r in enumerate(targets, start=1):
            tk = str(r["ticker"]).upper()
            try:
                res = _call_maxtrade(
                    client,
                    mcp_url,
                    mcp_token,
                    "get_broksum_ticker_brokers",
                    {
                        "ticker": tk,
                        "startDate": start_21d,
                        "endDate": latest_bi_date,
                        "limit": 15,
                        "includeDaily": True,
                        "sort": "net_value_desc",
                    },
                )
                calls += 1
                recs = [x for x in (res.get("records") or []) if float(x.get("netValue") or 0.0) > 0]
                if not recs:
                    errors.append(f"{tk}: no positive accumulator records")
                    continue

                # Prefer existing mature leader code if present and still accumulating; else top accumulator.
                existing_leader = r.get("leader_json") if isinstance(r.get("leader_json"), dict) else None
                preferred_code = str(existing_leader.get("brokerCode") or "").upper() if existing_leader else ""
                chosen_rec = next(
                    (x for x in recs if preferred_code and str(x.get("code") or "").upper() == preferred_code),
                    recs[0],
                )
                leader, windows, purity = _build_leader_from_record(chosen_rec, expected_sessions=21)
                obs = leader["observedSessions"]

                was_mature = r.get("history_status") == "mature"
                hist_status = "mature" if obs >= 21 else "histori_singkat"
                if hist_status == "mature" and not was_mature:
                    promoted += 1

                st = eod_stats.get(tk) or {}
                last_close = st.get("close")
                atr14 = st.get("atr14")
                anchor_cost = leader["netCost"] if leader.get("costValid") else None

                meta = dict(r.get("broker_pnl_json") or {})
                meta["lastClose"] = last_close if last_close is not None else meta.get("lastClose")
                meta["windowsIdr"] = windows
                meta["netToGrossPurity"] = purity
                meta["observedFlowSessions"] = max(int(meta.get("observedFlowSessions") or 0), obs)

                if anchor_cost and meta["lastClose"] and float(anchor_cost) > 0:
                    gap = round((float(meta["lastClose"]) - float(anchor_cost)) / float(anchor_cost) * 100.0, 2)
                    meta["costGapPct"] = gap
                    meta["underwater"] = gap < 0
                    meta["extendedAboveCost"] = gap > 12.0
                    cost_zone = classify_cost_zone(gap)
                else:
                    meta["costGapPct"] = None
                    meta["underwater"] = None
                    meta["extendedAboveCost"] = None
                    cost_zone = None

                phase = _compute_flow_pulse_phase(windows["3"], windows["5"], windows["21"])
                meta["phaseLabelId"] = PHASE_LABELS_ID[phase]
                phase_counts[phase] = phase_counts.get(phase, 0) + 1

                proj = (
                    compute_projection_scenario_only(
                        leader_net_cost=anchor_cost,
                        close=meta["lastClose"],
                        atr14=atr14,
                    )
                    if anchor_cost
                    else {"valid": False, "r1": None, "max": None, "flags": ["CHURNING_COST_INVALID"]}
                )

                pending.append(
                    {
                        "ticker": tk,
                        "as_of_date": latest_bi_date,
                        "rules_version": r.get("rules_version") or "bandar-2.0.0",
                        "history_status": hist_status,
                        "leader_json": leader if hist_status == "mature" else existing_leader,
                        "leader_candidate_json": leader,
                        "net_tilt_json": r.get("net_tilt_json"),
                        "flow_pulse_phase": phase,
                        "cost_zone": cost_zone,
                        "projection_scenario_only": proj,
                        "flags": r.get("flags") or [],
                        "broker_pnl_json": meta,
                    }
                )
                if len(pending) >= 20:
                    flush()
                    print(f"[progress] {idx}/{len(targets)} promoted={promoted} err={len(errors)} last={tk}", flush=True)
            except Exception as exc:
                errors.append(f"{tk}: {str(exc)[:120]}")
            finally:
                if idx < len(targets):
                    time.sleep(pace)

        flush()
        return {
            "ok": True,
            "as_of_date": latest_bi_date,
            "mcp_calls": calls,
            "updated": len(targets) - len(errors),
            "promoted_to_mature": promoted,
            "phase_counts": phase_counts,
            "error_count": len(errors),
            "sample_errors": errors[:5],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Enrich daily_bandar_intel via Maxlong MCP.")
    parser.add_argument("--pace", type=float, default=0.65)
    parser.add_argument("--only-short", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    out = enrich_bandar_intel(pace=args.pace, only_short=args.only_short, dry_run=args.dry_run)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
