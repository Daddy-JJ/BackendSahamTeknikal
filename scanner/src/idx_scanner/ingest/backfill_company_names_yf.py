"""Fetch official IDX company names from yfinance (<TICKER>.JK).

Writes cleanly to:
  - frontend/src/data/company_names.json (immediate UI availability)
  - Supabase idx_ticker_master.company_name (automatically if column exists)
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import httpx
import yfinance as yf

from idx_scanner.ingest.sync_modular_2x4 import DEFAULT_ENV, load_env_file

OUT_JSON = Path(__file__).resolve().parents[5] / "frontend" / "src" / "data" / "company_names.json"


def fetch_official_names(limit: int = 80, pace: float = 0.25, env_path: Path = DEFAULT_ENV) -> dict[str, object]:
    env = load_env_file(env_path)
    sb_url = env["SUPABASE_URL"].rstrip("/")
    sb_key = env["SUPABASE_SERVICE_ROLE_KEY"]
    hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}

    existing: dict[str, str] = {}
    if OUT_JSON.is_file():
        try:
            existing = json.loads(OUT_JSON.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    with httpx.Client() as client:
        r = client.get(
            f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,market_cap&order=market_cap.desc.nullslast&limit=2000",
            headers=hdr,
            timeout=30.0,
        )
        r.raise_for_status()
        ordered = [str(row["ticker"]).upper() for row in r.json() if row.get("ticker")]

    missing = [t for t in ordered if t not in existing][:limit]
    fetched = 0
    for idx, ticker in enumerate(missing):
        try:
            if idx > 0 and pace > 0:
                time.sleep(pace)
            info = yf.Ticker(f"{ticker}.JK").info or {}
            name = str(info.get("longName") or info.get("shortName") or "").strip()
            if name:
                existing[ticker] = name
                fetched += 1
        except Exception:
            continue

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps(dict(sorted(existing.items())), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Check if Supabase idx_ticker_master.company_name column exists & update safely
    db_updated = 0
    with httpx.Client() as client:
        probe = client.get(f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,company_name&limit=1", headers=hdr, timeout=15.0)
        if probe.status_code < 300:
            # Update newly fetched names into idx_ticker_master.company_name
            for t in missing:
                if t in existing:
                    pr = client.patch(
                        f"{sb_url}/rest/v1/idx_ticker_master?ticker=eq.{t}",
                        headers={**hdr, "Prefer": "return=minimal"},
                        json={"company_name": existing[t]},
                        timeout=10.0,
                    )
                    if pr.status_code < 300:
                        db_updated += 1

    return {
        "ok": True,
        "fetched_new": fetched,
        "total_names": len(existing),
        "remaining_universe": max(0, len(ordered) - len(existing)),
        "db_updated": db_updated,
        "json_path": str(OUT_JSON),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch official company names from yfinance.")
    parser.add_argument("--limit", type=int, default=80)
    parser.add_argument("--pace", type=float, default=0.25)
    args = parser.parse_args()
    print(json.dumps(fetch_official_names(limit=args.limit, pace=args.pace), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
