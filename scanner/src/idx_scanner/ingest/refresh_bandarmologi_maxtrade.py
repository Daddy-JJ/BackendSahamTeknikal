"""Polite incremental Bandarmologi refresh from Max Trade MCP -> Supabase.

Closes the gap between EOD/Broksum (`2026-12-23`) and stale `2026-12-18` / `2026-12-22`
snapshots inside:
  1. `market_pulse_snapshots` (`kalenderMatrix` pairs filled through latest trading date,
     plus latest IHSG & ticker daily closes/chg from Supabase `idx_eod_bars_cache`)
  2. `daily_bandar_intel` (refreshed to latest EOD date for all 67 tracked tickers, with
     live `3D`/`5D`/`21D` leader windows, `avgCost`, `netToGrossPurity`, and `costZone`)

Does NOT fabricate or bump Order Book / Tick (`as_of_ob`, `as_of_tick`) dates — those
remain honestly stamped with their true Mesinsaham snapshot date.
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
from idx_scanner.ingest.sync_modular_2x4 import DEFAULT_ENV, load_env_file, upsert_batches
from idx_scanner.pillars.bandarmologi import classify_cost_zone
from idx_scanner.shared.brokers import get_broker_category, get_broker_info, is_retail_proxy


def _clean_date(val: Any) -> str | None:
    s = str(val or "").strip()[:10]
    return s if len(s) == 10 and s[4] == "-" and s[7] == "-" else None


def _week_key_for_date(weeks: dict[str, list[str]], target_iso: str) -> str:
    """Place target date into existing ISO week if same Mon-Sun week, else next W#."""
    d_target = date.fromisoformat(target_iso)
    t_iso = d_target.isocalendar()[:2]
    for wk, dlist in weeks.items():
        if not dlist:
            continue
        if date.fromisoformat(dlist[0]).isocalendar()[:2] == t_iso:
            return wk
    max_num = max((int("".join(ch for ch in wk if ch.isdigit()) or 0) for wk in weeks), default=0)
    return f"W{max_num + 1}"


def _extract_eod_lookup(bars_json: Any) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    if not isinstance(bars_json, list):
        return out
    bars = [b for b in bars_json if isinstance(b, dict) and _clean_date(b.get("date") or b.get("d"))]
    bars.sort(key=lambda b: str(b.get("date") or b.get("d")))
    prev_close: float | None = None
    for b in bars:
        d = _clean_date(b.get("date") or b.get("d"))
        close_raw = b.get("close") if b.get("close") is not None else b.get("c")
        if not d or close_raw is None:
            continue
        try:
            close_val = float(close_raw)
        except (TypeError, ValueError):
            continue
        chg = ((close_val - prev_close) / prev_close * 100.0) if (prev_close and prev_close > 0) else None
        out[d] = {"close": close_val, "chg": round(chg, 2) if chg is not None else None}
        prev_close = close_val
    return out


