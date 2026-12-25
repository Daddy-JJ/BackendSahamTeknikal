-- Migration: Additive Modular 2x4 Architecture Schema
-- Project: SahamTeknikal-Prod (vsdfegfapxyjighkhuxb)
-- Purpose: Store separated Fundamental, Layer 2, Bandarmologi 21D, Market Pulse,
--          Normalized Pillar Verdicts, Personal Trade Plans/Journal, and AI Audits.

-- 1. Fundamental & Cash Flow Cache (TTL 7-30 days, quota-safe Mesinsaham)
CREATE TABLE IF NOT EXISTS public.ticker_fundamentals_cache (
    ticker TEXT NOT NULL,
    snap_date DATE NOT NULL,
    source_provider TEXT NOT NULL DEFAULT 'mesinsaham',
    is_financial_sector BOOLEAN NOT NULL DEFAULT false,
    fundamentals_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    cash_flow_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    dividends_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    altman_zone TEXT CHECK (altman_zone IN ('aman', 'abu-abu', 'rawan') OR altman_zone IS NULL),
    altman_exclude_reason TEXT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (ticker, snap_date)
);

CREATE INDEX IF NOT EXISTS idx_fundamentals_ticker_latest
ON public.ticker_fundamentals_cache (ticker, snap_date DESC);

-- 2. Daily Layer 2 Microstructure (Order Book + Tick OFI)
CREATE TABLE IF NOT EXISTS public.daily_layer2_snapshots (
    ticker TEXT NOT NULL,
    trade_date DATE NOT NULL,
    slot TEXT NOT NULL DEFAULT 'EOD' CHECK (slot IN ('AM', 'EOD')),
    as_of_ob DATE,
    as_of_tick DATE,
    obi5 NUMERIC,
    obi10 NUMERIC,
    spread_bps NUMERIC,
    impact_buy_100m NUMERIC,
    tick_foreign_net_rp NUMERIC,
    sensing_score NUMERIC,
    raw_orderbook JSONB,
    raw_tick_flow JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (ticker, trade_date, slot)
);

CREATE INDEX IF NOT EXISTS idx_layer2_ticker_date
ON public.daily_layer2_snapshots (ticker, trade_date DESC);

-- 3. Daily Bandarmologi 21D Intel (Separate from Trading Plan / Decision Rating!)
CREATE TABLE IF NOT EXISTS public.daily_bandar_intel (
    ticker TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    rules_version TEXT NOT NULL DEFAULT 'bandar-2.0.0',
    history_status TEXT NOT NULL DEFAULT 'histori_singkat' CHECK (history_status IN ('mature', 'histori_singkat', 'no_data')),
    leader_json JSONB,
    leader_candidate_json JSONB,
    net_tilt_json JSONB,
    flow_pulse_phase TEXT,
    cost_zone TEXT,
    projection_scenario_only JSONB,
    flags JSONB NOT NULL DEFAULT '[]'::jsonb,
    broker_pnl_json JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (ticker, as_of_date, rules_version)
);

CREATE INDEX IF NOT EXISTS idx_bandar_intel_date
ON public.daily_bandar_intel (as_of_date DESC, ticker);

-- 4. Normalized Pillar Verdicts (powers ultra-fast Step 1 Screeners & Irisan)
CREATE TABLE IF NOT EXISTS public.daily_pillar_verdicts (
    ticker TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    horizon TEXT NOT NULL CHECK (horizon IN ('trading', 'investasi')),
    pillar TEXT NOT NULL CHECK (pillar IN ('fundamental', 'teknikal', 'bandarmologi')),
    rules_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PASS', 'WATCH', 'BLOCK', 'NO_DATA')),
    rating TEXT CHECK (rating IN ('A', 'B', 'C', 'D') OR rating IS NULL),
    payload_json JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    PRIMARY KEY (ticker, as_of_date, horizon, pillar, rules_version)
);

CREATE INDEX IF NOT EXISTS idx_pillar_verdicts_lookup
ON public.daily_pillar_verdicts (as_of_date DESC, horizon, pillar, status);

-- 5. Market Pulse Snapshots (6-Component Sentiment, Liquidity, Conglomerates)
CREATE TABLE IF NOT EXISTS public.market_pulse_snapshots (
    as_of_date DATE PRIMARY KEY,
    sentiment_json JSONB,
    liquidity_json JSONB,
    foreign_vs_domestic_json JSONB,
    conglomerates_json JSONB,
    sector_trends_json JSONB,
    source_meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now())
);

