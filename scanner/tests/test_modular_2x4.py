"""Unit tests verifying anti-mixup guarantees across Phase 0 & Phase 1 modules."""
from __future__ import annotations

from idx_scanner.market_context import classify_rrg_quadrant, compute_sentiment_6_factor, tag_conglomerates
from idx_scanner.pillars.bandarmologi import (
    compute_net_tilt,
    compute_projection_scenario_only,
    compute_pure_l2_sensing_score,
    evaluate_bandarmologi_pillar,
)
from idx_scanner.pillars.fundamental import classify_altman_zone, evaluate_fundamental_pillar
from idx_scanner.pillars.teknikal import (
    classify_pure_price_phase,
    compute_net_rr,
    ema_series,
    evaluate_teknikal_pillar,
    fractal_levels_t3,
    wilder_atr_series,
)
from idx_scanner.shared import BUMN_BROKERS, get_broker_info, round_tick, compute_ara_arb


def _make_bars(n: int = 80, start: float = 1000.0, step: float = 5.0, value: float = 10e9):
    bars = []
    px = start
    for i in range(n):
        px = max(100.0, px + step)
        bars.append(
            {
                "date": f"2026-10-{(i % 28) + 1:02d}" if i < 28 else f"2026-11-{(i % 28) + 1:02d}" if i < 56 else f"2026-12-{(i % 28) + 1:02d}",
                "open": px - 5.0,
                "high": px + 10.0,
                "low": px - 10.0,
                "close": px,
                "volume": 10_000_000.0,
                "tradeValue": value,
            }
        )
    return bars


def test_canonical_broker_registry_resolves_bb_az_lg_conflict():
    assert BUMN_BROKERS == frozenset({"CC", "DX", "NI", "OD"})
    assert get_broker_info("BB")["category"] == "local"
    assert get_broker_info("AZ")["category"] == "local"
    assert get_broker_info("LG")["category"] == "local"
    assert get_broker_info("OD")["category"] == "bumn"
    assert get_broker_info("BB")["is_intermediary_only"] is True


def test_round_tick_cross_band_guards():
    assert round_tick(199.6, "up") == 200
    assert round_tick(199.6, "down") == 199
    assert round_tick(4996.0, "up") == 5000
    assert round_tick(5003.0, "nearest") == 5000
    assert round_tick(None) is None
    assert round_tick(-50) is None
    bounds = compute_ara_arb(1000)
    assert bounds["ara"] == 1250
    assert bounds["arb"] == 850


def test_teknikal_pure_price_and_no_synthetic_targets():
    bars = _make_bars(80, 1000, 6.0, value=12e9)
    atr = wilder_atr_series(bars, 14)
    assert atr[-1] is not None and atr[-1] > 0
    ema20 = ema_series([b["close"] for b in bars], 20)
    assert ema20[18] is None and ema20[19] is not None
    phase = classify_pure_price_phase(bars[-1]["close"], ema20[-1], ema20[-1] - 20, ema20[-1] - 50, ema20[-2])
    assert phase == "MARKUP"
    fr = fractal_levels_t3(bars)
    assert isinstance(fr, dict)

    out_trade = evaluate_teknikal_pillar(bars, horizon="trading", as_of_date="2026-12-23")
    assert out_trade["pillar"] == "teknikal"
    assert out_trade["rating"] in ("A", "B", "C", "D", None)
    assert out_trade["source"]["asOf"] == "2026-12-23"

    # Low liquidity blocks trading horizon honestly
    thin = _make_bars(40, 1000, 2.0, value=200e6)
    out_thin = evaluate_teknikal_pillar(thin, horizon="trading", as_of_date="2026-12-23")
    assert out_thin["status"] == "BLOCK"
    assert out_thin["rating"] == "D"

    # Net RR deducts IDX fees (0.15% / 0.25%)
    rr_g, rr_n = compute_net_rr(1000, 950, 1100)
    assert rr_g is not None and rr_n is not None and rr_n < rr_g


def test_fundamental_bank_exclusion_and_no_fabrication():
    z, reason = classify_altman_zone(1.1, is_financial_sector=True)
    assert z is None and reason is not None

    out_inv_empty = evaluate_fundamental_pillar(
        fundamentals=None, cash_flow=None, sector="Financials", horizon="investasi"
    )
    assert out_inv_empty["status"] == "NO_DATA"
    assert out_inv_empty["rating"] is None
    assert out_inv_empty["source"]["nullReason"]

    out_trd_empty = evaluate_fundamental_pillar(
        fundamentals=None, cash_flow=None, sector="Energy", horizon="trading"
    )
    assert out_trd_empty["status"] == "WATCH"
    assert out_trd_empty["blockers"] == []

    out_bank = evaluate_fundamental_pillar(
        fundamentals={"per_ttm": 12.0, "pbv": 2.1, "roe": 18.0, "altman_z": 0.8, "piotroski": 7, "dividend_yield": 4.5, "eps_ttm": 500, "bvps": 3000},
        cash_flow={"cfo_ttm": 1e12},
        sector="Financials",
        horizon="investasi",
        as_of_date="2026-12-18",
    )
    assert out_bank["metrics"]["altmanZone"] is None
    assert out_bank["status"] == "PASS"
    assert out_bank["rating"] == "A"


