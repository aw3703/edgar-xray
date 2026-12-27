#!/usr/bin/env python3
"""Zero-dependency Point-in-Time (PIT) historical calibration and zero-lookahead verifier for edgar-xray."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import urllib.parse

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from edgar_client import DEFAULT_CACHE_DIR, _http_get_json, _parse_iso_date  # noqa: E402
from xray_engine import run_xray_analysis  # noqa: E402


DEFAULT_BENCHMARK_CASES: list[tuple[str, str, str]] = [
    ("NVDA", "2024-05-01", "AI_Hypergrowth"),
    ("SMCI", "2024-08-01", "Pre_NT10K_Stress"),
    ("TSLA", "2024-05-01", "Auto_Margin_Cycle"),
    ("WMT", "2024-05-01", "Defensive_Retail"),
]


def parse_case_spec(raw: str) -> tuple[str, str, str]:
    """Parse 'TICKER:YYYY-MM-DD' or 'TICKER:YYYY-MM-DD:LABEL' string into a normalized tuple."""
    parts = [p.strip() for p in raw.split(":")]
    if len(parts) < 2 or not parts[0] or _parse_iso_date(parts[1]) is None:
        raise ValueError(f"Invalid case spec '{raw}'; expected TICKER:YYYY-MM-DD[:LABEL].")
    ticker = parts[0].upper()
    as_of = _parse_iso_date(parts[1]).isoformat()  # type: ignore[union-attr]
    label = parts[2] if len(parts) >= 3 and parts[2] else "Custom"
    return ticker, as_of, label


def fetch_realized_forward_return(
    ticker: str,
    as_of_date: str,
    horizon_days: int = 365,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Compute post-hoc realized return from as_of_date to as_of_date + horizon_days (strictly after analysis)."""
    entry_target = _parse_iso_date(as_of_date)
    if entry_target is None:
        return {"available": False, "reason": f"Invalid as_of_date '{as_of_date}'."}
    exit_target = entry_target + timedelta(days=horizon_days)
    if exit_target > date.today():
        return {"available": False, "reason": f"Exit date {exit_target.isoformat()} exceeds current date."}

    sym = urllib.parse.quote(ticker.strip().upper().replace(".", "-"))
    p1 = int(datetime.combine(entry_target - timedelta(days=10), datetime.min.time(), tzinfo=timezone.utc).timestamp())
    p2 = int(datetime.combine(exit_target + timedelta(days=10), datetime.min.time(), tzinfo=timezone.utc).timestamp())
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d"
    try:
        data = _http_get_json(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            cache_dir=cache_dir,
            ttl_seconds=86400,
            use_cache=use_cache,
            is_sec=False,
        )
    except Exception as exc:
        return {"available": False, "reason": f"Yahoo chart fetch failed: {exc}"}

    results = (data.get("chart") or {}).get("result") or []
    if not results:
        return {"available": False, "reason": "Empty Yahoo Finance historical chart result."}
    res = results[0]
    timestamps = res.get("timestamp") or []
    ind = res.get("indicators") or {}
    raw_closes = (ind.get("quote") or [{}])[0].get("close") or []
    adj_list = (ind.get("adjclose") or [{}])[0].get("adjclose") or []

    # Use adjclose consistently when available for every valid bar; otherwise fall back to raw split-adjusted close
    use_adj = bool(len(adj_list) == len(raw_closes) and any(v is not None and float(v) > 0 for v in adj_list))
    series_src = adj_list if use_adj else raw_closes

    bars: list[tuple[date, float]] = []
    for ts, px in zip(timestamps, series_src):
        if ts is None or px is None:
            continue
        fpx = float(px)
        if fpx <= 0.0:
            continue
        bars.append((datetime.fromtimestamp(int(ts), tz=timezone.utc).date(), fpx))

    if not bars:
        return {"available": False, "reason": "No valid closing bars returned."}

    entry_bars = [b for b in bars if b[0] <= entry_target]
    exit_bars_after = [b for b in bars if b[0] >= exit_target]
    exit_bars_before = [b for b in bars if b[0] <= exit_target]
    if not entry_bars:
        return {"available": False, "reason": f"No trading bar on or before {as_of_date}."}
    if exit_bars_after:
        exit_bar = exit_bars_after[0]
    elif exit_bars_before and (exit_target - exit_bars_before[-1][0]).days <= 7:
        exit_bar = exit_bars_before[-1]
    else:
        return {"available": False, "reason": f"No trading bar near exit target {exit_target.isoformat()}."}

    entry_bar = entry_bars[-1]
    fwd_ret = (exit_bar[1] - entry_bar[1]) / entry_bar[1]
    return {
        "available": True,
        "price_basis": "adjclose" if use_adj else "close",
        "entry_date": entry_bar[0].isoformat(),
        "entry_price": entry_bar[1],
        "exit_date": exit_bar[0].isoformat(),
        "exit_price": exit_bar[1],
        "forward_return_pct": fwd_ret,
    }


