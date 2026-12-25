-- Migration: Composite Indexes & RPCs for Screener Distinct Dates and Win Rate Summary
-- Safe & idempotent: uses IF NOT EXISTS and CREATE OR REPLACE FUNCTION.
-- Columns verified against backend/supabase/migrations/20261128125100_redevelop_screener_v2.sql.

-- 1. Composite indexes matching querySignals & computeWinRateStats access patterns
CREATE INDEX IF NOT EXISTS idx_signals_date_score_rr
ON public.daily_screening_signals (signal_date DESC, smart_money_score DESC, rr_tp1 DESC NULLS LAST);

CREATE INDEX IF NOT EXISTS idx_signals_core_date_type
ON public.daily_screening_signals (signal_date DESC, signal_type, smart_money_score DESC)
WHERE signal_type IN ('FRACTAL_BREAKOUT', 'MACD_EMA200', 'G_ACC');

-- 2. Distinct signal dates RPC (avoids scanning hundreds/thousands of rows to dedup dates)
CREATE OR REPLACE FUNCTION public.get_distinct_signal_dates(p_limit INTEGER DEFAULT 60)
RETURNS TABLE (signal_date DATE)
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public
AS $$
  SELECT DISTINCT s.signal_date
  FROM public.daily_screening_signals AS s
  WHERE s.signal_type IN ('FRACTAL_BREAKOUT', 'MACD_EMA200', 'G_ACC')
  ORDER BY s.signal_date DESC
  LIMIT GREATEST(1, LEAST(COALESCE(p_limit, 60), 200));
$$;

GRANT EXECUTE ON FUNCTION public.get_distinct_signal_dates(INTEGER)
TO anon, authenticated, service_role;