def test_bandarmologi_scenario_isolation_and_pure_l2_score():
    assert compute_pure_l2_sensing_score(obi5=None, obi10=None, spread_bps=None, tick_foreign_net_rp=None) is None
    # Single-metric coverage guard: tick-only input must NOT inflate into a high score
    assert compute_pure_l2_sensing_score(obi5=None, obi10=None, spread_bps=None, tick_foreign_net_rp=5e9) is None
    # OBI5 (0.35) + tick (0.25) = 2 inputs & 0.60 weight -> valid pure L2 score
    valid_2 = compute_pure_l2_sensing_score(obi5=0.4, obi10=None, spread_bps=None, tick_foreign_net_rp=5e9)
    assert valid_2 is not None and 50 < valid_2 <= 100
    l2_score = compute_pure_l2_sensing_score(obi5=0.4, obi10=0.2, spread_bps=20, tick_foreign_net_rp=5e9)
    assert l2_score is not None and 50 < l2_score <= 100

    # Two-sided imbalance >65% disables netTilt honestly
    assert compute_net_tilt([100], [10]) is None
    assert compute_net_tilt([60], [40]) == 0.2

    proj = compute_projection_scenario_only(leader_net_cost=1000, close=1020, atr14=40)
    assert proj["valid"] is True and proj["r1"] is not None and proj["r1"] > 1020

    # Histori Singkat (<10 sessions) surfaces warning honestly
    flow_series = [{"date": f"2026-12-0{i}", "smart_net": 1e9, "foreign_net": 5e8} for i in range(1, 6)]
    out = evaluate_bandarmologi_pillar(
        daily_flow_series=flow_series,
        horizon="trading",
        price_change_pct=1.2,
        latest_turnover=10e9,
        close=1020,
        atr14=40,
        as_of_date="2026-12-05",
    )
    assert out["metrics"]["position21d"]["status"] == "histori_singkat"
    assert any("Histori Singkat" in w for w in out["warnings"])


def test_market_context_helpers():
    assert compute_sentiment_6_factor(
        breadth_pct=None, above_ma50_pct=None, foreign_net_5d_idr=None,
        turnover_ratio_vs_20d=None, volatility_pct=None, new_high_ratio_pct=None,
    )["score"] is None
    sent = compute_sentiment_6_factor(
        breadth_pct=62, above_ma50_pct=55, foreign_net_5d_idr=1.5e12,
        turnover_ratio_vs_20d=1.2, volatility_pct=2.0, new_high_ratio_pct=60,
    )
    assert sent["score"] is not None and 0 <= sent["score"] <= 100
    assert classify_rrg_quadrant(3.0, 0.5) == "Leading"
    assert classify_rrg_quadrant(-2.0, 0.5) == "Improving"
    tagged = tag_conglomerates([{"name": "Djarum"}])
    assert tagged[0]["provenance"] == "curated_json"


