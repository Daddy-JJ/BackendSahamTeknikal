"""Idempotent Supabase sync for the Modular 2x4 Architecture tables.

Reads real data from:
  - Supabase existing tables: idx_ticker_master, idx_eod_bars_cache, broker_flow_ticker_horizons
  - Optional local Bandarmology real snapshots (preserving true per-source asOf dates!):
      mcp_store.json, bandar_intel.json, radar.json, market_pulse.json

NEVER fabricates missing metrics or substitutes today's date as data asOf.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import httpx

from idx_scanner.pillars.bandarmologi import compute_pure_l2_sensing_score
from idx_scanner.pillars.fundamental import classify_altman_zone, evaluate_fundamental_pillar
from idx_scanner.pillars.teknikal import evaluate_teknikal_pillar

DEFAULT_ENV = Path(__file__).resolve().parents[4] / ".env"
DEFAULT_BANDAR_DIR = Path(r"D:\Saham2026\bandarmology-dashboard\data")


def load_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def upsert_batches(
    client: httpx.Client,
    url: str,
    headers: dict[str, str],
    table: str,
    rows: list[dict[str, Any]],
    on_conflict: str,
    batch_size: int = 100,
) -> int:
    if not rows:
        return 0
    total = 0
    hdr = {**headers, "Prefer": "resolution=merge-duplicates,return=minimal"}
    for i in range(0, len(rows), batch_size):
        chunk = rows[i : i + batch_size]
        resp = client.post(
            f"{url}/rest/v1/{table}?on_conflict={on_conflict}",
            headers=hdr,
            json=chunk,
            timeout=30.0,
        )
        if resp.status_code >= 300:
            raise RuntimeError(f"Upsert {table} failed HTTP {resp.status_code}: {resp.text[:300]}")
        total += len(chunk)
    return total


def _clean_date(val: Any) -> str | None:
    if not val:
        return None
    s = str(val).strip()[:10]
    return s if len(s) == 10 and s[4] == "-" and s[7] == "-" else None


def sync_modular_tables(
    *,
    env_path: Path = DEFAULT_ENV,
    bandar_dir: Path = DEFAULT_BANDAR_DIR,
    dry_run: bool = False,
) -> dict[str, int]:
    env = load_env_file(env_path)
    sb_url = env["SUPABASE_URL"].rstrip("/")
    sb_key = env["SUPABASE_SERVICE_ROLE_KEY"]
    hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}

    counts: dict[str, int] = {}
    with httpx.Client() as client:
        # 1. Load master sectors from Supabase (for bank/financial Altman Z exclusion!)
        master_resp = client.get(
            f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,sector&limit=2000",
            headers=hdr,
            timeout=30.0,
        )
        master_resp.raise_for_status()
        sector_by_ticker = {
            str(r["ticker"]).upper(): str(r.get("sector") or "")
            for r in master_resp.json()
        }

        fund_rows: list[dict[str, Any]] = []
        fund_map: dict[str, dict[str, Any]] = {}
        l2_rows: list[dict[str, Any]] = []
        bi_rows: list[dict[str, Any]] = []
        mp_rows: list[dict[str, Any]] = []

        # 2. Load real Fundamentals / Cash Flow / Dividends from mcp_store.json
        mcp_path = bandar_dir / "raw" / "mcp_store.json"
        if mcp_path.is_file():
            store = json.loads(mcp_path.read_text(encoding="utf-8"))
            for sym, tdata in (store.get("tickers") or {}).items():
                fund = tdata.get("fundamentals")
                if not isinstance(fund, dict) or not fund:
                    continue
                ticker = sym.upper()
                cf_raw = tdata.get("cashFlow")
                cf = cf_raw[-1] if isinstance(cf_raw, list) and cf_raw else (cf_raw if isinstance(cf_raw, dict) else {})
                divs = tdata.get("dividends") if isinstance(tdata.get("dividends"), list) else []
                snap_date = _clean_date(fund.get("fetched_at") or (store.get("sources") or {}).get("fundamentalsDate"))
                if not snap_date:
                    continue
                sec = sector_by_ticker.get(ticker, "")
                is_fin = any(k in sec.lower() for k in ("financ", "bank", "keuangan"))
                zone, reason = classify_altman_zone(fund.get("altman_z"), is_fin)
                row = {
                    "ticker": ticker,
                    "snap_date": snap_date,
                    "source_provider": "mesinsaham",
                    "is_financial_sector": is_fin,
                    "fundamentals_json": fund,
                    "cash_flow_json": cf,
                    "dividends_json": divs,
                    "altman_zone": zone,
                    "altman_exclude_reason": reason,
                }
                fund_rows.append(row)
                fund_map[ticker] = {"fund": fund, "cf": cf, "snap_date": snap_date, "sector": sec}

        # 3. Load real Layer 2 (Order Book + Tick OFI) from radar.json
        radar_path = bandar_dir / "radar.json"
        if radar_path.is_file():
            radar = json.loads(radar_path.read_text(encoding="utf-8"))
            r_src = radar.get("sources") or {}
            ob_date = _clean_date(r_src.get("orderbookDate"))
            tick_date = _clean_date(r_src.get("tickDate"))
            trade_date = _clean_date(radar.get("dataAsOf") or tick_date or ob_date)
            for cand in radar.get("candidates") or []:
                ticker = str(cand.get("ticker") or "").upper().strip()
                ob = cand.get("orderBook") if isinstance(cand.get("orderBook"), dict) else None
                tf = cand.get("tickFlow") if isinstance(cand.get("tickFlow"), dict) else None
                if not ticker or (not ob and not tf) or not trade_date:
                    continue
                obi5 = ob.get("obi5") if ob else None
                obi10 = ob.get("obi10") if ob else None
                spread_bps = ob.get("spreadBps") if ob else None
                impact = ob.get("impactBuy100m") if ob else None
                tick_fn = tf.get("foreignNetRp") if tf else None
                pure_score = compute_pure_l2_sensing_score(
                    obi5=obi5, obi10=obi10, spread_bps=spread_bps, tick_foreign_net_rp=tick_fn
                )
                l2_rows.append(
                    {
                        "ticker": ticker,
                        "trade_date": trade_date,
                        "slot": str(r_src.get("orderbookSlot") or "EOD"),
                        "as_of_ob": ob_date if ob else None,
                        "as_of_tick": tick_date if tf else None,
                        "obi5": obi5,
                        "obi10": obi10,
                        "spread_bps": spread_bps,
                        "impact_buy_100m": impact,
                        "tick_foreign_net_rp": tick_fn,
                        "sensing_score": pure_score,
                        "raw_orderbook": ob,
                        "raw_tick_flow": tf,
                    }
                )

        # 4. Load real Bandarmologi 21D intel from bandar_intel.json (map bootstrap -> histori_singkat)
        bi_path = bandar_dir / "bandar_intel.json"
        bi_tickers: set[str] = set()
        if bi_path.is_file():
            bi = json.loads(bi_path.read_text(encoding="utf-8"))
            rules_ver = str(bi.get("rulesVersion") or "bandar-2.0.0")
            for item in bi.get("items") or []:
                ticker = str(item.get("ticker") or "").upper().strip()
                as_of = _clean_date(item.get("dataAsOf") or bi.get("dataAsOf"))
                if not ticker or not as_of:
                    continue
                bi_tickers.add(ticker)
                raw_status = str(item.get("status") or "").lower()
                hist_status = "mature" if raw_status == "ok" else ("no_data" if raw_status == "no_data" else "histori_singkat")
                camp = item.get("campaign") or {}
                bi_rows.append(
                    {
                        "ticker": ticker,
                        "as_of_date": as_of,
                        "rules_version": rules_ver,
                        "history_status": hist_status,
                        "leader_json": camp.get("leader"),
                        "leader_candidate_json": camp.get("leaderCandidate"),
                        "net_tilt_json": item.get("recentStrength") or item.get("brokerStrength"),
                        "flow_pulse_phase": (item.get("flowPulse") or {}).get("phase"),
                        "cost_zone": (item.get("positionContext") or {}).get("costZone"),
                        "projection_scenario_only": item.get("projection"),
                        "flags": item.get("flags") or [],
                        "broker_pnl_json": None,
                    }
                )

        # 5. Load real Market Pulse from market_pulse.json
        mp_path = bandar_dir / "market_pulse.json"
        if mp_path.is_file():
            mp = json.loads(mp_path.read_text(encoding="utf-8"))
            mp_date = _clean_date(mp.get("dataAsOf"))
            if mp_date:
                mp_rows.append(
                    {
                        "as_of_date": mp_date,
                        "sentiment_json": mp.get("sentiment"),
                        "liquidity_json": mp.get("liquidity"),
                        "foreign_vs_domestic_json": mp.get("foreignVsRetail"),
                        "conglomerates_json": mp.get("conglomerates"),
                        "sector_trends_json": mp.get("sectors"),
                        "source_meta": {
                            "tickDate": _clean_date(mp.get("tickDate")),
                            "orderbookDate": _clean_date(mp.get("orderbookDate")),
                            "schemaVersion": mp.get("schemaVersion"),
                        },
                    }
                )

        # 6. Compute REAL normalized pillar verdicts (Trading & Investasi) from Supabase EOD cache
        target_tickers = sorted((bi_tickers | set(fund_map.keys())) & set(sector_by_ticker.keys()))
        verdict_rows: list[dict[str, Any]] = []
        if target_tickers:
            ticker_list = ",".join(target_tickers)
            eod_resp = client.get(
                f"{sb_url}/rest/v1/idx_eod_bars_cache?select=ticker,latest_date,bars_json&ticker=in.({ticker_list})",
                headers=hdr,
                timeout=30.0,
            )
            eod_resp.raise_for_status()
            for row in eod_resp.json():
                ticker = str(row["ticker"]).upper()
                bars = row.get("bars_json") or []
                latest_date = _clean_date(row.get("latest_date"))
                if not bars or not latest_date:
                    continue
                norm_bars = [
                    {
                        "date": b.get("date") or b.get("d"),
                        "open": b.get("open") or b.get("o"),
                        "high": b.get("high") or b.get("h"),
                        "low": b.get("low") or b.get("l"),
                        "close": b.get("close") or b.get("c"),
                        "volume": b.get("volume") or b.get("v"),
                        "tradeValue": b.get("tradeValue") or b.get("val"),
                    }
                    for b in bars
                    if isinstance(b, dict)
                ]
                for horizon in ("trading", "investasi"):
                    tek_out = evaluate_teknikal_pillar(norm_bars, horizon=horizon, as_of_date=latest_date)
                    verdict_rows.append(
                        {
                            "ticker": ticker,
                            "as_of_date": latest_date,
                            "horizon": horizon,
                            "pillar": "teknikal",
                            "rules_version": tek_out["rulesVersion"],
                            "status": tek_out["status"],
                            "rating": tek_out["rating"],
                            "payload_json": tek_out,
                        }
                    )
                    f_entry = fund_map.get(ticker)
                    f_out = evaluate_fundamental_pillar(
                        fundamentals=f_entry["fund"] if f_entry else None,
                        cash_flow=f_entry["cf"] if f_entry else None,
                        sector=sector_by_ticker.get(ticker),
                        horizon=horizon,
                        as_of_date=f_entry["snap_date"] if f_entry else None,
                    )
                    verdict_rows.append(
                        {
                            "ticker": ticker,
                            "as_of_date": latest_date,
                            "horizon": horizon,
                            "pillar": "fundamental",
                            "rules_version": f_out["rulesVersion"],
                            "status": f_out["status"],
                            "rating": f_out["rating"],
                            "payload_json": f_out,
                        }
                    )

        if dry_run:
            return {
                "ticker_fundamentals_cache": len(fund_rows),
                "daily_layer2_snapshots": len(l2_rows),
                "daily_bandar_intel": len(bi_rows),
                "market_pulse_snapshots": len(mp_rows),
                "daily_pillar_verdicts": len(verdict_rows),
            }

        counts["ticker_fundamentals_cache"] = upsert_batches(
            client, sb_url, hdr, "ticker_fundamentals_cache", fund_rows, "ticker,snap_date"
        )
        counts["daily_layer2_snapshots"] = upsert_batches(
            client, sb_url, hdr, "daily_layer2_snapshots", l2_rows, "ticker,trade_date,slot"
        )
        counts["daily_bandar_intel"] = upsert_batches(
            client, sb_url, hdr, "daily_bandar_intel", bi_rows, "ticker,as_of_date,rules_version"
        )
        counts["market_pulse_snapshots"] = upsert_batches(
            client, sb_url, hdr, "market_pulse_snapshots", mp_rows, "as_of_date"
        )
        counts["daily_pillar_verdicts"] = upsert_batches(
            client, sb_url, hdr, "daily_pillar_verdicts", verdict_rows, "ticker,as_of_date,horizon,pillar,rules_version"
        )

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Modular 2x4 data into Supabase.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = sync_modular_tables(dry_run=args.dry_run)
    print(json.dumps({"ok": True, "dry_run": args.dry_run, "counts": result}, indent=2))


if __name__ == "__main__":
    main()
