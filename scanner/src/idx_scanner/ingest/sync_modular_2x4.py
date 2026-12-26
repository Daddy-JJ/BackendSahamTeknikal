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
from idx_scanner.shared.brokers import (
    BROKER_DISCLAIMER,
    get_broker_category,
    get_broker_info,
    is_retail_proxy,
)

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


def build_kalender_matrix(dashboard: dict[str, Any]) -> dict[str, Any] | None:
    """Build canonical Kalender Flow matrix from dashboard.json.

    Normalizes broker categories through the single shared brokers.idx.json registry
    (CC/DX/NI/OD = bumn, BB/AZ/LG = local, YP/KK = foreign + isRetailApp=True).
    Preserves missing daily cells (never fills missing days with 0).
    """
    raw_pairs = dashboard.get("pairs")
    raw_dates = dashboard.get("dates")
    if not isinstance(raw_pairs, list) or not isinstance(raw_dates, list) or not raw_pairs:
        return None

    meta = dashboard.get("meta") if isinstance(dashboard.get("meta"), dict) else {}
    raw_tickers = dashboard.get("tickers") if isinstance(dashboard.get("tickers"), dict) else {}
    dates = sorted({d for d in (_clean_date(x) for x in raw_dates) if d})
    if not dates:
        return None

    pairs_out: list[dict[str, Any]] = []
    needed_tickers: set[str] = set()
    broker_dates: list[str] = []

    for pair in raw_pairs:
        if not isinstance(pair, dict):
            continue
        broker_code = str(pair.get("broker") or "").strip().upper()
        ticker = str(pair.get("ticker") or "").strip().upper()
        if not broker_code or not ticker:
            continue
        needed_tickers.add(ticker)
        b_info = get_broker_info(broker_code)
        b_cat = get_broker_category(broker_code)
        raw_flow = pair.get("flow") if isinstance(pair.get("flow"), dict) else {}
        flow_clean: dict[str, float] = {}
        for dk, dv in raw_flow.items():
            d_clean = _clean_date(dk)
            if d_clean and dv is not None:
                try:
                    flow_clean[d_clean] = round(float(dv), 1)
                    broker_dates.append(d_clean)
                except (TypeError, ValueError):
                    continue
        score_raw = pair.get("score")
        score_val = score_raw.get("score") if isinstance(score_raw, dict) else score_raw
        pairs_out.append(
            {
                "code": str(pair.get("code") or f"{broker_code}-{ticker}"),
                "broker": broker_code,
                "brokerName": b_info["name"],
                "brokerCategory": b_cat,
                "isRetailApp": is_retail_proxy(broker_code),
                "ticker": ticker,
                "net24": pair.get("net24"),
                "net66": pair.get("net66"),
                "buyDays": pair.get("buyDays"),
                "sellDays": pair.get("sellDays"),
                "buyRatio": pair.get("buyRatio"),
                "netCost": pair.get("netCost"),
                "close": pair.get("close"),
                "unreal": pair.get("unreal"),
                "absorp": pair.get("absorp"),
                "chgPeriod": pair.get("chgPeriod"),
                "verdict": pair.get("verdict"),
                "score": score_val,
                "flow": flow_clean,
                "weekly": pair.get("weekly") if isinstance(pair.get("weekly"), dict) else {},
            }
        )

    if not pairs_out:
        return None

    tickers_out: dict[str, dict[str, Any]] = {}
    for tk in sorted(needed_tickers):
        tinfo = raw_tickers.get(tk) if isinstance(raw_tickers.get(tk), dict) else {}
        chg_map = tinfo.get("chg") if isinstance(tinfo.get("chg"), dict) else {}
        close_map = tinfo.get("close") if isinstance(tinfo.get("close"), dict) else {}
        latest_close_date = max(close_map.keys()) if close_map else None
        tickers_out[tk] = {
            "chg": {d: chg_map[d] for d in dates if d in chg_map and chg_map[d] is not None},
            "closeLatest": close_map.get(latest_close_date) if latest_close_date else None,
            "closeDate": _clean_date(latest_close_date),
            "chgPeriod": tinfo.get("chgPeriod"),
        }

    period = meta.get("period") if isinstance(meta.get("period"), dict) else None
    eod_as_of = _clean_date(meta.get("dataAsOf") or (period or {}).get("end"))
    broker_as_of = max(broker_dates) if broker_dates else None

    return {
        "schemaVersion": "kalender-1.0.0",
        "unit": "Rp Miliar",
        "dataAsOf": eod_as_of,
        "brokerAsOf": broker_as_of,
        "period": period,
        "sampleNote": meta.get("sampleNote"),
        "disclaimer": BROKER_DISCLAIMER,
        "dates": dates,
        "weeks": dashboard.get("weeks") if isinstance(dashboard.get("weeks"), dict) else {},
        "ihsg": dashboard.get("ihsg") if isinstance(dashboard.get("ihsg"), dict) else {},
        "tickers": tickers_out,
        "pairs": pairs_out,
    }


