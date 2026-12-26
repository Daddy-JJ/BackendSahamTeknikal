"""Polite fundamental backfill from Sectors MCP (`sectors-mcp.supertype.ai`) -> Supabase.

Enriches `ticker_fundamentals_cache` (smart merge — NEVER overwrites existing non-null
fields like `altman_z`, `piotroski`, or `ihsg_per_median` with null!) and fills missing
`idx_ticker_master.company_name`.

Priority order:
  1. Tracked Bandarmologi/Screener 21D tickers (`daily_bandar_intel`, 67 tickers)
  2. Sparse tickers (`< 4` non-null fields in `fundamentals_json`, ~90 tickers)
  3. Remaining tickers missing `per_ttm`, `pbv`, or `roe`

Stops cleanly and saves completed batches immediately if HTTP 429 / 402 / quota errors occur.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from idx_scanner.ingest.sync_modular_2x4 import DEFAULT_ENV, load_env_file, upsert_batches
from idx_scanner.pillars.fundamental import classify_altman_zone


def _parse_mcp_response(resp: httpx.Response) -> dict[str, Any]:
    text = resp.text.strip()
    if resp.headers.get("content-type", "").startswith("text/event-stream") or text.startswith("data:"):
        last: dict[str, Any] | None = None
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("data:") and s[5:].strip() not in ("", "[DONE]"):
                last = json.loads(s[5:].strip())
        return last or {}
    return json.loads(text) if text else {}


def _num(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        n = float(val)
        return n if n == n and abs(n) != float("inf") else None
    except (TypeError, ValueError):
        return None


def _pct(val: Any) -> float | None:
    n = _num(val)
    return round(n * 100.0, 2) if n is not None else None


def _extract_dividends(div_section: dict[str, Any]) -> list[dict[str, Any]]:
    hist = div_section.get("historical_dividends")
    if not isinstance(hist, dict):
        return []
    items: list[dict[str, Any]] = []
    for yr_val in hist.values():
        if not isinstance(yr_val, dict):
            continue
        for b in yr_val.get("breakdown") or []:
            if not isinstance(b, dict):
                continue
            dt = str(b.get("date") or "")[:10]
            if len(dt) == 10:
                items.append(
                    {
                        "date": dt,
                        "amount": _num(b.get("total")),
                        "yield_pct": _pct(b.get("yield")),
                    }
                )
    items.sort(key=lambda x: x["date"], reverse=True)
    return items[:12]


def _extract_report_fields(report: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], str | None, str | None]:
    val = report.get("valuation") if isinstance(report.get("valuation"), dict) else {}
    fin = report.get("financials") if isinstance(report.get("financials"), dict) else {}
    div = report.get("dividend") if isinstance(report.get("dividend"), dict) else {}
    ov = report.get("overview") if isinstance(report.get("overview"), dict) else {}

    hv_list = val.get("historical_valuation") if isinstance(val.get("historical_valuation"), list) else []
    hv = hv_list[-1] if hv_list else {}
    hf_list = fin.get("historical_financials") if isinstance(fin.get("historical_financials"), list) else []
    hf = hf_list[-1] if hf_list else {}
    hr_list = fin.get("historical_financial_ratio") if isinstance(fin.get("historical_financial_ratio"), list) else []
    hr = hr_list[-1] if hr_list else {}

    prof = hr.get("profitability") if isinstance(hr.get("profitability"), dict) else {}
    lev = hr.get("leverage") if isinstance(hr.get("leverage"), dict) else {}
    liq = hr.get("liquidity") if isinstance(hr.get("liquidity"), dict) else {}

    snap_date = str(val.get("latest_close_date") or ov.get("latest_close_date") or "")[:10] or None
    company_name = str(report.get("company_name") or "").strip() or None

    fund_patch: dict[str, Any] = {
        "per_ttm": _num(hv.get("pe")),
        "per_forward": _num(val.get("forward_pe")),
        "pbv": _num(hv.get("pb")),
        "psr": _num(hv.get("ps")),
        "peg": _num(hv.get("peg")),
        "ev_ebitda": _num(hv.get("enterprise_to_ebitda")),
        "eps_ttm": _num(fin.get("eps")),
        "roe": _pct(prof.get("roe")),
        "roa": _pct(prof.get("roa")),
        "gpm": _pct(prof.get("gross_profit_margin")),
        "opm": _pct(prof.get("operating_profit_margin")),
        "npm": _pct(prof.get("net_profit_margin")),
        "der": _num(lev.get("debt_to_equity_ratio")),
        "current_ratio": _num(liq.get("current_ratio")),
        "interest_coverage": _num(lev.get("interest_coverage_ratio")),
        "revenue_ttm": _num(hf.get("revenue")),
        "net_income_ttm": _num(hf.get("earnings")),
        "rev_growth_yoy": _pct(fin.get("yoy_ttm_revenue_growth")),
        "ni_growth_yoy": _pct(fin.get("yoy_ttm_earnings_growth")),
        "dividend_yield": _pct(div.get("yield_ttm")),
        "payout_ratio": _pct(div.get("payout_ratio")),
        "latest_dividend_ex_date": str(div.get("last_ex_dividend_date") or "")[:10] or None,
    }
    cf_patch: dict[str, Any] = {
        "cfo_ttm": _num(hf.get("operating_cash_flow")),
        "fcf_ttm": _num(hf.get("free_cash_flow")),
        "capex_ttm": _num(hf.get("capital_expenditure")),
        "total_debt": _num(hf.get("total_debt")),
        "cash_and_equivalents": _num(hf.get("cash_and_equivalents")),
    }
    divs = _extract_dividends(div)
    return fund_patch, cf_patch, divs, snap_date, company_name


def _merge_keep_non_null(existing: dict[str, Any], patch: dict[str, Any], overwrite: bool = False) -> dict[str, Any]:
    out = dict(existing or {})
    for k, v in patch.items():
        if v is None:
            continue
        if overwrite or out.get(k) is None or out.get(k) == "":
            out[k] = v
    return out


def run_backfill(
    *,
    env_path: Path = DEFAULT_ENV,
    max_calls: int = 120,
    pace: float = 0.85,
    mode: str = "priority",
    dry_run: bool = False,
) -> dict[str, Any]:
    env = load_env_file(env_path)
    sb_url = env["SUPABASE_URL"].rstrip("/")
    sb_key = env["SUPABASE_SERVICE_ROLE_KEY"]
    mcp_url = env.get("NEW_MCP_URL") or os.environ.get("NEW_MCP_URL") or ""
    mcp_key = env.get("NEW_MCP_API_KEY") or os.environ.get("NEW_MCP_API_KEY") or ""
    if not mcp_url or not mcp_key:
        raise RuntimeError("NEW_MCP_URL / NEW_MCP_API_KEY not found in env.")

    sb_hdr = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}", "Content-Type": "application/json"}
    mcp_hdr = {
        "Authorization": f"Bearer {mcp_key}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    with httpx.Client(timeout=30.0) as client:
        master_resp = client.get(
            f"{sb_url}/rest/v1/idx_ticker_master?select=ticker,sector,company_name&limit=2000",
            headers=sb_hdr,
        )
        master_resp.raise_for_status()
        master = master_resp.json()
        master_map = {str(r["ticker"]).upper(): r for r in master}

        # Paginate all rows (table grows beyond 2,000 rows after ~2 cycles)
        existing_by_tk: dict[str, dict[str, Any]] = {}
        start = 0
        while True:
            fund_resp = client.get(
                f"{sb_url}/rest/v1/ticker_fundamentals_cache?select=*&order=snap_date.desc",
                headers={**sb_hdr, "Range": f"{start}-{start + 999}"},
            )
            fund_resp.raise_for_status()
            chunk = fund_resp.json()
            for r in chunk:
                tk = str(r["ticker"]).upper()
                if tk not in existing_by_tk:
                    existing_by_tk[tk] = r
            if len(chunk) < 1000:
                break
            start += 1000

        bi_resp = client.get(
            f"{sb_url}/rest/v1/daily_bandar_intel?select=ticker&limit=500",
            headers=sb_hdr,
        )
        bi_resp.raise_for_status()
        bi_rows = bi_resp.json()
        tracked = sorted({str(r["ticker"]).upper() for r in bi_rows})

        sparse = sorted(
            tk for tk, r in existing_by_tk.items()
            if tk in master_map
            and sum(1 for k, v in (r.get("fundamentals_json") or {}).items() if k != "fetched_at" and v is not None and v != "") < 4
        )
        missing_core = sorted(
            tk for tk, r in existing_by_tk.items()
            if tk in master_map
            and (
                (r.get("fundamentals_json") or {}).get("per_ttm") is None
                and (r.get("fundamentals_json") or {}).get("pbv") is None
            )
        )
        missing_roa = sorted(
            tk for tk, r in existing_by_tk.items()
            if tk in master_map and (r.get("fundamentals_json") or {}).get("roa") is None
        )

        # Build deduplicated priority queue
        ordered: list[str] = []
        seen: set[str] = set()
        sources_list = (
            [tracked, sparse, missing_core]
            if mode == "priority"
            else ([sparse, missing_core] if mode == "gaps" else [tracked, sparse, missing_core, missing_roa])
        )
        for grp in sources_list:
            for tk in grp:
                if tk in master_map and tk not in seen:
                    # Skip already enriched by sectors-mcp
                    if (existing_by_tk.get(tk) or {}).get("source_provider") == "sectors-mcp":
                        continue
                    seen.add(tk)
                    ordered.append(tk)

        queue = ordered[:max_calls]
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "mode": mode,
                "queue_size": len(queue),
                "total_eligible": len(ordered),
                "tracked_count": len(tracked),
                "sparse_count": len(sparse),
                "missing_core_count": len(missing_core),
                "sample": queue[:15],
            }

        # Initialize MCP session
        ri = client.post(
            mcp_url,
            headers=mcp_hdr,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "sahamteknikal-backfill", "version": "1.0"},
                },
            },
        )
        ri.raise_for_status()
        sid = ri.headers.get("mcp-session-id")
        if sid:
            mcp_hdr["mcp-session-id"] = sid

        pending_fund: list[dict[str, Any]] = []
        name_updates: list[tuple[str, str]] = []
        ok_count = 0
        errors: list[str] = []
        stopped_reason: str | None = None

        def flush() -> None:
            if pending_fund:
                upsert_batches(
                    client, sb_url, sb_hdr, "ticker_fundamentals_cache", pending_fund, "ticker,snap_date"
                )
                pending_fund.clear()
            for tk, cname in name_updates:
                client.patch(
                    f"{sb_url}/rest/v1/idx_ticker_master?ticker=eq.{tk}",
                    headers={**sb_hdr, "Prefer": "return=minimal"},
                    json={"company_name": cname},
                )
            name_updates.clear()

        consecutive_429 = 0
        for idx, tk in enumerate(queue, start=1):
            try:
                resp_data: dict[str, Any] | None = None
                for attempt in range(1, 4):
                    rc = client.post(
                        mcp_url,
                        headers=mcp_hdr,
                        json={
                            "jsonrpc": "2.0",
                            "id": idx * 10 + attempt,
                            "method": "tools/call",
                            "params": {
                                "name": "fetch-company-report",
                                "arguments": {"symbol": tk, "sections": ["overview", "valuation", "financials", "dividend"]},
                            },
                        },
                    )
                    if rc.status_code == 402:
                        stopped_reason = f"HTTP 402 quota exhausted at {idx}/{len(queue)}"
                        break
                    if rc.status_code == 429:
                        consecutive_429 += 1
                        if consecutive_429 >= 3:
                            stopped_reason = f"HTTP 429 persisted ({consecutive_429}x) at {idx}/{len(queue)}"
                            break
                        flush()
                        print(f"[backoff] {tk} HTTP 429 (attempt {attempt}/3) -> sleeping 45s", flush=True)
                        time.sleep(45.0)
                        continue
                    rc.raise_for_status()
                    parsed = _parse_mcp_response(rc)
                    if parsed.get("error"):
                        errors.append(f"{tk}: {str(parsed['error'])[:120]}")
                        resp_data = None
                        break
                    res = parsed.get("result") or {}
                    if res.get("isError"):
                        msg = " ".join(str(i.get("text") or "") for i in (res.get("content") or []) if isinstance(i, dict))
                        ml = msg.lower()
                        if any(k in ml for k in ("quota", "credit", "billing", "exceeded your")):
                            stopped_reason = f"Quota exhausted at {idx}/{len(queue)}: {msg[:120]}"
                            break
                        if "rate" in ml or "429" in ml or "limit" in ml:
                            consecutive_429 += 1
                            if consecutive_429 >= 3:
                                stopped_reason = f"Rate limit persisted ({consecutive_429}x) at {idx}/{len(queue)}: {msg[:120]}"
                                break
                            flush()
                            print(f"[backoff] {tk} rate-limit (attempt {attempt}/3) -> sleeping 45s", flush=True)
                            time.sleep(45.0)
                            continue
                        errors.append(f"{tk}: {msg[:120]}")
                        resp_data = None
                        break
                    consecutive_429 = 0
                    resp_data = res
                    break

                if stopped_reason:
                    break
                if resp_data is None:
                    continue

                raw_txt = "".join(str(i.get("text") or "") for i in (resp_data.get("content") or []) if isinstance(i, dict))
                if not raw_txt.strip().startswith("{"):
                    errors.append(f"{tk}: non-JSON response")
                    continue
                report = json.loads(raw_txt)
                fund_patch, cf_patch, divs, snap_date, cname = _extract_report_fields(report)

                ex = existing_by_tk.get(tk) or {}
                ex_fj = ex.get("fundamentals_json") if isinstance(ex.get("fundamentals_json"), dict) else {}
                ex_cf = ex.get("cash_flow_json") if isinstance(ex.get("cash_flow_json"), dict) else {}
                ex_dv = ex.get("dividends_json") if isinstance(ex.get("dividends_json"), list) else []

                merged_fj = _merge_keep_non_null(ex_fj, fund_patch, overwrite=False)
                final_snap = snap_date or str(ex.get("snap_date") or "")[:10]
                if not final_snap:
                    errors.append(f"{tk}: no snap_date")
                    continue
                merged_fj["fetched_at"] = final_snap
                merged_cf = _merge_keep_non_null(ex_cf, cf_patch, overwrite=False)
                final_dv = divs if divs else ex_dv

                sec = str((master_map.get(tk) or {}).get("sector") or "")
                is_fin = bool(ex.get("is_financial_sector")) or any(k in sec.lower() for k in ("financ", "bank", "keuangan"))
                zone, reason = classify_altman_zone(merged_fj.get("altman_z"), is_fin)

                pending_fund.append(
                    {
                        "ticker": tk,
                        "snap_date": final_snap,
                        "source_provider": "sectors-mcp",
                        "is_financial_sector": is_fin,
                        "fundamentals_json": merged_fj,
                        "cash_flow_json": merged_cf,
                        "dividends_json": final_dv,
                        "altman_zone": zone,
                        "altman_exclude_reason": reason,
                    }
                )
                if cname and not (master_map.get(tk) or {}).get("company_name"):
                    name_updates.append((tk, cname))
                ok_count += 1

                if len(pending_fund) >= 20:
                    flush()
                    print(f"[progress] {idx}/{len(queue)} ok={ok_count} err={len(errors)} last={tk}", flush=True)
            except Exception as exc:
                errors.append(f"{tk}: {str(exc)[:120]}")
            finally:
                if idx < len(queue) and not stopped_reason:
                    time.sleep(pace)

        flush()
        return {
            "ok": True,
            "mode": mode,
            "attempted": len(queue) if not stopped_reason else ok_count + len(errors),
            "succeeded": ok_count,
            "error_count": len(errors),
            "sample_errors": errors[:5],
            "stopped_reason": stopped_reason,
            "remaining_eligible": max(0, len(ordered) - (ok_count + len(errors))),
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Politely backfill fundamentals from Sectors MCP.")
    parser.add_argument("--max-calls", type=int, default=120)
    parser.add_argument("--pace", type=float, default=0.85)
    parser.add_argument("--mode", choices=["priority", "gaps", "all"], default="priority")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    out = run_backfill(max_calls=args.max_calls, pace=args.pace, mode=args.mode, dry_run=args.dry_run)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