def _check_zero_lookahead_invariants(payload: dict, as_of_date: str) -> tuple[bool, list[str]]:
    """Verify no XBRL FY end, 10-Q quarter, or SEC event leaks past as_of_date, and GAAP identities hold."""
    violations: list[str] = []
    core = payload["core"]
    refs = core.get("reformulated") or []
    latest_ref = refs[-1] if refs else {}
    latest_fy_end = str(latest_ref.get("period_end") or "")
    if latest_fy_end and latest_fy_end[:10] > as_of_date:
        violations.append(f"Future FY period_end {latest_fy_end} > {as_of_date}")

    bs_err = abs(float(latest_ref.get("identity_bs_error") or 0.0))
    is_err = abs(float(latest_ref.get("identity_is_error") or 0.0))
    if bs_err >= 0.01 or is_err >= 0.01:
        violations.append(f"Accounting identity drift BS={bs_err:.2f}, IS={is_err:.2f}")

    sec_ev = core.get("sec_events") or {}
    for ev in sec_ev.get("high_risk_events") or []:
        ev_d = str(ev.get("date") or "")[:10]
        if ev_d and ev_d > as_of_date:
            violations.append(f"Future SEC event {ev.get('code')} dated {ev_d} > {as_of_date}")

    qtraj = core.get("quarterly_trajectory") or {}
    for qr in qtraj.get("quarters") or []:
        qd = str(qr.get("period_end") or "")[:10]
        if qd and qd > as_of_date:
            violations.append(f"Future 10-Q quarter {qd} > {as_of_date}")

    return len(violations) == 0, violations


