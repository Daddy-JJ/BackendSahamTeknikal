# SahamTeknikal Backend — Quantitative Scanner & Institutional Sync Engine

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=for-the-badge&logo=python" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/Pytest-9.1-0A9EDC?style=for-the-badge&logo=pytest" alt="Pytest" />
  <img src="https://img.shields.io/badge/Supabase-PostgreSQL-3ECF8E?style=for-the-badge&logo=supabase" alt="Supabase" />
  <img src="https://img.shields.io/badge/Max_Trade-MCP_Integration-FF6B6B?style=for-the-badge" alt="Max Trade MCP" />
  <img src="https://img.shields.io/badge/GitHub_Actions-Automated_Sync-2088FF?style=for-the-badge&logo=github-actions" alt="GitHub Actions" />
</p>

---

## ⚡ Overview

The **SahamTeknikal Backend** is the quantitative synchronization backbone for the SahamTeknikal platform. It pulls complete IDX End-of-Day OHLCV bars, Fundamentals, and Broker Summary feeds via the **Max Trade MCP Server**, computes technical rules and historical forward outcomes without lookahead bias, aggregates multi-day market liquidity benchmarks, and persists snapshots into **Supabase PostgreSQL**.

```
  ┌─────────────────────────────────────────────────────────────┐
  │                 Max Trade MCP Server (EOD / Broksum)        │
  └─────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
  ┌─────────────────────────────────────────────────────────────┐
  │         Python Quantitative Engine (idx_scanner)            │
  │   - 3-Rule Screening (FRACTAL_BREAKOUT, MACD_EMA200, G_ACC) │
  │   - Smart Money 3-Factor Scoring & Multi-Day Market Flow    │
  │   - Prior-Week Turnover & 5D Foreign/Smart Money Benchmarks │
  │   - Historical Win Rate Tracker (TP1, TP2, Naik Tanpa SL)   │
  └─────────────────────────────────────────────────────────────┘
                                 │
                                 ▼
  ┌─────────────────────────────────────────────────────────────┐
  │              Supabase PostgreSQL Database Cache             │
  │   (daily_market_dashboard, daily_screening_signals, etc.)   │
  └─────────────────────────────────────────────────────────────┘
```

---

## 🏗️ Architecture & Core Modules

### 1. Database Schema & Migrations (`supabase/migrations/`)
* **`20261121_broker_flow_schema.sql`** & **`20261124_broker_flow_ticker_horizons.sql`**: Multi-horizon broker flow snapshots (`2D`, `5D`, `10D`).
* **`20261128125100_redevelop_screener_v2.sql`**: Complete schema for v2 Command Center:
  * `idx_ticker_master`: Constituent metadata, 11 IDX-IC sectors, sector slugs, market cap, and free float weights.
  * `idx_eod_bars_cache`: Multi-year daily OHLCV bars cached per ticker with `trade_value` and `nbsa`.
  * `daily_market_dashboard`: Composite IHSG price, regime, extended `breadth` JSONB (current session + `prev_session`, `prev_week`, `rolling_5d`, `smart_money_benchmark`), IHSG chart series, contributors, sector heatmap, and full quadrant lists.
  * `daily_sector_snapshots`: Daily sector aggregates, sector chart history, and constituent rankings.
  * `daily_screening_signals`: Active and historical 3-rule signals with entry/SL/TP1/TP2, Smart Money 3-factor breakdown, and forward outcome columns (`eval_tp1_status`, `eval_tp2_status`, `eval_up_5d_status`, `eval_up_10d_status`, `eval_up_latest_status`).

---

### 2. Quantitative Rules Engine (`scanner/src/idx_scanner/technical_rules.py`)
Implements lookahead-safe signal detection and historical outcome evaluation:
* **`fractal_levels(bars)`**: 5-bar Williams Fractal ceilings and floors confirmed strictly at $t = k + 2$.
* **`detect_ticker_signals_history(ticker, bars)`**:
  * **`FRACTAL_BREAKOUT`**: Close crosses above confirmed 5-bar upper fractal (`prev.close <= ceiling < close`), SL at confirmed fractal floor.
  * **`MACD_EMA200`**: MACD(12, 26, 9) histogram crosses positive while $\text{Close} > \text{EMA}_{200}$ across $\ge 600$ bars (`SL` at 60-bar swing low).
  * **`G_ACC`**: Institutional accumulation in low-price zone ($150\text{D}$ range position or near bandar average cost) or Supertrend continuation, with ATR-anchored stops.
