"""Focused unit tests for new ingest parsers and Bandarmologi guards."""
from __future__ import annotations

from idx_scanner.ingest.backfill_fundamentals_sectors import (
    _extract_report_fields,
    _merge_keep_non_null,
)
from idx_scanner.ingest.enrich_bandar_intel_maxtrade import (
    _build_leader_from_record,
    _compute_flow_pulse_phase,
)
from idx_scanner.ingest.sync_modular_2x4 import normalize_eod_bar


def test_normalize_eod_bar_handles_tuple_and_dict():
    tup = ["2026-12-23", 5950.0, 6050.0, 5900.0, 6000.0, 1000000.0, 6000000000.0, 1200]
    got = normalize_eod_bar(tup)
    assert got == {
        "date": "2026-12-23",
        "open": 5950.0,
        "high": 6050.0,
        "low": 5900.0,
        "close": 6000.0,
        "volume": 1000000.0,
        "tradeValue": 6000000000.0,
    }
    dct = {"d": "2026-12-23", "o": 100, "h": 110, "l": 95, "c": 105, "v": 500, "val": 52500}
    assert normalize_eod_bar(dct)["close"] == 105
    assert normalize_eod_bar(["bad"]) is None


def test_extract_report_fields_scales_decimals_to_percent():
    report = {
        "company_name": "PT Astra International Tbk",
        "overview": {"latest_close_date": "2026-12-23"},
        "valuation": {
            "latest_close_date": "2026-12-23",
            "forward_pe": 7.21,
            "historical_valuation": [{"pe": 7.72, "pb": 0.97, "ps": 0.71, "peg": -2.31, "enterprise_to_ebitda": 6.8}],
        },
        "financials": {
            "eps": 732.0,
            "yoy_ttm_revenue_growth": 0.065,
            "yoy_ttm_earnings_growth": 0.012,
            "historical_financials": [{"revenue": 323.0, "earnings": 29.0, "operating_cash_flow": 38.0, "free_cash_flow": 25.0}],
            "historical_financial_ratio": [
                {
                    "profitability": {
                        "roe": 0.1256,
                        "roa": 0.0569,
                        "gross_profit_margin": 0.2275,
                        "operating_profit_margin": 0.1191,
                        "net_profit_margin": 0.1055,
                    },
                    "leverage": {"debt_to_equity_ratio": 0.39, "interest_coverage_ratio": 12.0},
                    "liquidity": {"current_ratio": 1.4},
                }
            ],
        },
        "dividend": {"yield_ttm": 0.0684, "payout_ratio": 0.548, "last_ex_dividend_date": "2026-05-15", "historical_dividends": {}},
    }
    fund, cf, divs, snap, cname = _extract_report_fields(report)
    assert snap == "2026-12-23"
    assert cname == "PT Astra International Tbk"
    assert fund["roe"] == 12.56
    assert fund["roa"] == 5.69
    assert fund["gpm"] == 22.75
    assert fund["dividend_yield"] == 6.84
    assert fund["rev_growth_yoy"] == 6.5
    assert cf["cfo_ttm"] == 38.0
    assert divs == []


def test_merge_keep_non_null_preserves_existing_values():
    existing = {"altman_z": 3.41, "piotroski": 7, "roa": None, "ihsg_per_median": 12.0}
    patch = {"altman_z": None, "piotroski": 2, "roa": 5.69, "gpm": 22.8}
    merged = _merge_keep_non_null(existing, patch, overwrite=False)
    assert merged["altman_z"] == 3.41
    assert merged["piotroski"] == 7
    assert merged["ihsg_per_median"] == 12.0
    assert merged["roa"] == 5.69
    assert merged["gpm"] == 22.8


def test_compute_flow_pulse_phase_boundaries():
    assert _compute_flow_pulse_phase(None, 10, 100) == "UNAVAILABLE"
    assert _compute_flow_pulse_phase(-5, 10, 100) == "REVERSING"
    assert _compute_flow_pulse_phase(30, 40, 105) == "ACCELERATING"
    assert _compute_flow_pulse_phase(5, 12, 105) == "FADING"


def test_build_leader_churning_guard_and_21d_consistency():
    # High-churn broker: net_lot / gross_lot < 10% -> costValid must be False and netCost None.
    daily = [
        {
            "date": f"2026-12-{d:02d}",
            "buyValue": 100_000_000.0,
            "sellValue": 98_000_000.0,
            "buyVolume": 1000.0,
            "sellVolume": 980.0,
            "netValue": 2_000_000.0,
        }
        for d in range(1, 22)
    ]
    rec = {"code": "AK", "consistencyScore": 50.0, "daily": daily}
    leader, windows, _ = _build_leader_from_record(rec, expected_sessions=21)
    assert leader["costValid"] is False
    assert leader["netCost"] is None
    # Consistency must come from the 21-day window (21/21 = 1.0), NOT stale 40-day score (0.5).
    assert leader["consistency"] == 1.0
    assert windows["21"] == 42_000_000
