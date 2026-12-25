-- Migration: Add official company_name column to idx_ticker_master
-- Project: SahamTeknikal-Prod (vsdfegfapxyjighkhuxb)
ALTER TABLE public.idx_ticker_master
ADD COLUMN IF NOT EXISTS company_name TEXT;