def evaluate_pit_case(
    ticker: str,
    as_of_date: str,
    label: str = "",
    horizon_days: int = 365,
    include_forward_return: bool = True,
    deep: bool = False,
    skip_quote: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Run edgar-xray at as_of_date, verify zero-lookahead invariants, and attach optional post-hoc return."""
    payload = run_xray_analysis(
        ticker=ticker,
        as_of_date=as_of_date,
        skip_quote=skip_quote,
        skip_form4=True,
        skip_peers=True,
        skip_10k=not deep,
        diff_10k=deep,
        proxy_audit=deep,
        use_cache=use_cache,
        cache_dir=cache_dir,
    )
    invariants_ok, violations = _check_zero_lookahead_invariants(payload, as_of_date)

    core = payload["core"]
    pro = payload["pro"]
    val = core.get("valuation") or {}
    ref = (core.get("reformulated") or [{}])[-1]
    quant = core.get("quant_diagnostics") or {}
    for_sec = core.get("forensic") or {}
    dec = pro.get("dechow_f_score") or {}
    mod = pro.get("modern_earnings_management") or {}
    qtraj = core.get("quarterly_trajectory") or {}
    sec_ev = core.get("sec_events") or {}

    fwd = (
        fetch_realized_forward_return(
            ticker,
            as_of_date,
            horizon_days=horizon_days,
            use_cache=use_cache,
            cache_dir=cache_dir,
        )
        if include_forward_return
        else {"available": False, "reason": "Skipped (--no-forward-return)."}
    )

    return {
        "ticker": core["metadata"]["ticker"],
        "as_of_date": as_of_date,
        "label": label or core["metadata"].get("sic_description") or "",
        "latest_fy_end": ref.get("period_end"),
        "latest_q_end": (qtraj.get("quarters") or [{}])[-1].get("period_end") if qtraj.get("available") else None,
        "price_as_of": val.get("price") if val.get("available") else None,
        "p_e": val.get("p_e") if val.get("available") else None,
        "g_implied": val.get("g_implied") if val.get("available") else None,
        "spec_weight": val.get("speculation_weight_pct") if val.get("available") else None,
        "piotroski_f": (quant.get("piotroski_f_score") or {}).get("score"),
        "beneish_m": (for_sec.get("beneish") or {}).get("m_score") if for_sec.get("available") else None,
        "dechow_f": dec.get("f_score") if dec.get("available") else None,
        "modern_flags_count": len(mod.get("active_modern_flags") or []) if mod.get("available") else 0,
        "qtraj_flags_count": len(qtraj.get("inflection_flags") or []) if qtraj.get("available") else 0,
        "gov_alerts_count": len(sec_ev.get("high_risk_events") or []),
        "zero_lookahead_ok": invariants_ok,
        "invariant_violations": violations,
        "forward_return": fwd,
        "realized_fwd_return_pct": fwd.get("forward_return_pct") if fwd.get("available") else None,
    }


def run_pit_calibration(
    cases: list[tuple[str, str, str]],
    horizon_days: int = 365,
    include_forward_return: bool = True,
    deep: bool = False,
    skip_quote: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Evaluate a list of historical (ticker, as_of_date, label) cases and summarize calibration checks."""
    rows: list[dict] = []
    for ticker, as_of, label in cases:
        try:
            rows.append(
                evaluate_pit_case(
                    ticker=ticker,
                    as_of_date=as_of,
                    label=label,
                    horizon_days=horizon_days,
                    include_forward_return=include_forward_return,
                    deep=deep,
                    skip_quote=skip_quote,
                    use_cache=use_cache,
                    cache_dir=cache_dir,
                )
            )
        except Exception as exc:
            rows.append(
                {
                    "ticker": ticker,
                    "as_of_date": as_of,
                    "label": label,
                    "error": str(exc),
                    "zero_lookahead_ok": False,
                    "invariant_violations": [str(exc)],
                }
            )

    valid = [r for r in rows if "error" not in r]
    all_ok = bool(valid) and all(r.get("zero_lookahead_ok") for r in rows)
    return {
        "cases_total": len(rows),
        "cases_succeeded": len(valid),
        "horizon_days": horizon_days,
        "all_zero_lookahead_ok": all_ok,
        "rows": rows,
    }


def format_pit_markdown(cal: dict) -> str:
    """Render Point-in-Time historical backtest and invariant table as Markdown."""
    lines: list[str] = []
    lines.append("# EDGAR X-Ray Point-in-Time Calibration & Zero-Lookahead Audit")
    lines.append(
        f"- **Cases**: `{cal['cases_succeeded']} / {cal['cases_total']}` succeeded | **Forward Horizon**: `{cal['horizon_days']}d` | **All Zero-Lookahead & Identity Invariants Passed**: `{cal['all_zero_lookahead_ok']}`"
    )
    lines.append("")
    lines.append(
        "| Ticker | As-Of Date | Label | FY Cut | P/E | `g_imp` | Spec% | P-F | Beneish M | Dechow F | ModFlags | GovAlerts | Fwd Return | PIT OK |"
    )
    lines.append(
        "| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |"
    )
    for r in cal["rows"]:
        if "error" in r:
            lines.append(f"| {r['ticker']} | {r['as_of_date']} | {r['label']} | Error: {r['error']} | | | | | | | | | | False |")
            continue
        pe_s = f"{r['p_e']:.1f}x" if r.get("p_e") is not None else "N/A"
        gi_s = f"{r['g_implied'] * 100:.1f}%" if r.get("g_implied") is not None else "N/A"
        sp_s = f"{r['spec_weight'] * 100:.1f}%" if r.get("spec_weight") is not None else "N/A"
        pf_s = f"{r['piotroski_f']}/9" if r.get("piotroski_f") is not None else "N/A"
        bm_s = f"{r['beneish_m']:.2f}" if r.get("beneish_m") is not None else "N/A"
        df_s = f"{r['dechow_f']:.2f}" if r.get("dechow_f") is not None else "N/A"
        fr = r.get("realized_fwd_return_pct")
        fr_s = f"{fr * 100:+.1f}%" if fr is not None else "N/A"
        ok_s = "PASS" if r.get("zero_lookahead_ok") else "FAIL"
        lines.append(
            f"| **{r['ticker']}** | `{r['as_of_date']}` | {r['label']} | `{r.get('latest_fy_end') or 'N/A'}` | {pe_s} | {gi_s} | {sp_s} | {pf_s} | {bm_s} | {df_s} | {r['modern_flags_count']} | {r['gov_alerts_count']} | {fr_s} | {ok_s} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="EDGAR X-Ray Point-in-Time Historical Validator")
    parser.add_argument(
        "--cases",
        default=None,
        help="Comma-separated cases formatted as TICKER:YYYY-MM-DD[:LABEL] (overrides default basket)",
    )
    parser.add_argument("--horizon-days", type=int, default=365, help="Post-hoc forward return horizon in days (default 365)")
    parser.add_argument("--no-forward-return", action="store_true", help="Skip Yahoo Finance realized forward return lookup")
    parser.add_argument("--deep", action="store_true", help="Also run 10-K/20-F and DEF 14A scans at each historical cutoff")
    parser.add_argument("--no-quote", action="store_true", help="Skip entry market quote inside engine")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()

    cases = (
        [parse_case_spec(item) for item in args.cases.split(",") if item.strip()]
        if args.cases
        else DEFAULT_BENCHMARK_CASES
    )
    res = run_pit_calibration(
        cases=cases,
        horizon_days=args.horizon_days,
        include_forward_return=not args.no_forward_return,
        deep=args.deep,
        skip_quote=args.no_quote,
        use_cache=not args.no_cache,
        cache_dir=DEFAULT_CACHE_DIR,
    )
    if args.format == "json":
        print(json.dumps(res, indent=2))
    else:
        print(format_pit_markdown(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
