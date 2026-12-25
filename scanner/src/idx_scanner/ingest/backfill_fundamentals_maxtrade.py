"""Polite one-off bulk Fundamental backfill from Max Trade MCP -> Supabase.

Uses `run_fundamental_screening` (40 tickers/page, 8 columns/call) sequentially
with a polite pause between requests (default 1.0s) so the server is never loaded.
Stores REAL provider snapshot date (never today's date).
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from idx_scanner.ingest.sync_modular_2x4 import DEFAULT_ENV, load_env_file, upsert_batches
from idx_scanner.pillars.fundamental import classify_altman_zone

COLUMN_GROUPS: list[tuple[str, list[str]]] = [
    (
        "valuation_quality",
        [
            "pe_ttm",
            "pbv",
            "ev_ebitda_ttm",
            "current_valuation__ihsg_pe_ratio_ttm_median",
            "roe_ttm_pct",
            "profitability__net_profit_margin_quarter",
            "market_rank__piotroski_f_score",
            "dividend_yield_pct",
        ],
    ),
    (
        "solvency_pershare",
        [
            "solvency__altman_z_score_modified",
            "debt_to_equity_quarter",
            "solvency__current_ratio_quarter",
            "solvency__interest_coverage_ttm",
            "per_share__current_eps_ttm",
            "per_share__current_book_value_per_share",
            "dividend_payout_ratio_pct",
            "revenue_growth_yoy_pct",
        ],
    ),
    (
        "cashflow_bank",
        [
            "cfo_ttm",
            "fcf_ttm",
            "net_income_growth_yoy_pct",
            "car_pct",
            "npl_gross_pct",
            "ldr_pct",
            "profitability__net_interest_margin_nim",
            "latest_dividend_ex_date",
        ],
    ),
]


def _call_maxtrade(
    client: httpx.Client,
    url: str,
    token: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    resp = client.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        timeout=30.0,
    )
    if resp.status_code == 429:
        raise RuntimeError("HTTP 429 rate limited — stopping politely.")
    resp.raise_for_status()
    text = resp.text.strip()
    if resp.headers.get("content-type", "").startswith("text/event-stream") or text.startswith("data:"):
        payload = None
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("data:") and s[5:].strip() not in ("", "[DONE]"):
                payload = json.loads(s[5:].strip())
        if payload is None:
            return {}
    else:
        payload = json.loads(text)
    if payload.get("error"):
        raise RuntimeError(str(payload["error"]))
    result = payload.get("result") or {}
    if result.get("isError"):
        msg = " ".join(str(c.get("text") or "") for c in (result.get("content") or []) if isinstance(c, dict))
        raise RuntimeError(msg or f"{tool_name} error")
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
            return json.loads(c["text"])
    return result


def _extract_num(val: Any) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if isinstance(val, dict):
        for k in ("value", "raw", "numeric"):
            if isinstance(val.get(k), (int, float)) and not isinstance(val.get(k), bool):
                return float(val[k])
    return None


def _extract_str(val: Any) -> str | None:
    if isinstance(val, str) and val.strip():
        return val.strip()
    if isinstance(val, dict):
        for k in ("value", "raw", "date"):
            if isinstance(val.get(k), str) and val[k].strip():
                return val[k].strip()
    return None


def run_polite_backfill(
    pace: float = 1.0,
    max_pages_per_group: int = 30,
    missing_only: bool = False,
    env_path: Path = DEFAULT_ENV,
) -> dict[str, Any]:
    env = load_env_file(env_path)
    sb_url = (os.environ.get("SUPABASE_URL") or env["SUPABASE_URL"]).rstrip("/")
    sb_key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or env["SUPABASE_SERVICE_ROLE_KEY"]).strip()
    sb_hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}

    mcp_url = (os.environ.get("MAX_TRADE_MCP_URL") or env.get("MAX_TRADE_MCP_URL") or "https://eod.maxlong.my.id/mcp").strip()
    mcp_token = (os.environ.get("MAX_TRADE_MCP_TOKEN") or env.get("MAX_TRADE_MCP_TOKEN") or "").strip()
    if not mcp_token:
        raise RuntimeError("MAX_TRADE_MCP_TOKEN missing.")

    merged: dict[str, dict[str, Any]] = {}
    calls_made = 0
    snap_date: str | None = None

    with httpx.Client() as client:
        # Load master sectors for accurate bank/financial exclusion
        mr = client.get(f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,sector&limit=2000", headers=sb_hdr, timeout=30.0)
        mr.raise_for_status()
        sector_by_ticker = {str(r["ticker"]).upper(): str(r.get("sector") or "") for r in mr.json()}

        if missing_only:
            ex_resp = client.get(
                f"{sb_url}/rest/v1/ticker_fundamentals_cache?select=ticker&limit=2000",
                headers=sb_hdr,
                timeout=30.0,
            )
            ex_resp.raise_for_status()
            already = {str(r["ticker"]).upper() for r in ex_resp.json()}
            missing_list = sorted(t for t in sector_by_ticker if t not in already)
            print(f"[missing-only] already={len(already)} missing={len(missing_list)}", flush=True)
            chunk_size = 8
            for group_name, cols in COLUMN_GROUPS:
                for i in range(0, len(missing_list), chunk_size):
                    chunk = missing_list[i : i + chunk_size]
                    if calls_made > 0 and pace > 0:
                        time.sleep(pace)
                    res = _call_maxtrade(
                        client,
                        mcp_url,
                        mcp_token,
                        "run_fundamental_screening",
                        {
                            "tickers": chunk,
                            "columns": cols,
                            "limit": 40,
                            "filterGroups": [{"logic": "and", "rules": [{"metric": "shares_outstanding", "op": "gte", "value": 0}]}],
                        },
                    )
                    calls_made += 1
                    fetched_days = res.get("fetchedDays") or []
                    if fetched_days and not snap_date:
                        snap_date = str(sorted(fetched_days)[-1])[:10]
                    for rec in res.get("records") or res.get("results") or []:
                        t = str(rec.get("ticker") or "").upper().strip()
                        if not t:
                            continue
                        slot = merged.setdefault(t, {"sector": rec.get("sector") or sector_by_ticker.get(t, ""), "values": {}})
                        vals = rec.get("values") or rec.get("metrics") or rec
                        if isinstance(vals, dict):
                            for col in cols:
                                if col in vals and vals[col] is not None:
                                    slot["values"][col] = vals[col]
                print(f"[group={group_name}] tickers_merged={len(merged)} calls={calls_made}", flush=True)
        else:
            for group_name, cols in COLUMN_GROUPS:
                offset = 0
                pages = 0
                while pages < max_pages_per_group:
                    if calls_made > 0 and pace > 0:
                        time.sleep(pace)
                    res = _call_maxtrade(
                        client,
                        mcp_url,
                        mcp_token,
                        "run_fundamental_screening",
                        {
                            "columns": cols,
                            "limit": 40,
                            "offset": offset,
                            "filterGroups": [{"logic": "and", "rules": [{"metric": "shares_outstanding", "op": "gte", "value": 0}]}],
                            "sort": {"metric": "market_cap", "direction": "desc"},
                        },
                    )
                    calls_made += 1
                    pages += 1

                    fetched_days = res.get("fetchedDays") or []
                    if fetched_days and not snap_date:
                        snap_date = str(sorted(fetched_days)[-1])[:10]

                    records = res.get("records") or res.get("results") or []
                    if not records:
                        break
                    for rec in records:
                        t = str(rec.get("ticker") or "").upper().strip()
                        if not t:
                            continue
                        slot = merged.setdefault(t, {"sector": rec.get("sector") or sector_by_ticker.get(t, ""), "values": {}})
                        vals = rec.get("values") or rec.get("metrics") or rec
                        if isinstance(vals, dict):
                            for col in cols:
                                if col in vals and vals[col] is not None:
                                    slot["values"][col] = vals[col]

                    pag = res.get("pagination") or {}
                    next_off = pag.get("nextOffset")
                    if next_off is None or next_off <= offset:
                        break
                    offset = int(next_off)

                print(f"[group={group_name}] pages={pages} tickers_merged={len(merged)} calls={calls_made}", flush=True)

        if not snap_date:
            raise RuntimeError("Provider did not return fetchedDays snapshot date.")

        rows: list[dict[str, Any]] = []
        for ticker, info in merged.items():
            v = info["values"]
            sec = sector_by_ticker.get(ticker) or str(info.get("sector") or "")
            is_fin = any(k in sec.lower() for k in ("financ", "bank", "keuangan"))
            altman = _extract_num(v.get("solvency__altman_z_score_modified"))
            zone, reason = classify_altman_zone(altman, is_fin)
            fund_json = {
                "fetched_at": snap_date,
                "per_ttm": _extract_num(v.get("pe_ttm")),
                "pbv": _extract_num(v.get("pbv")),
                "ev_ebitda": _extract_num(v.get("ev_ebitda_ttm")),
                "ihsg_per_median": _extract_num(v.get("current_valuation__ihsg_pe_ratio_ttm_median")),
                "roe": _extract_num(v.get("roe_ttm_pct")),
                "npm": _extract_num(v.get("profitability__net_profit_margin_quarter")),
                "piotroski": _extract_num(v.get("market_rank__piotroski_f_score")),
                "dividend_yield": _extract_num(v.get("dividend_yield_pct")),
                "payout_ratio": _extract_num(v.get("dividend_payout_ratio_pct")),
                "altman_z": altman,
                "der": _extract_num(v.get("debt_to_equity_quarter")),
                "current_ratio": _extract_num(v.get("solvency__current_ratio_quarter")),
                "interest_coverage": _extract_num(v.get("solvency__interest_coverage_ttm")),
                "eps_ttm": _extract_num(v.get("per_share__current_eps_ttm")),
                "bvps": _extract_num(v.get("per_share__current_book_value_per_share")),
                "rev_growth_yoy": _extract_num(v.get("revenue_growth_yoy_pct")),
                "ni_growth_yoy": _extract_num(v.get("net_income_growth_yoy_pct")),
                "car_pct": _extract_num(v.get("car_pct")),
                "npl_gross_pct": _extract_num(v.get("npl_gross_pct")),
                "ldr_pct": _extract_num(v.get("ldr_pct")),
                "nim_pct": _extract_num(v.get("profitability__net_interest_margin_nim")),
                "latest_dividend_ex_date": _extract_str(v.get("latest_dividend_ex_date")),
            }
            cf_json = {
                "snap_date": snap_date,
                "cfo_ttm": _extract_num(v.get("cfo_ttm")),
                "fcf_ttm": _extract_num(v.get("fcf_ttm")),
            }
            rows.append(
                {
                    "ticker": ticker,
                    "snap_date": snap_date,
                    "source_provider": "max-trade",
                    "is_financial_sector": is_fin,
                    "fundamentals_json": fund_json,
                    "cash_flow_json": cf_json,
                    "dividends_json": [],
                    "altman_zone": zone,
                    "altman_exclude_reason": reason,
                }
            )

        upserted = upsert_batches(
            client, sb_url, sb_hdr, "ticker_fundamentals_cache", rows, "ticker,snap_date"
        )

    return {
        "ok": True,
        "provider": "max-trade",
        "snap_date": snap_date,
        "calls_made": calls_made,
        "tickers_upserted": upserted,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Polite one-off fundamental backfill from Max Trade MCP.")
    parser.add_argument("--pace", type=float, default=1.0)
    parser.add_argument("--missing-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run_polite_backfill(pace=args.pace, missing_only=args.missing_only), indent=2))


if __name__ == "__main__":
    main()
