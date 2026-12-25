-- Migration: Add synced_at column to broker_flow_ticker_horizons to match daily_broker_flow_sync.py writer
ALTER TABLE public.broker_flow_ticker_horizons
    ADD COLUMN IF NOT EXISTS synced_at TIMESTAMPTZ DEFAULT now();
