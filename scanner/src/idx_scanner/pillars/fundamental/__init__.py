"""Pure Fundamental pillar — bank-aware Altman Z, Fair Value MoS, zero fabrication."""
from __future__ import annotations

from typing import Any, Sequence

from idx_scanner.contracts import build_source_stamp, finite_or_none, validate_pillar_output

RULES_VERSION = "fundamental-2.0.0"


def classify_altman_zone(altman_z: float | None, is_financial_sector: bool) -> tuple[str | None, str | None]:
    """Exclude Financials/Banks using master sector metadata (not a hardcoded ticker list)."""
    if is_financial_sector:
        return None, "Sektor Financials/Bank dikecualikan dari Altman Z-Score karena struktur neraca berbeda."
    val = finite_or_none(altman_z)
    if val is None:
        return None, "Altman Z-Score belum tersedia pada snapshot fundamental."
    if val > 2.99:
        return "aman", None
    if val >= 1.81:
        return "abu-abu", None
    return "rawan", None


def compute_fair_value_range(fundamentals: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
    """Conservative multi-method Fair Value band — NEVER invents missing multiples or floors loss-makers."""
    eps = finite_or_none(fundamentals.get("eps_ttm"))
    bvps = finite_or_none(fundamentals.get("bvps"))
    ihsg_per = finite_or_none(fundamentals.get("ihsg_per_median"))
    roe = finite_or_none(fundamentals.get("roe"))
    estimates: list[float] = []
    if eps is not None and eps > 0 and ihsg_per is not None and ihsg_per > 0:
        per_mult = min(max(ihsg_per, 8.0), 18.0)
        estimates.append(eps * per_mult)
    if bvps is not None and bvps > 0 and roe is not None and roe > 0:
        pbv_mult = min(max(roe / 12.0, 0.7), 3.0)
        estimates.append(bvps * pbv_mult)
    if not estimates:
        return None, None, None
    mid = sum(estimates) / len(estimates)
    low = min(estimates)
    high = max(estimates)
    return round(low), round(mid), round(high)


def evaluate_fundamental_pillar(
    *,
    fundamentals: dict[str, Any] | None,
    cash_flow: dict[str, Any] | None,
    sector: str | None = None,
    close: float | None = None,
    catalysts: Sequence[dict[str, Any]] = (),
    horizon: str = "trading",
    as_of_date: str | None = None,
    stale: bool = False,
) -> dict[str, Any]:
    if horizon not in ("trading", "investasi"):
        raise ValueError(f"Unsupported horizon: {horizon}")

    sec = str(sector or "").lower()
    is_fin = any(k in sec for k in ("financ", "bank", "keuangan"))
    fund = fundamentals or {}
    cf = cash_flow or {}

    per_ttm = finite_or_none(fund.get("per_ttm"))
    pbv = finite_or_none(fund.get("pbv"))
    roe = finite_or_none(fund.get("roe"))
    npm = finite_or_none(fund.get("npm"))
    der = None if is_fin else finite_or_none(fund.get("der"))
    cr = None if is_fin else finite_or_none(fund.get("current_ratio"))
    ic = finite_or_none(fund.get("interest_coverage"))
    altman_raw = None if is_fin else finite_or_none(fund.get("altman_z"))
    altman_z_zone, altman_reason = classify_altman_zone(altman_raw, is_fin)
    piotroski = finite_or_none(fund.get("piotroski"))
    cfo_ttm = finite_or_none(cf.get("cfo_ttm"))
    fcf_ttm = finite_or_none(cf.get("fcf_ttm"))
    div_yield = finite_or_none(fund.get("dividend_yield"))
    payout = finite_or_none(fund.get("payout_ratio"))
    rev_g = finite_or_none(fund.get("rev_growth_yoy"))
    ni_g = finite_or_none(fund.get("ni_growth_yoy"))
    ihsg_per = finite_or_none(fund.get("ihsg_per_median"))

    missing_fields: list[str] = []
    if per_ttm is None and pbv is None:
        missing_fields.append("valuasi (PER/PBV)")
    if roe is None:
        missing_fields.append("ROE")
    if cfo_ttm is None:
        missing_fields.append("CFO TTM")
    if not is_fin and altman_raw is None:
        missing_fields.append("Altman Z-Score")

    split_dilution = any(
        str(c.get("category") or "").lower() in ("stocksplit", "reversesplit", "rightissue", "tenderoffer")
        for c in catalysts
    )
    fv_low, fv_mid, fv_high = compute_fair_value_range(fund)
    snap_date = as_of_date or str(fund.get("fetched_at") or cf.get("snap_date") or "")[:10] or None

    metrics = {
        "isFinancialSector": is_fin,
        "perTtm": per_ttm,
        "perForward": finite_or_none(fund.get("per_forward")),
        "ihsgPerMedian": ihsg_per,
        "pbv": pbv,
        "psr": finite_or_none(fund.get("psr")),
        "peg": finite_or_none(fund.get("peg")),
        "evEbitda": finite_or_none(fund.get("ev_ebitda")),
        "roe": roe,
        "roa": finite_or_none(fund.get("roa")),
        "roic": finite_or_none(fund.get("roic")),
        "gpm": finite_or_none(fund.get("gpm")),
        "opm": finite_or_none(fund.get("opm")),
        "npm": npm,
        "der": der,
        "currentRatio": cr,
        "interestCoverage": ic,
        "altmanZ": altman_raw,
        "altmanZone": altman_z_zone,
        "altmanExcludeReason": altman_reason,
        "piotroski": int(piotroski) if piotroski is not None else None,
        "revenueTtm": finite_or_none(fund.get("revenue_ttm")),
        "netIncomeTtm": finite_or_none(fund.get("net_income_ttm")),
        "cfoTtm": cfo_ttm,
        "fcfTtm": fcf_ttm,
        "dividendYield": div_yield,
        "payoutRatio": payout,
        "latestDividendExDate": str(fund.get("latest_dividend_ex_date") or "")[:10] or None,
        "revGrowthYoy": rev_g,
        "niGrowthYoy": ni_g,
        "fairValueLow": fv_low,
        "fairValueMid": fv_mid,
        "fairValueHigh": fv_high,
        "upcomingCatalysts": list(catalysts),
        "splitDilutionFlag": split_dilution,
        "missingFields": missing_fields,
    }

    has_core = bool(fund) and (per_ttm is not None or pbv is not None or roe is not None)
    blockers: list[str] = []
    warnings: list[str] = []
    if split_dilution:
        warnings.append("Ada jadwal aksi korporasi dilusi/split — cek penyesuaian harga.")

    if not has_core:
        if horizon == "trading":
            # Missing fundamentals degrades gracefully in Trading mode (must NOT falsely block valid swing)
            return validate_pillar_output(
                {
                    "pillar": "fundamental",
                    "horizon": horizon,
                    "rulesVersion": RULES_VERSION,
                    "status": "WATCH",
                    "rating": None,
                    "headline": "Data fundamental belum tersedia (Data Parsial — tidak memblokir Trading).",
                    "metrics": metrics,
                    "claims": [{"kind": "FAKTA", "text": "Snapshot fundamental belum terisi pada emiten ini."}],
                    "blockers": [],
                    "warnings": ["Fundamental belum lengkap — cek manual sebelum hold lintas rilis laporan."],
                    "source": build_source_stamp(
                        provider="mesinsaham",
                        as_of=snap_date,
                        stale=True,
                        provenance="PARTIAL",
                        null_reason="Fundamental belum terhidrasi untuk emiten ini",
                    ),
                }
            )
        return validate_pillar_output(
            {
                "pillar": "fundamental",
                "horizon": horizon,
                "rulesVersion": RULES_VERSION,
                "status": "NO_DATA",
                "rating": None,
                "headline": "Fundamental inti belum tersedia untuk keputusan Investasi.",
                "metrics": metrics,
                "claims": [{"kind": "FAKTA", "text": "Data PER/PBV/ROE/Cash Flow belum tersedia."}],
                "blockers": ["DATA_FUNDAMENTAL_KOSONG"],
                "warnings": warnings,
                "source": build_source_stamp(
                    provider="mesinsaham",
                    as_of=snap_date,
                    stale=True,
                    provenance="PARTIAL",
                    null_reason="Fundamental inti belum tersedia untuk emiten ini",
                ),
            }
        )

    if altman_z_zone == "rawan":
        blockers.append(f"Altman Z-Score rawan ({altman_raw:.2f}).")
    if horizon == "investasi":
        if cfo_ttm is not None and cfo_ttm < 0:
            blockers.append("Arus kas operasi (CFO TTM) negatif.")
        if roe is not None and roe < 5.0:
            warnings.append(f"ROE rendah ({roe:.1f}%).")
        core_complete = roe is not None and cfo_ttm is not None and (is_fin or altman_raw is not None)
        if blockers:
            status, rating = "BLOCK", "D"
        elif not core_complete:
            status, rating = "WATCH", "C"
            warnings.append("Data inti Investasi belum lengkap (wajib ROE, CFO TTM, dan Altman Z non-bank).")
        elif roe is not None and roe >= 10.0 and cfo_ttm is not None and cfo_ttm > 0 and (piotroski is None or piotroski >= 6):
            status, rating = "PASS", "A" if (piotroski or 0) >= 7 and (div_yield or 0) >= 4.0 else "B"
        else:
            status, rating = "WATCH", "C"
        headline = f"Kualitas Investasi · Rating {rating}" + (f" · Z:{altman_z_zone}" if altman_z_zone else "")
    else:
        # Trading risk veto mode
        if altman_z_zone == "rawan":
            status, rating = "BLOCK", "D"
        elif split_dilution:
            status, rating = "WATCH", "C"
        elif not is_fin and altman_raw is None:
            status, rating = "WATCH", "B"
            warnings.append("Altman Z-Score belum tersedia untuk cek risiko solvabilitas non-bank.")
        else:
            status, rating = "PASS", "B"
        headline = "Cek risiko fundamental aman untuk swing." if status == "PASS" else f"Peringatan risiko: {', '.join(blockers or warnings)}"

    if stale:
        warnings.append("Snapshot fundamental lebih tua dari siklus 7 hari.")

    return validate_pillar_output(
        {
            "pillar": "fundamental",
            "horizon": horizon,
            "rulesVersion": RULES_VERSION,
            "status": status,
            "rating": rating,
            "headline": headline,
            "metrics": metrics,
            "claims": [
                {"kind": "FAKTA", "text": f"Snapshot fundamental per {snap_date or '—'} (Sektor: {sector or '—'})."},
            ],
            "blockers": blockers,
            "warnings": warnings,
            "source": build_source_stamp(
                provider="mesinsaham",
                as_of=snap_date,
                stale=stale,
                provenance="OBSERVED" if not missing_fields else "PARTIAL",
                null_reason=None,
            ),
        }
    )
