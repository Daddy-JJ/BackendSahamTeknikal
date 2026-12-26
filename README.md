# SahamTeknikal Backend — Quantitative Scanner & Cloud Sync Engine (v3)

Python 3.12 quantitative backbone for **SahamTeknikal** (`SahamTeknikal-Prod` / `vsdfegfapxyjighkhuxb`). Hosts both the existing nightly Max Trade sync and the isolated **Modular 2×4 Pillars**, **10-day rolling Mesinsaham fundamental backfill**, and **`yfinance` official company name fetcher**.

---

## Directory Structure

```text
backend/
├── .github/workflows/
│   ├── scheduled-broker-flow.yml           # Mon-Fri 18:30 / 20:00 / 22:00 WIB (Max Trade -> Supabase)
│   └── scheduled-fundamental-backfill.yml  # Daily 00:15 WIB (Mesinsaham <=90 call/day -> Supabase)
├── scanner/
│   ├── src/idx_scanner/
│   │   ├── shared/
│   │   │   ├── brokers.idx.json            # Canonical 61-broker registry (intermediary only)
│   │   │   ├── brokers.py                  # BUMN / foreign / local + separated retail_proxy tags
│   │   │   └── tick_utils.py               # Canonical round_tick (_depth guard) & compute_ara_arb
│   │   ├── contracts/
│   │   │   └── provenance_guard.py         # PillarOutput<T> & SourceStamp validators
│   │   ├── pillars/
│   │   │   ├── fundamental/                # Bank-aware Altman Z, Fair Value (no fake defaults), Rating A-D
│   │   │   ├── teknikal/                   # Wilder ATR(14), SMA-EMA, fractal t-3, net R:R, bar sanitizer
│   │   │   └── bandarmologi/               # flow_dominance (>=80% cov), position_21d (R1/MAX), microstructure_l2 (>=2 metrics & >=50% weight)
│   │   ├── market_context/                 # 6-factor sentiment (>=4/6 cov), RRG quadrants, conglomerates
│   │   ├── ingest/
│   │   │   ├── sync_modular_2x4.py         # Idempotent upsert (--only-market-pulse / --only-bandar-l2 skip unused inputs & preserve kalenderMatrix)
│   │   │   ├── backfill_fundamentals_maxtrade.py    # One-off polite backfill (936/936 master tickers via Max Trade MCP)
│   │   │   ├── backfill_fundamentals_mesinsaham.py  # Cloud-standalone 10-day rolling queue (<=90 calls)
│   │   │   └── backfill_company_names_yf.py         # Official PT Tbk names via yfinance (910/936 synced)
│   │   ├── broker_flow.py                  # Uses shared.brokers + atomic buy/net cost pairing
│   │   ├── daily_broker_flow_sync.py       # Guards truncated quadrant turnover
│   │   ├── mcp_bulk_sync.py                # Nightly EOD / Dashboard / 3-Rule sync
│   │   ├── smart_money.py                  # 3-factor scoring, contributors, breadth comparator
│   │   └── technical_rules.py              # Delegates round_idx_tick to shared.tick_utils
│   └── tests/                              # 36 passing pytest unit tests
└── supabase/migrations/
    ├── 20261121_broker_flow_schema.sql     # Cleaned stale cron URL
    ├── 20261124_broker_flow_ticker_horizons.sql
    ├── 20261128125100_redevelop_screener_v2.sql
    ├── 20261128_unschedule_empty_broker_flow_cron.sql
    ├── 20261221_add_synced_at_ticker_horizons.sql
    ├── 20261222_screener_win_rate_rpc.sql
    ├── 20261226_modular_2x4_schema.sql     # 8 new modular & personal tables + user_id indexes + RLS
    └── 20261227_add_company_name_to_master.sql  # idx_ticker_master.company_name
```

---

## Automated Cloud Workflows (Zero PC Dependency)

1. **`scheduled-broker-flow.yml`** (Mon–Fri `18:30`, `20:00`, `22:00 WIB`):
   - Runs `daily_broker_flow_sync.py` and `mcp_bulk_sync.py --incremental`.
   - Required secrets: `MAX_TRADE_MCP_TOKEN`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`.
2. **`scheduled-fundamental-backfill.yml`** (Daily **`00:15 WIB`** / `17:15 UTC`):
   - Runs `python -m idx_scanner.ingest.backfill_fundamentals_mesinsaham --max-calls 90 --pace 1.8`.
   - Standalone Streamable-HTTP MCP client (zero local drive dependency); stops cleanly on `100 call/day` limit or HTTP `429`.
   - Required secrets: **`MCP_API_KEY`**, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (optional: `MCP_SERVER_URL`).
   - Supports manual `workflow_dispatch` with `max_calls`, `with_cashflow`, and `dry_run`.

---

## Local Commands & Verification

```bash
cd backend/scanner

# Run all 36 quantitative & anti-mixup tests
.venv/Scripts/python.exe -m pytest -q

# Dry-run 10-day rolling fundamental queue
.venv/Scripts/python.exe -m idx_scanner.ingest.backfill_fundamentals_mesinsaham --dry-run

# Sync modular 2x4 snapshots & pillar verdicts into Supabase (supports --only-market-pulse / --only-bandar-l2)
.venv/Scripts/python.exe -m idx_scanner.ingest.sync_modular_2x4

# Fetch official PT Tbk company names via yfinance
.venv/Scripts/python.exe -m idx_scanner.ingest.backfill_company_names_yf --limit 80 --pace 0.2
```

> **Note:** `daily_bandar_intel.broker_pnl_json` currently holds compact Screener 21D metadata (`shortcut:` documented in `sync_modular_2x4.py` and `screener/route.ts`) to avoid a schema migration while Broker P/L is unused; split to `screener_meta_json` before enabling a Broker P/L writer.