def refresh_from_maxtrade(
    *,
    env_path: Path = DEFAULT_ENV,
    pace: float = 0.7,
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
    calls = 0

    with httpx.Client(timeout=30.0) as client:
        # 1. Load latest market_pulse_snapshots + daily_bandar_intel
        mp_row = client.get(
            f"{sb_url}/rest/v1/market_pulse_snapshots?select=*&order=as_of_date.desc&limit=1",
            headers=hdr,
        ).json()[0]
        fvd = dict(mp_row.get("foreign_vs_domestic_json") or {})
        km = dict(fvd.get("kalenderMatrix") or {})
        source_meta = dict(mp_row.get("source_meta") or {})
        pairs: list[dict[str, Any]] = list(km.get("pairs") or [])
        weeks: dict[str, list[str]] = {k: list(v) for k, v in (km.get("weeks") or {}).items()}
        ihsg_map: dict[str, dict[str, Any]] = dict(km.get("ihsg") or {})
        km_tickers: dict[str, dict[str, Any]] = {k: dict(v) for k, v in (km.get("tickers") or {}).items()}

        latest_bi_date = client.get(
            f"{sb_url}/rest/v1/daily_bandar_intel?select=as_of_date&order=as_of_date.desc&limit=1",
            headers=hdr,
        ).json()[0]["as_of_date"]
        bi_rows_src: list[dict[str, Any]] = client.get(
            f"{sb_url}/rest/v1/daily_bandar_intel?select=*&as_of_date=eq.{latest_bi_date}&limit=200",
            headers=hdr,
        ).json()

        # 2. Fetch latest IHSG history to discover exact latest IDX trading date
        prev_broker_as_of = _clean_date(km.get("brokerAsOf")) or "2026-12-18"
        start_gap = (date.fromisoformat(prev_broker_as_of) + timedelta(days=1)).isoformat()
        ihsg_res = _call_maxtrade(
            client, mcp_url, mcp_token, "get_ihsg_history", {"startDate": start_gap, "order": "asc"}
        )
        calls += 1
        time.sleep(pace)
        ihsg_recs = ihsg_res.get("records") or []
        latest_eod_date = _clean_date(ihsg_res.get("latestAvailableDate")) or (
            max((_clean_date(r.get("date")) for r in ihsg_recs if _clean_date(r.get("date"))), default=None)
        )
        if not latest_eod_date:
            raise RuntimeError("Could not determine latestAvailableDate from get_ihsg_history.")

        new_dates_added: list[str] = []
        dates_set = set(km.get("dates") or [])
        for r in ihsg_recs:
            d = _clean_date(r.get("date"))
            if not d:
                continue
            ihsg_map[d] = {
                "close": round(float(r["close"]), 2),
                "chg": round(float(r.get("changePercent") or 0.0), 2),
                "val": round(float(r.get("tradeValue") or 0.0) / 1e9, 1) if r.get("tradeValue") else None,
            }
            if d not in dates_set:
                dates_set.add(d)
                new_dates_added.append(d)
                wk = _week_key_for_date(weeks, d)
                weeks.setdefault(wk, [])
                if d not in weeks[wk]:
                    weeks[wk].append(d)
                    weeks[wk].sort()

        all_dates = sorted(dates_set)

        # 3. Fetch EOD closes & daily % for all tracked tickers from Supabase cache (0 MCP calls!)
        needed_tks = sorted({p["ticker"] for p in pairs} | {r["ticker"] for r in bi_rows_src})
        eod_by_tk: dict[str, dict[str, dict[str, float | None]]] = {}
        eod_latest_close: dict[str, float] = {}
        for i in range(0, len(needed_tks), 40):
            chunk = ",".join(needed_tks[i : i + 40])
            resp = client.get(
                f"{sb_url}/rest/v1/idx_eod_bars_cache?select=ticker,bars_json&ticker=in.({chunk})",
                headers=hdr,
            )
            resp.raise_for_status()
            for row in resp.json():
                tk = str(row["ticker"]).upper()
                lookup = _extract_eod_lookup(row.get("bars_json"))
                eod_by_tk[tk] = lookup
                if lookup:
                    last_d = max(lookup.keys())
                    if lookup[last_d]["close"] is not None:
                        eod_latest_close[tk] = float(lookup[last_d]["close"])

        # Update Kalender Flow ticker chg & closeLatest through latest_eod_date
        for tk in km_tickers:
            lookup = eod_by_tk.get(tk) or {}
            chg_map = dict(km_tickers[tk].get("chg") or {})
            for d in all_dates:
                if d in lookup and lookup[d]["chg"] is not None:
                    chg_map[d] = lookup[d]["chg"]
            km_tickers[tk]["chg"] = chg_map
            if tk in eod_latest_close:
                km_tickers[tk]["closeLatest"] = eod_latest_close[tk]
                km_tickers[tk]["closeDate"] = latest_eod_date

        # 4. Backfill missing broker flow cells for all 16 Kalender Flow pairs (16 polite calls)
        broker_dates_filled: set[str] = set()
        for pair in pairs:
            tk = str(pair["ticker"]).upper()
            bk = str(pair["broker"]).upper()
            res = _call_maxtrade(
                client,
                mcp_url,
                mcp_token,
                "get_broksum_ticker_brokers",
                {
                    "ticker": tk,
                    "broker": bk,
                    "startDate": start_gap,
                    "endDate": latest_eod_date,
                    "includeDaily": True,
                },
            )
            calls += 1
            time.sleep(pace)
            flow_map = dict(pair.get("flow") or {})
            recs = res.get("records") or []
            if recs:
                for day_row in recs[0].get("daily") or []:
                    d = _clean_date(day_row.get("date"))
                    nv = day_row.get("netValue")
                    if d and nv is not None:
                        flow_map[d] = round(float(nv) / 1e9, 1)
                        broker_dates_filled.add(d)
            pair["flow"] = flow_map
            pair["net24"] = round(sum(flow_map.values()))
            pair["buyDays"] = sum(1 for v in flow_map.values() if v > 0)
            pair["sellDays"] = sum(1 for v in flow_map.values() if v < 0)
            if pair["buyDays"] + pair["sellDays"] > 0:
                pair["buyRatio"] = round(pair["buyDays"] / (pair["buyDays"] + pair["sellDays"]) * 100)
            # Recompute weekly sums accurately
            pair["weekly"] = {
                wk: round(sum(flow_map.get(d, 0.0) for d in dlist if d in flow_map))
                for wk, dlist in weeks.items()
            }
            if tk in eod_latest_close:
                pair["close"] = eod_latest_close[tk]

        max_broker_date = max(
            (d for p in pairs for d in (p.get("flow") or {}).keys()),
            default=prev_broker_as_of,
        )
        km["dates"] = all_dates
        km["weeks"] = weeks
        km["ihsg"] = ihsg_map
        km["tickers"] = km_tickers
        km["pairs"] = pairs
        km["dataAsOf"] = latest_eod_date
        km["brokerAsOf"] = max_broker_date
        if isinstance(km.get("period"), dict):
            km["period"] = {**km["period"], "end": latest_eod_date, "sessions": len(all_dates)}
        fvd["kalenderMatrix"] = km
        source_meta["eodCalendarDate"] = latest_eod_date
        source_meta["brokerCalendarDate"] = max_broker_date

        new_mp_row = {
            "as_of_date": latest_eod_date,
            "sentiment_json": mp_row.get("sentiment_json"),
            "liquidity_json": mp_row.get("liquidity_json"),
            "foreign_vs_domestic_json": fvd,
            "conglomerates_json": mp_row.get("conglomerates_json"),
            "sector_trends_json": mp_row.get("sector_trends_json"),
            "source_meta": source_meta,
        }

        # 5. Refresh all 67 daily_bandar_intel rows to latest_eod_date (11 polite calls for valid 21D leaders!)
        start_21d = (date.fromisoformat(latest_eod_date) - timedelta(days=40)).isoformat()
        new_bi_rows: list[dict[str, Any]] = []
        leaders_refreshed = 0
        for r in bi_rows_src:
            tk = str(r["ticker"]).upper()
            meta = dict(r.get("broker_pnl_json") or {})
            leader = dict(r["leader_json"]) if isinstance(r.get("leader_json"), dict) else None
            cost_zone = r.get("cost_zone")
            last_close = eod_latest_close.get(tk, meta.get("lastClose"))
            meta["lastClose"] = last_close

            if leader and leader.get("brokerCode"):
                lcode = str(leader["brokerCode"]).strip().upper()
                res = _call_maxtrade(
                    client,
                    mcp_url,
                    mcp_token,
                    "get_broksum_ticker_brokers",
                    {
                        "ticker": tk,
                        "broker": lcode,
                        "startDate": start_21d,
                        "endDate": latest_eod_date,
                        "includeDaily": True,
                    },
                )
                calls += 1
                time.sleep(pace)
                recs = res.get("records") or []
                if recs:
                    rec = recs[0]
                    daily = sorted(
                        [d for d in (rec.get("daily") or []) if _clean_date(d.get("date"))],
                        key=lambda x: str(x["date"]),
                    )
                    daily21 = daily[-21:]
                    d3 = round(sum(float(x.get("netValue") or 0.0) for x in daily21[-3:])) if len(daily21) >= 3 else None
                    d5 = round(sum(float(x.get("netValue") or 0.0) for x in daily21[-5:])) if len(daily21) >= 5 else None
                    d21 = round(sum(float(x.get("netValue") or 0.0) for x in daily21)) if daily21 else None
                    buy_v = sum(float(x.get("buyValue") or 0.0) for x in daily21)
                    sell_v = sum(float(x.get("sellValue") or 0.0) for x in daily21)
                    buy_vol = sum(float(x.get("buyVolume") or 0.0) for x in daily21)
                    net_v = buy_v - sell_v
                    gross_v = buy_v + sell_v
                    avg_cost = round(buy_v / (buy_vol * 100.0), 2) if buy_vol > 0 else leader.get("avgCost")
                    purity = round(abs(net_v) / gross_v, 4) if gross_v > 0 else meta.get("netToGrossPurity")
                    b_info = get_broker_info(lcode)
                    leader = {
                        **leader,
                        "brokerCode": lcode,
                        "brokerName": b_info["name"],
                        "brokerCategory": get_broker_category(lcode),
                        "isRetailApp": is_retail_proxy(lcode),
                        "netValue": d21,
                        "avgCost": avg_cost,
                        "observedSessions": len(daily21),
                        "expectedSessions": 21,
                        "coverage": round(len(daily21) / 21.0, 4),
                        "consistency": round(float(rec.get("consistencyScore") or 0.0) / 100.0, 4),
                    }
                    meta["windowsIdr"] = {"3": d3, "5": d5, "21": d21}
                    meta["netToGrossPurity"] = purity
                    if avg_cost and last_close and float(avg_cost) > 0:
                        gap = round((float(last_close) - float(avg_cost)) / float(avg_cost) * 100.0, 2)
                        meta["costGapPct"] = gap
                        meta["underwater"] = gap < 0
                        meta["extendedAboveCost"] = gap > 12.0
                        cost_zone = classify_cost_zone(gap)
                    leaders_refreshed += 1

            # shortcut: Screener 21D metadata remains in broker_pnl_json until Broker P/L writer ships.
            new_bi_rows.append(
                {
                    "ticker": tk,
                    "as_of_date": latest_eod_date,
                    "rules_version": r.get("rules_version") or "bandar-2.0.0",
                    "history_status": r.get("history_status"),
                    "leader_json": leader,
                    "leader_candidate_json": r.get("leader_candidate_json"),
                    "net_tilt_json": r.get("net_tilt_json"),
                    "flow_pulse_phase": r.get("flow_pulse_phase"),
                    "cost_zone": cost_zone,
                    "projection_scenario_only": r.get("projection_scenario_only"),
                    "flags": r.get("flags") or [],
                    "broker_pnl_json": meta,
                }
            )

        summary = {
            "ok": True,
            "dry_run": dry_run,
            "mcp_calls": calls,
            "latest_eod_date": latest_eod_date,
            "max_broker_date": max_broker_date,
            "new_dates_added": new_dates_added,
            "broker_dates_filled": sorted(broker_dates_filled),
            "kalender_pairs_updated": len(pairs),
            "bandar_intel_rows": len(new_bi_rows),
            "leaders_refreshed": leaders_refreshed,
        }
        if dry_run:
            return summary

        upsert_batches(client, sb_url, hdr, "market_pulse_snapshots", [new_mp_row], "as_of_date")
        upsert_batches(
            client, sb_url, hdr, "daily_bandar_intel", new_bi_rows, "ticker,as_of_date,rules_version"
        )
        return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Politely refresh Kalender Flow & Screener 21D from Max Trade MCP.")
    parser.add_argument("--pace", type=float, default=0.7)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    out = refresh_from_maxtrade(pace=args.pace, dry_run=args.dry_run)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