-- 6. Personal Trade Plans (Step 2 Rencana Eksekusi — auth-ready with nullable user_id)
CREATE TABLE IF NOT EXISTS public.personal_trade_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID,
    ticker TEXT NOT NULL,
    horizon TEXT NOT NULL CHECK (horizon IN ('trading', 'investasi')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'cancelled')),
    capital_idr NUMERIC NOT NULL,
    risk_pct NUMERIC NOT NULL,
    mos_pct NUMERIC,
    entry_low NUMERIC NOT NULL,
    entry_high NUMERIC NOT NULL,
    stop_loss NUMERIC NOT NULL,
    tp1 NUMERIC NOT NULL,
    tp2 NUMERIC,
    lots INTEGER NOT NULL,
    rr_net_tp1 NUMERIC,
    invalidation_rules JSONB NOT NULL DEFAULT '[]'::jsonb,
    notes TEXT,
    as_of_snapshot DATE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now())
);

CREATE INDEX IF NOT EXISTS idx_trade_plans_status
ON public.personal_trade_plans (status, created_at DESC);

-- 7. Personal Trade Journal (Continuous Learning Loop)
CREATE TABLE IF NOT EXISTS public.personal_trade_journal (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID,
    plan_id UUID REFERENCES public.personal_trade_plans(id) ON DELETE SET NULL,
    ticker TEXT NOT NULL,
    horizon TEXT NOT NULL CHECK (horizon IN ('trading', 'investasi')),
    regime_at_entry TEXT,
    entry_price NUMERIC NOT NULL,
    exit_price NUMERIC NOT NULL,
    lots INTEGER NOT NULL,
    pnl_idr NUMERIC,
    r_multiple NUMERIC,
    outcome TEXT NOT NULL CHECK (outcome IN ('win', 'loss', 'breakeven')),
    notes TEXT,
    closed_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now())
);

CREATE INDEX IF NOT EXISTS idx_trade_journal_closed
ON public.personal_trade_journal (closed_at DESC);

-- 8. Read-Only AI Audit Logs
CREATE TABLE IF NOT EXISTS public.ai_audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID,
    mode TEXT NOT NULL,
    ticker TEXT,
    horizon TEXT CHECK (horizon IN ('trading', 'investasi') OR horizon IS NULL),
    model_used TEXT,
    is_fallback BOOLEAN NOT NULL DEFAULT false,
    sources_snapshot JSONB NOT NULL DEFAULT '{}'::jsonb,
    markdown_output TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now())
);

CREATE INDEX IF NOT EXISTS idx_ai_audit_created
ON public.ai_audit_logs (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_trade_plans_user
ON public.personal_trade_plans (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_trade_journal_user
ON public.personal_trade_journal (user_id, closed_at DESC);

CREATE INDEX IF NOT EXISTS idx_ai_audit_user
ON public.ai_audit_logs (user_id, created_at DESC);

-- Enable Row Level Security
ALTER TABLE public.ticker_fundamentals_cache ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.daily_layer2_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.daily_bandar_intel ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.daily_pillar_verdicts ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.market_pulse_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_trade_plans ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.personal_trade_journal ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.ai_audit_logs ENABLE ROW LEVEL SECURITY;

DO $$
DECLARE
    tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'ticker_fundamentals_cache',
        'daily_layer2_snapshots',
        'daily_bandar_intel',
        'daily_pillar_verdicts',
        'market_pulse_snapshots'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = tbl AND policyname = 'Allow public read ' || tbl
        ) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR SELECT TO public USING (true);',
                'Allow public read ' || tbl,
                tbl
            );
        END IF;

        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = tbl AND policyname = 'Allow service role write ' || tbl
        ) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR ALL TO service_role USING (true) WITH CHECK (true);',
                'Allow service role write ' || tbl,
                tbl
            );
        END IF;
    END LOOP;

    -- Personal tables: strictly service_role (accessed via Next.js server API) until Auth is enabled
    FOREACH tbl IN ARRAY ARRAY[
        'personal_trade_plans',
        'personal_trade_journal',
        'ai_audit_logs'
    ]
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname = 'public' AND tablename = tbl AND policyname = 'Allow service role full ' || tbl
        ) THEN
            EXECUTE format(
                'CREATE POLICY %I ON public.%I FOR ALL TO service_role USING (true) WITH CHECK (true);',
                'Allow service role full ' || tbl,
                tbl
            );
        END IF;
    END LOOP;
END $$;
