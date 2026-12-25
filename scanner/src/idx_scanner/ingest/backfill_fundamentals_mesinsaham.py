"""10-Day Rolling Quota-Safe Mesinsaham Fundamental Backfill -> Supabase.

Cycle design (respecting Mesinsaham's hard 100 calls/day cap, reset 00:00 WIB):
  - Default mode (--fundamentals-only): 1 call/ticker (`get_fundamentals`),
    default --max-calls 90 (reserves 10 calls/day for EOD OB/Tick) ->
    ~90-100 stocks/day, completing ~900+ IDX tickers every 10 days!
  - Optional --with-cashflow: 2 calls/ticker (`get_fundamentals` + `get_cash_flow`),
    automatically caps tickers to max_calls // 2 per run.
  - Prioritizes: (1) tickers never fetched yet, (2) oldest snap_date first.
  - Hard-stops cleanly the moment quota limit or HTTP 429 is returned.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from idx_scanner.ingest.sync_modular_2x4 import DEFAULT_ENV, load_env_file, upsert_batches
from idx_scanner.pillars.fundamental import classify_altman_zone

WIB = timezone(timedelta(hours=7))
DEFAULT_BANDAR_ENV = Path(r"D:\Saham2026\bandarmology-dashboard\.env.local")


def _call_mesinsaham_tool(
    client: httpx.Client,
    *,
    server_url: str,
    api_key: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Standalone Streamable-HTTP MCP tool call (zero local D: path dependency)."""
    resp = client.post(
        server_url,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
        timeout=25.0,
    )
    if resp.status_code == 429:
        raise RuntimeError("HTTP 429: batas kuota harian Mesinsaham tercapai.")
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
        msg = " ".join(
            str(c.get("text") or "") for c in (result.get("content") or []) if isinstance(c, dict)
        )
        raise RuntimeError(msg or f"MCP tool {tool_name} error")
    for c in result.get("content") or []:
        if isinstance(c, dict) and c.get("type") == "text" and c.get("text"):
            return json.loads(c["text"])
    return result


def _select_next_batch(
    universe: list[dict[str, Any]],
    existing_dates: dict[str, str],
    limit: int,
    stale_days: int = 10,
) -> list[dict[str, Any]]:
    """Return un-fetched tickers first, then oldest snapshots >= stale_days old."""
    cutoff = (datetime.now(WIB).date() - timedelta(days=stale_days)).isoformat()
    missing = [u for u in universe if u["ticker"] not in existing_dates]
    stale = [
        u for u in universe
        if u["ticker"] in existing_dates and existing_dates[u["ticker"]] <= cutoff
    ]
    # Sort missing by market_cap desc (most liquid/important stocks first!)
    missing.sort(key=lambda u: float(u.get("market_cap") or 0), reverse=True)
    # Sort stale oldest-first
    stale.sort(key=lambda u: existing_dates[u["ticker"]])
    return (missing + stale)[:limit]


