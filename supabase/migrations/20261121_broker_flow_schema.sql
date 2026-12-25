-- Migration: Broker Flow & Bandarmology Snapshots Table
-- Canonical project: SahamTeknikal-Prod (vsdfegfapxyjighkhuxb)
-- Note: Legacy cron schedule removed by 20261128_unschedule_empty_broker_flow_cron.sql.

CREATE TABLE IF NOT EXISTS public.broker_flow_snapshots (
    id BIGSERIAL PRIMARY KEY,
    snapshot_date DATE NOT NULL UNIQUE,
    data_mode TEXT NOT NULL DEFAULT 'live',
    market_summary JSONB NOT NULL,
    top_accumulations JSONB NOT NULL DEFAULT '[]'::jsonb,
    top_distributions JSONB NOT NULL DEFAULT '[]'::jsonb,
    top_brokers JSONB NOT NULL DEFAULT '[]'::jsonb,
    sector_flows JSONB NOT NULL DEFAULT '[]'::jsonb,
    quadrant_maps JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc'::text, now())
);

-- Row Level Security
ALTER TABLE public.broker_flow_snapshots ENABLE ROW LEVEL SECURITY;

CREATE POLICY "Allow public read access for broker_flow_snapshots"
ON public.broker_flow_snapshots
FOR SELECT
TO public
USING (true);

CREATE POLICY "Allow service role write access for broker_flow_snapshots"
ON public.broker_flow_snapshots
FOR ALL
TO service_role
USING (true)
WITH CHECK (true);

-- Legacy pg_cron schedule removed to prevent clean-DB replays from targeting stale refs.