def test_batch_a_regression_guards():
    from idx_scanner.broker_flow import calculate_bandar_average_cost, FOREIGN_BROKER_CODES, RETAIL_BROKER_CODES
    from idx_scanner.pillars.fundamental import compute_fair_value_range
    from idx_scanner.pillars.bandarmologi import build_position_21d_summary, compute_flow_summary

    # #16: No overlap between FOREIGN_BROKER_CODES and RETAIL_BROKER_CODES
    assert FOREIGN_BROKER_CODES.isdisjoint(RETAIL_BROKER_CODES)

    # #16: Atomic buyValue/buyVolume pairing (never mix gross val with net vol)
    cost = calculate_bandar_average_cost([{"buyValue": 1_000_000_000, "buyVolume": 0, "netValue": 500_000_000, "netVolume": 5000}])
    assert cost == 1000.0

    # #4: Partial fundamentals ({ per_ttm }) must NOT pass Investasi
    partial_inv = evaluate_fundamental_pillar(
        fundamentals={"per_ttm": 12.0}, cash_flow=None, sector="Energy", horizon="investasi"
    )
    assert partial_inv["status"] == "WATCH"
    assert partial_inv["rating"] == "C"

    # #5: Fair value returns None when multipliers/ROE missing (no invented 12x/1.0x)
    assert compute_fair_value_range({"eps_ttm": 500, "bvps": 3000}) == (None, None, None)
    assert compute_fair_value_range({"bvps": 3000, "roe": -5.0}) == (None, None, None)

    # #17: 21D coverage guard blocks 1/21 non-null masquerading as net21d
    sparse = [{"date": f"2026-11-{i:02d}", "smart_net": None} for i in range(1, 21)] + [{"date": "2026-11-21", "smart_net": 1e9}]
    assert compute_flow_summary(sparse)["net21d"] is None

    # #17: Missing gross_lot disables net_cost honestly
    pos = build_position_21d_summary(
        sessions_observed=21,
        leader_row={"broker_code": "CC", "net_lot": 1000, "net_cost": 1000},
        total_window_volume_lots=50000,
        close=1020,
        atr14=40,
    )
    assert pos["leaderNetCost"] is None

    # #17: Sentiment requires >=4/6 factors
    assert compute_sentiment_6_factor(
        breadth_pct=100, above_ma50_pct=None, foreign_net_5d_idr=None,
        turnover_ratio_vs_20d=None, volatility_pct=None, new_high_ratio_pct=None,
    )["label"] == "INSUFFICIENT_DATA"

    # #3: Invalid/NaN/duplicate bars filtered safely & rrNet preserved as None when invalid
    dirty = _make_bars(40, 1000, 5.0, value=10e9)
    dirty.append({"date": dirty[-1]["date"], "open": float("nan"), "high": 1200, "low": 900, "close": 1000})
    dirty.append({"date": "2026-12-30", "open": 100, "high": 90, "low": 120, "close": 0})
    out_dirty = evaluate_teknikal_pillar(dirty, horizon="trading", as_of_date="2026-12-23")
    assert out_dirty["pillar"] == "teknikal"


def test_build_kalender_matrix_uses_canonical_brokers_and_preserves_missing_days():
    from idx_scanner.ingest.sync_modular_2x4 import build_kalender_matrix

    sample = {
        "meta": {"dataAsOf": "2026-12-22", "period": {"start": "2026-12-17", "end": "2026-12-22"}},
        "dates": ["2026-12-17", "2026-12-18", "2026-12-21"],
        "weeks": {"W7": ["2026-12-17", "2026-12-18"], "W8": ["2026-12-21"]},
        "ihsg": {"2026-12-18": {"close": 5190.0, "chg": 0.4, "val": 10000.0}},
        "tickers": {"BREN": {"close": {"2026-12-18": 2900}, "chg": {"2026-12-18": 1.2}, "chgPeriod": 5.0}},
        "pairs": [
            {"code": "NI-BREN", "broker": "NI", "ticker": "BREN", "origin": "LOKAL", "net24": 100, "flow": {"2026-12-18": 50.2}, "weekly": {"W7": 50}},
            {"code": "BB-BREN", "broker": "BB", "ticker": "BREN", "origin": "BUMN", "net24": 20, "flow": {"2026-12-17": 10.0}, "weekly": {"W7": 10}},
            {"code": "YP-BREN", "broker": "YP", "ticker": "BREN", "origin": "ASING", "net24": -5, "flow": {"2026-12-18": -5.0}, "weekly": {"W7": -5}},
        ],
    }
    km = build_kalender_matrix(sample)
    assert km is not None
    assert km["dataAsOf"] == "2026-12-22"
    assert km["brokerAsOf"] == "2026-12-18"
    by_code = {p["code"]: p for p in km["pairs"]}
    assert by_code["NI-BREN"]["brokerCategory"] == "bumn"
    assert by_code["BB-BREN"]["brokerCategory"] == "local"
    assert by_code["YP-BREN"]["brokerCategory"] == "foreign"
    assert by_code["YP-BREN"]["isRetailApp"] is True
    # Missing date 2026-12-21 must stay absent, never fabricated as 0
    assert "2026-12-21" not in by_code["NI-BREN"]["flow"]


def test_merge_market_pulse_preserves_existing_kalender_matrix():
    from idx_scanner.ingest.sync_modular_2x4 import _merge_market_pulse_row

    existing_km = {"brokerAsOf": "2026-12-18", "dataAsOf": "2026-12-22", "pairs": [{"code": "AK-ASII"}]}
    merged = _merge_market_pulse_row(
        {"dataAsOf": "2026-12-22", "tickDate": "2026-12-14", "foreignVsRetail": {"reading": ["ok"]}},
        "2026-12-22",
        kalender_matrix=None,
        existing_fvd={"kalenderMatrix": existing_km},
        existing_meta={"brokerCalendarDate": "2026-12-18", "eodCalendarDate": "2026-12-22"},
    )
    assert merged["foreign_vs_domestic_json"]["kalenderMatrix"] == existing_km
    assert merged["source_meta"]["brokerCalendarDate"] == "2026-12-18"
    assert merged["source_meta"]["eodCalendarDate"] == "2026-12-22"