def _merge_market_pulse_row(
    mp: dict[str, Any],
    mp_date: str,
    kalender_matrix: dict[str, Any] | None,
    existing_fvd: dict[str, Any] | None = None,
    existing_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge Market Pulse with optional Kalender Flow matrix without silently wiping live data."""
    fvd = dict(mp.get("foreignVsRetail") or {})
    meta_out: dict[str, Any] = {
        "tickDate": _clean_date(mp.get("tickDate")),
        "orderbookDate": _clean_date(mp.get("orderbookDate")),
        "brokerCalendarDate": None,
        "eodCalendarDate": None,
        "schemaVersion": mp.get("schemaVersion"),
    }
    if kalender_matrix is not None:
        fvd["kalenderMatrix"] = kalender_matrix
        meta_out["brokerCalendarDate"] = kalender_matrix.get("brokerAsOf")
        meta_out["eodCalendarDate"] = kalender_matrix.get("dataAsOf")
    elif isinstance(existing_fvd, dict) and existing_fvd.get("kalenderMatrix"):
        fvd["kalenderMatrix"] = existing_fvd["kalenderMatrix"]
        if isinstance(existing_meta, dict):
            meta_out["brokerCalendarDate"] = existing_meta.get("brokerCalendarDate")
            meta_out["eodCalendarDate"] = existing_meta.get("eodCalendarDate")
    return {
        "as_of_date": mp_date,
        "sentiment_json": mp.get("sentiment"),
        "liquidity_json": mp.get("liquidity"),
        "foreign_vs_domestic_json": fvd,
        "conglomerates_json": mp.get("conglomerates"),
        "sector_trends_json": mp.get("sectors"),
        "source_meta": meta_out,
    }


def sync_modular_tables(
    *,
    env_path: Path = DEFAULT_ENV,
    bandar_dir: Path = DEFAULT_BANDAR_DIR,
    dry_run: bool = False,
    only_market_pulse: bool = False,
    only_bandar_l2: bool = False,
) -> dict[str, int]:
    if only_market_pulse and only_bandar_l2:
        raise ValueError("Choose at most one of --only-market-pulse or --only-bandar-l2.")

    env = load_env_file(env_path)
    sb_url = env["SUPABASE_URL"].rstrip("/")
    sb_key = env["SUPABASE_SERVICE_ROLE_KEY"]
    hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}

    want_master = not only_market_pulse and not only_bandar_l2
    want_fund = not only_market_pulse and not only_bandar_l2
    want_bandar_l2 = not only_market_pulse
    want_mp = not only_bandar_l2

    counts: dict[str, int] = {}
    with httpx.Client() as client:
        # 1. Load master sectors from Supabase only when computing fundamental/verdict rows
        sector_by_ticker: dict[str, str] = {}
        if want_master:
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
        if want_fund and mcp_path.is_file():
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
        if want_bandar_l2 and radar_path.is_file():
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
        if want_bandar_l2 and bi_path.is_file():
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
                def _norm_broker_obj(raw_b: Any) -> dict[str, Any] | None:
                    if not isinstance(raw_b, dict) or not raw_b.get("brokerCode"):
                        return None
                    code = str(raw_b["brokerCode"]).strip().upper()
                    info = get_broker_info(code)
                    return {
                        **raw_b,
                        "brokerCode": code,
                        "brokerName": info["name"],
                        "brokerCategory": get_broker_category(code),
                        "isRetailApp": is_retail_proxy(code),
                    }
                norm_leader = _norm_broker_obj(camp.get("leader"))
                norm_candidate = _norm_broker_obj(camp.get("leaderCandidate"))
                pos_ctx = item.get("positionContext") or {}
                fp = item.get("flowPulse") or {}
                screener_meta = {
                    "schemaVersion": "screener-meta-1.0.0",
                    "observedFlowSessions": item.get("observedFlowSessions"),
                    "lastClose": item.get("lastClose"),
                    "inLq45": bool(item.get("inLq45")),
                    "inCore15": bool(item.get("inCore15")),
                    "windowsIdr": fp.get("windowsIdr") or {},
                    "phaseLabelId": fp.get("phaseLabelId"),
                    "costGapPct": pos_ctx.get("costGapPct"),
                    "underwater": pos_ctx.get("underwater"),
                    "extendedAboveCost": pos_ctx.get("extendedAboveCost"),
                    "leaderLotShare": pos_ctx.get("leaderLotShare"),
                    "netToGrossPurity": pos_ctx.get("netToGrossPurity"),
                    "presets": item.get("presets") or [],
                    "flagDescriptions": (item.get("flagDescriptions") or [])[:4],
                    "rawStatus": raw_status,
                }
                # shortcut: storing Screener 21D metadata in broker_pnl_json avoids a SQL
                # migration while Broker P/L is unused. Move to screener_meta_json before
                # enabling a Broker P/L writer so the two payloads never overwrite each other.
                bi_rows.append(
                    {
                        "ticker": ticker,
                        "as_of_date": as_of,
                        "rules_version": rules_ver,
                        "history_status": hist_status,
                        "leader_json": norm_leader,
                        "leader_candidate_json": norm_candidate,
                        "net_tilt_json": item.get("recentStrength") or item.get("brokerStrength"),
                        "flow_pulse_phase": fp.get("phase"),
                        "cost_zone": pos_ctx.get("costZone"),
                        "projection_scenario_only": item.get("projection"),
                        "flags": item.get("flags") or [],
                        "broker_pnl_json": screener_meta,
                    }
                )

        # 5. Load real Market Pulse from market_pulse.json + canonical Kalender Flow matrix from dashboard.json
        if want_mp:
            kalender_matrix: dict[str, Any] | None = None
            dash_path = bandar_dir / "dashboard.json"
            if dash_path.is_file():
                kalender_matrix = build_kalender_matrix(json.loads(dash_path.read_text(encoding="utf-8")))

            mp_path = bandar_dir / "market_pulse.json"
            if mp_path.is_file():
                mp = json.loads(mp_path.read_text(encoding="utf-8"))
                mp_date = _clean_date(mp.get("dataAsOf"))
                if mp_date:
                    existing_fvd: dict[str, Any] | None = None
                    existing_meta: dict[str, Any] | None = None
                    if kalender_matrix is None:
                        prev_resp = client.get(
                            f"{sb_url}/rest/v1/market_pulse_snapshots?select=foreign_vs_domestic_json,source_meta&as_of_date=eq.{mp_date}&limit=1",
                            headers=hdr,
                            timeout=20.0,
                        )
                        if prev_resp.status_code == 200 and prev_resp.json():
                            prev_row = prev_resp.json()[0]
                            existing_fvd = prev_row.get("foreign_vs_domestic_json")
                            existing_meta = prev_row.get("source_meta")
                            print(
                                f"WARNING: dashboard.json missing/empty — preserving existing kalenderMatrix for {mp_date}."
                            )
                    mp_rows.append(
                        _merge_market_pulse_row(mp, mp_date, kalender_matrix, existing_fvd, existing_meta)
                    )

        # 6. Compute REAL normalized pillar verdicts (Trading & Investasi) from Supabase EOD cache
        target_tickers = [] if (only_market_pulse or only_bandar_l2) else sorted((bi_tickers | set(fund_map.keys())) & set(sector_by_ticker.keys()))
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
                norm_bars = [nb for b in bars if (nb := normalize_eod_bar(b)) is not None]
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

        if only_market_pulse:
            counts["market_pulse_snapshots"] = upsert_batches(
                client, sb_url, hdr, "market_pulse_snapshots", mp_rows, "as_of_date"
            )
            return counts

        if only_bandar_l2:
            counts["daily_layer2_snapshots"] = upsert_batches(
                client, sb_url, hdr, "daily_layer2_snapshots", l2_rows, "ticker,trade_date,slot"
            )
            counts["daily_bandar_intel"] = upsert_batches(
                client, sb_url, hdr, "daily_bandar_intel", bi_rows, "ticker,as_of_date,rules_version"
            )
            return counts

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


def normalize_eod_bar(b: Any) -> dict[str, Any] | None:
    """Decode compact 8-element EOD tuple [date, o, h, l, c, vol, val, freq] or dict."""
    if isinstance(b, dict):
        return {
            "date": b.get("date") or b.get("d"),
            "open": b.get("open") if b.get("open") is not None else b.get("o"),
            "high": b.get("high") if b.get("high") is not None else b.get("h"),
            "low": b.get("low") if b.get("low") is not None else b.get("l"),
            "close": b.get("close") if b.get("close") is not None else b.get("c"),
            "volume": b.get("volume") if b.get("volume") is not None else b.get("v"),
            "tradeValue": b.get("tradeValue") if b.get("tradeValue") is not None else b.get("val"),
        }
    if isinstance(b, (list, tuple)) and len(b) >= 5:
        return {
            "date": b[0],
            "open": b[1],
            "high": b[2],
            "low": b[3],
            "close": b[4],
            "volume": b[5] if len(b) > 5 else None,
            "tradeValue": b[6] if len(b) > 6 else None,
        }
    return None


def recompute_verdicts_from_supabase(
    *,
    env_path: Path = DEFAULT_ENV,
    scope: str = "tracked",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Recompute daily_pillar_verdicts directly from latest Supabase cache rows.

    Reads latest `ticker_fundamentals_cache` (never overwrites it!), `idx_eod_bars_cache`
    (decodes compact 8-element tuples!), `idx_ticker_master`, and `daily_bandar_intel`.
    """
    env = load_env_file(env_path)
    sb_url = env["SUPABASE_URL"].rstrip("/")
    sb_key = env["SUPABASE_SERVICE_ROLE_KEY"]
    hdr = {
        "apikey": sb_key,
        "Authorization": f"Bearer {sb_key}",
        "Content-Type": "application/json",
    }

    with httpx.Client(timeout=40.0) as client:
        master = client.get(
            f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,sector&limit=2000",
            headers=hdr,
        ).json()
        sector_by_ticker = {str(r["ticker"]).upper(): r.get("sector") for r in master}

        bi_rows = client.get(
            f"{sb_url}/rest/v1/daily_bandar_intel?select=ticker&limit=500",
            headers=hdr,
        ).json()
        bi_tickers = {str(r["ticker"]).upper() for r in bi_rows}

        # Paginate ticker_fundamentals_cache (ordered desc so first row per ticker is latest)
        fund_map: dict[str, dict[str, Any]] = {}
        start = 0
        while True:
            resp = client.get(
                f"{sb_url}/rest/v1/ticker_fundamentals_cache?select=ticker,snap_date,source_provider,fundamentals_json,cash_flow_json&order=snap_date.desc",
                headers={**hdr, "Range": f"{start}-{start + 999}"},
            )
            resp.raise_for_status()
            chunk = resp.json()
            for r in chunk:
                tk = str(r["ticker"]).upper()
                if tk not in fund_map:
                    fund_map[tk] = {
                        "snap_date": _clean_date(r.get("snap_date")),
                        "source_provider": r.get("source_provider") or "max-trade",
                        "fund": r.get("fundamentals_json") or {},
                        "cf": r.get("cash_flow_json") or {},
                    }
            if len(chunk) < 1000:
                break
            start += 1000

        target_tickers = sorted(
            (set(sector_by_ticker.keys()) if scope == "all" else bi_tickers) & set(sector_by_ticker.keys())
        )
        verdict_rows: list[dict[str, Any]] = []
        # Fetch EOD bars in chunks of 50 to avoid huge URLs
        for i in range(0, len(target_tickers), 50):
            batch_tk = target_tickers[i : i + 50]
            eod_resp = client.get(
                f"{sb_url}/rest/v1/idx_eod_bars_cache?select=ticker,latest_date,bars_json&ticker=in.({','.join(batch_tk)})",
                headers=hdr,
            )
            eod_resp.raise_for_status()
            for row in eod_resp.json():
                ticker = str(row["ticker"]).upper()
                latest_date = _clean_date(row.get("latest_date"))
                norm_bars = [nb for b in (row.get("bars_json") or []) if (nb := normalize_eod_bar(b)) is not None]
                if not norm_bars or not latest_date:
                    continue
                f_entry = fund_map.get(ticker)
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
                    f_out = evaluate_fundamental_pillar(
                        fundamentals=f_entry["fund"] if f_entry else None,
                        cash_flow=f_entry["cf"] if f_entry else None,
                        sector=sector_by_ticker.get(ticker),
                        horizon=horizon,
                        as_of_date=f_entry["snap_date"] if f_entry else None,
                    )
                    if f_entry and f_entry.get("source_provider"):
                        f_out["source"]["provider"] = f_entry["source_provider"]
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

        fund_inv_stats: dict[str, int] = {}
        tek_trd_stats: dict[str, int] = {}
        for v in verdict_rows:
            if v["pillar"] == "fundamental" and v["horizon"] == "investasi":
                fund_inv_stats[v["status"]] = fund_inv_stats.get(v["status"], 0) + 1
            if v["pillar"] == "teknikal" and v["horizon"] == "trading":
                tek_trd_stats[v["status"]] = tek_trd_stats.get(v["status"], 0) + 1

        if dry_run:
            return {
                "scope": scope,
                "tickers": len(target_tickers),
                "daily_pillar_verdicts": len(verdict_rows),
                "fundamental_investasi_status": fund_inv_stats,
                "teknikal_trading_status": tek_trd_stats,
            }

        written = upsert_batches(
            client,
            sb_url,
            hdr,
            "daily_pillar_verdicts",
            verdict_rows,
            "ticker,as_of_date,horizon,pillar,rules_version",
        )
        return {
            "scope": scope,
            "tickers": len(target_tickers),
            "daily_pillar_verdicts": written,
            "fundamental_investasi_status": fund_inv_stats,
            "teknikal_trading_status": tek_trd_stats,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Modular 2x4 data into Supabase.")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only-market-pulse", action="store_true")
    parser.add_argument("--only-bandar-l2", action="store_true")
    parser.add_argument("--recompute-verdicts", action="store_true")
    parser.add_argument("--verdict-scope", choices=["tracked", "all"], default="tracked")
    args = parser.parse_args()
    if args.recompute_verdicts:
        result = recompute_verdicts_from_supabase(scope=args.verdict_scope, dry_run=args.dry_run)
        print(json.dumps({"ok": True, "dry_run": args.dry_run, "result": result}, indent=2))
        return
    result = sync_modular_tables(
        dry_run=args.dry_run,
        only_market_pulse=args.only_market_pulse,
        only_bandar_l2=args.only_bandar_l2,
    )
    print(json.dumps({"ok": True, "dry_run": args.dry_run, "counts": result}, indent=2))


if __name__ == "__main__":
    main()