-- 3. Server-side Win Rate aggregation RPC (replaces full-year JS pagination loop)
CREATE OR REPLACE FUNCTION public.get_screener_win_rate_summary(
  p_year TEXT DEFAULT '2026',
  p_min_score INTEGER DEFAULT 0
)
RETURNS JSONB
LANGUAGE sql
STABLE
SECURITY INVOKER
SET search_path = public
AS $$
  WITH filtered AS (
    SELECT
      s.signal_date,
      s.ticker,
      s.signal_type,
      s.smart_money_score,
      s.eval_tp1_status,
      s.eval_tp2_status,
      s.eval_up_5d_status,
      s.eval_up_10d_status,
      s.eval_up_latest_status,
      s.evaluated_until_date
    FROM public.daily_screening_signals AS s
    WHERE s.signal_type IN ('FRACTAL_BREAKOUT', 'MACD_EMA200', 'G_ACC')
      AND (
        p_year IS NULL
        OR UPPER(TRIM(p_year)) = 'ALL'
        OR (
          TRIM(p_year) ~ '^[1-9][0-9]{3}$'
          AND s.signal_date >= make_date(TRIM(p_year)::int, 1, 1)
          AND s.signal_date <= make_date(TRIM(p_year)::int, 12, 31)
        )
      )
      AND s.smart_money_score >= GREATEST(0, LEAST(COALESCE(p_min_score, 0), 3))
  ),
  meta AS (
    SELECT
      COUNT(DISTINCT signal_date)::int AS archive_days,
      MIN(signal_date)::text AS date_from,
      MAX(signal_date)::text AS date_to,
      MAX(evaluated_until_date)::text AS evaluated_until
    FROM filtered
  ),
  by_strategy AS (
    SELECT
      signal_type,
      COUNT(*)::int AS total_occurrences,
      COUNT(*) FILTER (WHERE eval_tp1_status = 'win')::int AS tp1_wins,
      COUNT(*) FILTER (WHERE eval_tp1_status = 'loss')::int AS tp1_losses,
      COUNT(*) FILTER (WHERE eval_tp1_status = 'pending')::int AS tp1_pending,
      COUNT(*) FILTER (WHERE eval_tp1_status NOT IN ('win', 'loss', 'pending'))::int AS tp1_excluded,
      COUNT(*) FILTER (WHERE eval_tp2_status = 'win')::int AS tp2_wins,
      COUNT(*) FILTER (WHERE eval_tp2_status = 'loss')::int AS tp2_losses,
      COUNT(*) FILTER (WHERE eval_tp2_status = 'pending')::int AS tp2_pending,
      COUNT(*) FILTER (WHERE eval_tp2_status NOT IN ('win', 'loss', 'pending'))::int AS tp2_excluded,
      COUNT(*) FILTER (WHERE eval_up_5d_status = 'win')::int AS up5_wins,
      COUNT(*) FILTER (WHERE eval_up_5d_status = 'loss')::int AS up5_losses,
      COUNT(*) FILTER (WHERE eval_up_5d_status = 'pending')::int AS up5_pending,
      COUNT(*) FILTER (WHERE eval_up_5d_status NOT IN ('win', 'loss', 'pending'))::int AS up5_excluded,
      COUNT(*) FILTER (WHERE eval_up_10d_status = 'win')::int AS up10_wins,
      COUNT(*) FILTER (WHERE eval_up_10d_status = 'loss')::int AS up10_losses,
      COUNT(*) FILTER (WHERE eval_up_10d_status = 'pending')::int AS up10_pending,
      COUNT(*) FILTER (WHERE eval_up_10d_status NOT IN ('win', 'loss', 'pending'))::int AS up10_excluded,
      COUNT(*) FILTER (WHERE eval_up_latest_status = 'win')::int AS upl_wins,
      COUNT(*) FILTER (WHERE eval_up_latest_status = 'loss')::int AS upl_losses,
      COUNT(*) FILTER (WHERE eval_up_latest_status = 'pending')::int AS upl_pending,
      COUNT(*) FILTER (WHERE eval_up_latest_status NOT IN ('win', 'loss', 'pending'))::int AS upl_excluded
    FROM filtered
    GROUP BY signal_type
  ),
  dedup_overall AS (
    SELECT DISTINCT ON (signal_date, ticker)
      eval_tp1_status,
      eval_tp2_status,
      eval_up_5d_status,
      eval_up_10d_status,
      eval_up_latest_status
    FROM filtered
    ORDER BY signal_date, ticker, smart_money_score DESC, signal_type ASC
  ),
  overall_agg AS (
    SELECT
      COUNT(*)::int AS total_occurrences,
      COUNT(*) FILTER (WHERE eval_tp1_status = 'win')::int AS tp1_wins,
      COUNT(*) FILTER (WHERE eval_tp1_status = 'loss')::int AS tp1_losses,
      COUNT(*) FILTER (WHERE eval_tp1_status = 'pending')::int AS tp1_pending,
      COUNT(*) FILTER (WHERE eval_tp1_status NOT IN ('win', 'loss', 'pending'))::int AS tp1_excluded,
      COUNT(*) FILTER (WHERE eval_tp2_status = 'win')::int AS tp2_wins,
      COUNT(*) FILTER (WHERE eval_tp2_status = 'loss')::int AS tp2_losses,
      COUNT(*) FILTER (WHERE eval_tp2_status = 'pending')::int AS tp2_pending,
      COUNT(*) FILTER (WHERE eval_tp2_status NOT IN ('win', 'loss', 'pending'))::int AS tp2_excluded,
      COUNT(*) FILTER (WHERE eval_up_5d_status = 'win')::int AS up5_wins,
      COUNT(*) FILTER (WHERE eval_up_5d_status = 'loss')::int AS up5_losses,
      COUNT(*) FILTER (WHERE eval_up_5d_status = 'pending')::int AS up5_pending,
      COUNT(*) FILTER (WHERE eval_up_5d_status NOT IN ('win', 'loss', 'pending'))::int AS up5_excluded,
      COUNT(*) FILTER (WHERE eval_up_10d_status = 'win')::int AS up10_wins,
      COUNT(*) FILTER (WHERE eval_up_10d_status = 'loss')::int AS up10_losses,
      COUNT(*) FILTER (WHERE eval_up_10d_status = 'pending')::int AS up10_pending,
      COUNT(*) FILTER (WHERE eval_up_10d_status NOT IN ('win', 'loss', 'pending'))::int AS up10_excluded,
      COUNT(*) FILTER (WHERE eval_up_latest_status = 'win')::int AS upl_wins,
      COUNT(*) FILTER (WHERE eval_up_latest_status = 'loss')::int AS upl_losses,
      COUNT(*) FILTER (WHERE eval_up_latest_status = 'pending')::int AS upl_pending,
      COUNT(*) FILTER (WHERE eval_up_latest_status NOT IN ('win', 'loss', 'pending'))::int AS upl_excluded
    FROM dedup_overall
  )
  SELECT jsonb_build_object(
    'archive_days', m.archive_days,
    'date_from', m.date_from,
    'date_to', m.date_to,
    'evaluated_until', m.evaluated_until,
    'strategies', COALESCE(
      (SELECT jsonb_agg(to_jsonb(bs)) FROM by_strategy AS bs),
      '[]'::jsonb
    ),
    'overall', CASE
      WHEN o.total_occurrences > 0 THEN to_jsonb(o)
      ELSE NULL
    END
  )
  FROM meta AS m
  CROSS JOIN overall_agg AS o;
$$;

GRANT EXECUTE ON FUNCTION public.get_screener_win_rate_summary(TEXT, INTEGER)
TO anon, authenticated, service_role;