def run_backfill(
    *,
    max_calls: int = 90,
    with_cashflow: bool = False,
    pace_seconds: float = 1.8,
    stale_days: int = 10,
    env_path: Path = DEFAULT_ENV,
    mesinsaham_env_path: Path = DEFAULT_BANDAR_ENV,
    dry_run: bool = False,
) -> dict[str, Any]:
    env = load_env_file(env_path)
    ms_env = load_env_file(mesinsaham_env_path)
    sb_url = (os.environ.get("SUPABASE_URL") or env.get("SUPABASE_URL") or "").rstrip("/")
    sb_key = (os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or env.get("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
    sb_hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}

    api_key = (os.environ.get("MCP_API_KEY") or env.get("MCP_API_KEY") or ms_env.get("MCP_API_KEY") or "").strip()
    server_url = (
        os.environ.get("MCP_SERVER_URL")
        or env.get("MCP_SERVER_URL")
        or ms_env.get("MCP_SERVER_URL")
        or "https://api.mesinsaham.id/mcp"
    ).strip()

    with httpx.Client() as client:
        master_resp = client.get(
            f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,sector,market_cap&limit=2000",
            headers=sb_hdr,
            timeout=30.0,
        )
        master_resp.raise_for_status()
        universe = [
            {
                "ticker": str(r["ticker"]).upper(),
                "sector": str(r.get("sector") or ""),
                "market_cap": float(r.get("market_cap") or 0),
            }
            for r in master_resp.json()
            if r.get("ticker")
        ]

        ex_resp = client.get(
            f"{sb_url}/rest/v1/ticker_fundamentals_cache?select=ticker,snap_date&order=snap_date.desc&limit=3000",
            headers=sb_hdr,
            timeout=30.0,
        )
        ex_resp.raise_for_status()
        existing_dates: dict[str, str] = {}
        for r in ex_resp.json():
            t = str(r["ticker"]).upper()
            d = str(r["snap_date"])[:10]
            if t not in existing_dates or d > existing_dates[t]:
                existing_dates[t] = d

        per_ticker_calls = 2 if with_cashflow else 1
        max_tickers = max(1, max_calls // per_ticker_calls)
        batch = _select_next_batch(universe, existing_dates, limit=max_tickers, stale_days=stale_days)

        if dry_run or not api_key:
            return {
                "ok": True,
                "dry_run": True,
                "reason": "no_api_key" if not api_key else "requested",
                "universe_size": len(universe),
                "already_cached": len(existing_dates),
                "planned_tickers": len(batch),
                "planned_calls": len(batch) * per_ticker_calls,
                "sample_next": [b["ticker"] for b in batch[:15]],
            }

        rows_to_upsert: list[dict[str, Any]] = []
        calls_used = 0
        stopped_reason: str | None = None

        for item in batch:
            ticker = item["ticker"]
            sector = item["sector"]
            is_fin = any(k in sector.lower() for k in ("financ", "bank", "keuangan"))
            try:
                if calls_used > 0 and pace_seconds > 0:
                    time.sleep(pace_seconds)
                f_res = _call_mesinsaham_tool(
                    client,
                    server_url=server_url,
                    api_key=api_key,
                    tool_name="get_fundamentals",
                    arguments={"symbol": ticker},
                )
                calls_used += 1
                fund = f_res.get("data") if isinstance(f_res.get("data"), dict) else f_res
                if not isinstance(fund, dict) or not fund:
                    continue

                cf: dict[str, Any] = {}
                if with_cashflow and calls_used < max_calls:
                    time.sleep(pace_seconds)
                    c_res = _call_mesinsaham_tool(
                        client,
                        server_url=server_url,
                        api_key=api_key,
                        tool_name="get_cash_flow",
                        arguments={"symbol": ticker},
                    )
                    calls_used += 1
                    raw_cf = c_res.get("data") if "data" in c_res else c_res
                    if isinstance(raw_cf, list) and raw_cf:
                        cf = raw_cf[-1]
                    elif isinstance(raw_cf, dict):
                        cf = raw_cf

                snap_date = str(fund.get("fetched_at") or datetime.now(WIB).date().isoformat())[:10]
                zone, reason = classify_altman_zone(fund.get("altman_z"), is_fin)
                rows_to_upsert.append(
                    {
                        "ticker": ticker,
                        "snap_date": snap_date,
                        "source_provider": "mesinsaham",
                        "is_financial_sector": is_fin,
                        "fundamentals_json": fund,
                        "cash_flow_json": cf,
                        "dividends_json": [],
                        "altman_zone": zone,
                        "altman_exclude_reason": reason,
                    }
                )
            except Exception as exc:
                msg = str(exc)
                if "100" in msg or "429" in msg or "kuota" in msg.lower() or "batas" in msg.lower():
                    stopped_reason = msg[:160]
                    break
                continue

        upserted = upsert_batches(
            client, sb_url, sb_hdr, "ticker_fundamentals_cache", rows_to_upsert, "ticker,snap_date"
        )
        return {
            "ok": True,
            "dry_run": False,
            "calls_used": calls_used,
            "upserted": upserted,
            "stopped_reason": stopped_reason,
            "remaining_estimate": max(0, len(universe) - len(existing_dates) - upserted),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="10-day rolling Mesinsaham fundamental backfill.")
    parser.add_argument("--max-calls", type=int, default=90)
    parser.add_argument("--with-cashflow", action="store_true")
    parser.add_argument("--pace", type=float, default=1.8)
    parser.add_argument("--stale-days", type=int, default=10)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    out = run_backfill(
        max_calls=args.max_calls,
        with_cashflow=args.with_cashflow,
        pace_seconds=args.pace,
        stale_days=args.stale_days,
        dry_run=args.dry_run,
    )
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