* **`classify_stock_regime(...)` & `classify_ihsg_regime(...)`**: Maps stock trends (`MARKUP`, `CONSOLIDATING`, `MARKDOWN`) and IHSG regime (`BULL`, `NEUTRAL`, `BEAR`).
* **`compute_pivot_points(prev_bar)`**: Classic Floor Pivots ($P, S_1, S_2, R_1, R_2$).
* **`evaluate_signal_outcomes(...)`**: Tracks bar-by-bar forward performance from $t+1$ (`win`, `loss`, `pending`, `ambiguous`, `excluded`).

---

### 3. Smart Money & Breadth Comparator (`scanner/src/idx_scanner/smart_money.py`)
* **`compute_smart_money_score(...)`**: Scores confirmation `0/3` to `3/3` across broker concentration confidence ($\ge 60\%$), foreign net inflow ($> 0$), and bandarmology/price alignment.
* **`compute_ihsg_contributors(...)`**: Free-float adjusted market cap contribution points for Penopang & Pemberat IHSG.
* **`build_market_breadth_summary(...)`**: Packages latest breadth scalars plus backward-compatible comparison objects inside `daily_market_dashboard.breadth`:
  * `prev_session`: Prior trading day turnover, smart money net, and foreign net.
  * `prev_week`: Completed prior calendar week's trading days, total turnover, and average daily turnover.
  * `rolling_5d`: Trailing 5 trading days of daily turnover, foreign net, smart money net, positive-inflow day count, and signed consecutive streak (`foreign_streak`).
  * `smart_money_benchmark`: 15–20D mean and median absolute daily Smart Money Net magnitude for relative scale grading (`BESAR` / `SEDANG` / `KECIL`).
* **`sector_to_slug(name)`**: URL-safe slug normalization for IDX sectors.

---

### 4. Automated Bulk Sync Engine (`scanner/src/idx_scanner/mcp_bulk_sync.py`)
* Authenticates via JSON-RPC to the **Max Trade MCP Server**.
* Fetches multi-year EOD bulk CSVs (`get_eod_bulk_history`) and runs sandboxed VPS `run_flexible_screening` jobs over `eod` + `broksum` to aggregate both per-ticker metrics (`latest`) and market-wide daily foreign/smart money flows (`daily_market`) across the trailing window without 128 KiB truncation.
* Enriches signal candidates with `get_broksum_signal` and `get_bandarmology_factors`, evaluates win-rate statuses, prunes retired strategy types, and upserts all tables into Supabase.

---

### 5. Scheduled Automation (`.github/workflows/scheduled-broker-flow.yml`)
* Runs Monday–Friday at **18:30 WIB (`11:30 UTC`)** primary, with automatic recovery retries at **20:00 WIB (`13:00 UTC`)** and **22:00 WIB (`15:00 UTC`)**.
* Executes:
  1. `daily_broker_flow_sync.py` (Multi-horizon broker flow snapshot sync).
  2. `mcp_bulk_sync.py --incremental` (Dashboard, comparative breadth benchmarks, sector snapshots, and 3-rule signals).
  3. Optional Vercel deploy hook trigger (`VERCEL_DEPLOY_HOOK_URL`).

---

## 🧪 Testing & Verification

The backend test suite uses `pytest`:

```bash
cd scanner
.venv/Scripts/python.exe -m pytest -q
```

* **Verified Suite**: **19 / 19 passing tests** across:
  * `tests/test_technical_rules.py`: Williams fractal anti-lookahead, 3-rule detection, outcome evaluation (`win`/`loss`/`ambiguous`/`excluded`), pivot & contributor math, and `test_build_market_breadth_summary_computes_prev_week_and_rolling_5d`.
  * `tests/test_broker_flow.py`: Bandar average cost, gap %, Wyckoff quadrant classification, counterparty quality purity, trade plan synthesis, broker taxonomy, and horizon momentum.

---

## 📂 Directory Structure

```
backend/
├── .github/
│   └── workflows/
│       └── scheduled-broker-flow.yml      # Automated weekday EOD sync workflow
├── scanner/
│   ├── src/
│   │   └── idx_scanner/
│   │       ├── broker_flow.py             # Bandarmology metrics & quadrant classifier
│   │       ├── daily_broker_flow_sync.py  # Multi-horizon broker flow sync
│   │       ├── mcp_bulk_sync.py           # v2 Dashboard, Broksum VPS & Screener bulk sync
│   │       ├── smart_money.py             # 3-factor scoring, contributors & breadth comparator
│   │       └── technical_rules.py         # 3-Rule engine, indicators & win rate
│   └── tests/
│       ├── test_broker_flow.py            # Bandarmology unit tests
│       └── test_technical_rules.py        # Quantitative rules & breadth summary unit tests
├── supabase/
│   └── migrations/                        # PostgreSQL schema & RLS policies
└── README.md                              # Backend documentation
```
