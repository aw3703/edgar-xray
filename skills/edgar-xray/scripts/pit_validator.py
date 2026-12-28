#!/usr/bin/env python3
"""Zero-dependency Point-in-Time (PIT) historical calibration and zero-lookahead verifier for edgar-xray."""

from __future__ import annotations

import argparse
import csv
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import statistics
import sys
import urllib.error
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

INSTITUTIONAL_20_CASES: list[tuple[str, str, str]] = [
    ("NVDA", "2024-05-01", "AI_Semis"),
    ("AAPL", "2024-05-01", "Consumer_Tech"),
    ("MSFT", "2024-05-01", "Cloud_SaaS"),
    ("GOOGL", "2024-05-01", "Search_Cloud"),
    ("META", "2024-05-01", "Digital_Ads"),
    ("AVGO", "2024-05-01", "Semis_Infra"),
    ("SMCI", "2024-05-01", "AI_Server_HW"),
    ("PANW", "2024-05-01", "Cybersecurity"),
    ("CRWD", "2024-05-01", "Cybersecurity_SaaS"),
    ("DUOL", "2024-05-01", "Consumer_SaaS"),
    ("WMT", "2024-05-01", "Defensive_Retail"),
    ("MCD", "2024-05-01", "QSR_Franchise"),
    ("COST", "2024-05-01", "Club_Retail"),
    ("LLY", "2024-05-01", "Pharma_GLP1"),
    ("PFE", "2024-05-01", "Pharma_Value"),
    ("TSLA", "2024-05-01", "Auto_Storage"),
    ("CVNA", "2024-05-01", "Used_Auto_Revival"),
    ("JPM", "2024-05-01", "MoneyCenter_Bank"),
    ("O", "2024-05-01", "NetLease_REIT"),
    ("NFLX", "2024-05-01", "Streaming_Media"),
]


def load_cases_file(path_str: str) -> list[tuple[str, str, str]]:
    """Load custom PIT cases from CSV (ticker,as_of_date,label) or JSON list."""
    p = Path(path_str).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"PIT cases file not found: {path_str}")
    raw = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        data = json.loads(raw)
        out: list[tuple[str, str, str]] = []
        for item in data:
            if isinstance(item, dict):
                tk = str(item["ticker"]).strip().upper()
                dt_obj = _parse_iso_date(str(item["as_of_date"]))
                if not tk or dt_obj is None:
                    raise ValueError(f"Invalid JSON PIT case entry: {item}")
                lbl = str(item.get("label") or "Custom")
                out.append((tk, dt_obj.isoformat(), lbl))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                spec = ":".join(str(x) for x in item[:3])
                out.append(parse_case_spec(spec))
        return out

    out_csv: list[tuple[str, str, str]] = []
    reader = csv.reader(ln for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#"))
    for idx, cols in enumerate(reader):
        if len(cols) == 1 and ":" in cols[0]:
            out_csv.append(parse_case_spec(cols[0]))
            continue
        if len(cols) < 2:
            continue
        if idx == 0 and cols[0].strip().lower() in {"ticker", "symbol"}:
            continue
        tk = cols[0].strip().upper()
        dt_obj = _parse_iso_date(cols[1].strip())
        if not tk or dt_obj is None:
            raise ValueError(f"Invalid CSV PIT case row {idx + 1}: {cols}")
        lbl = cols[2].strip() if len(cols) >= 3 and cols[2].strip() else "Custom"
        out_csv.append((tk, dt_obj.isoformat(), lbl))
    return out_csv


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
    path_q = f"/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d"
    data = None
    last_exc: Exception | None = None
    for host in ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"):
        try:
            data = _http_get_json(
                f"{host}{path_q}",
                headers={"User-Agent": "Mozilla/5.0"},
                cache_dir=cache_dir,
                ttl_seconds=86400,
                use_cache=use_cache,
                is_sec=False,
            )
            break
        except Exception as exc:
            last_exc = exc
            if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError)):
                continue
            break
    if data is None:
        return {"available": False, "reason": f"Yahoo chart fetch failed: {last_exc}"}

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
    quote = core.get("quote") or {}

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
        "adtv_20d_usd": quote.get("adtv_20d_usd"),
        "six_month_vol": quote.get("six_month_vol"),
        "zero_lookahead_ok": invariants_ok,
        "invariant_violations": violations,
        "forward_return": fwd,
        "realized_fwd_return_pct": fwd.get("forward_return_pct") if fwd.get("available") else None,
    }


def _average_ranks(vals: list[float]) -> list[float]:
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i + 1
        while j < n and indexed[j][1] == indexed[i][1]:
            j += 1
        avg_r = (i + 1 + j) / 2.0
        for k in range(i, j):
            ranks[indexed[k][0]] = avg_r
        i = j
    return ranks


def _student_t_two_sided_pvalue(t_val: float, df: int) -> float:
    """Exact pure-stdlib two-sided Student-t p-value via cos^(df-1) Simpson quadrature."""
    if df <= 0:
        return 1.0
    at = abs(t_val)
    if at <= 1e-12:
        return 1.0
    if df == 1:
        return max(0.0, min(1.0, 1.0 - (2.0 / math.pi) * math.atan(at)))

    a = math.atan(at / math.sqrt(df))
    b = math.pi / 2.0
    if a >= b:
        return 0.0
    steps = 200
    h = (b - a) / steps
    log_c = math.lgamma((df + 1.0) / 2.0) - math.lgamma(df / 2.0) - 0.5 * math.log(df * math.pi)
    coeff = math.exp(log_c) * math.sqrt(df)

    def _f(theta: float) -> float:
        c = max(0.0, math.cos(theta))
        return 0.0 if c <= 0.0 else coeff * (c ** (df - 1))

    acc = _f(a) + _f(b)
    for k in range(1, steps):
        acc += (4.0 if k % 2 == 1 else 2.0) * _f(a + k * h)
    tail = 2.0 * (h / 3.0) * acc
    return max(0.0, min(1.0, tail))


def compute_spearman_rank_ic(xs: list[float], ys: list[float]) -> dict:
    """Compute tie-adjusted Spearman rank correlation IC, t-stat, and two-sided Student-t p-value."""
    n = len(xs)
    if n < 4 or n != len(ys):
        return {"available": False, "n": n, "reason": "Need >= 4 observations for Rank IC."}
    rx = _average_ranks(xs)
    ry = _average_ranks(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx <= 1e-12 or dy <= 1e-12:
        return {"available": False, "n": n, "reason": "Constant rank vector (zero variance)."}
    rho = max(-1.0, min(1.0, num / (dx * dy)))
    if abs(rho) >= 1.0 - 1e-12:
        t_stat = math.copysign(1e6, rho)
        p_val = 0.0
    else:
        t_stat = rho * math.sqrt((n - 2) / (1.0 - rho * rho))
        p_val = _student_t_two_sided_pvalue(t_stat, n - 2)
    return {
        "available": True,
        "n": n,
        "rank_ic": rho,
        "t_stat": t_stat,
        "p_value": p_val,
    }


def _row_rt_impact_frac(row: dict) -> float:
    adtv = row.get("adtv_20d_usd")
    vol6 = row.get("six_month_vol")
    if not adtv or adtv <= 0 or not vol6 or vol6 <= 0:
        return 0.0015  # default conservative 15 bps RT fallback when volume missing
    daily_vol = float(vol6) / math.sqrt(126.0)
    one_way_frac = 0.0005 + 0.5 * daily_vol * math.sqrt(10_000_000.0 / float(adtv))
    return min(0.10, 2.0 * one_way_frac)


def compute_quantile_spread(
    rows: list[dict],
    factor_key: str,
    factor_label: str,
    higher_is_bullish: bool = True,
) -> dict:
    """Compute Top-vs-Bottom Tercile/Quintile forward return spread (gross & net of $10M impact) + Rank IC."""
    usable = [
        r
        for r in rows
        if r.get(factor_key) is not None and r.get("realized_fwd_return_pct") is not None
    ]
    n = len(usable)
    if n < 6:
        return {
            "factor_key": factor_key,
            "factor_label": factor_label,
            "available": False,
            "n": n,
            "reason": "Need >= 6 valid observations with factor & forward return.",
        }

    xs_dir = [float(r[factor_key]) * (1.0 if higher_is_bullish else -1.0) for r in usable]
    ys_ret = [float(r["realized_fwd_return_pct"]) for r in usable]
    ic_res = compute_spearman_rank_ic(xs_dir, ys_ret)

    sorted_rows = sorted(
        usable,
        key=lambda r: float(r[factor_key]) * (1.0 if higher_is_bullish else -1.0),
    )
    bucket_scheme = "Quintile (Top/Bot 20%)" if n >= 25 else "Tercile (Top/Bot 33%)"
    k = max(2, n // 5) if n >= 25 else max(2, n // 3)
    bottom_leg = sorted_rows[:k]
    top_leg = sorted_rows[-k:]

    top_rets = [float(r["realized_fwd_return_pct"]) for r in top_leg]
    bot_rets = [float(r["realized_fwd_return_pct"]) for r in bottom_leg]
    top_mean = statistics.mean(top_rets)
    bot_mean = statistics.mean(bot_rets)
    gross_spread = top_mean - bot_mean

    mean_impact = statistics.mean(_row_rt_impact_frac(r) for r in (top_leg + bottom_leg))
    net_spread = gross_spread - mean_impact
    cohort_med = statistics.median(ys_ret)
    hit_rate = sum(1 for v in top_rets if v > cohort_med) / len(top_rets)

    return {
        "factor_key": factor_key,
        "factor_label": factor_label,
        "direction": "Higher=Bullish" if higher_is_bullish else "Lower=Bullish (Contrarian)",
        "available": True,
        "n": n,
        "bucket_scheme": bucket_scheme,
        "bucket_size": k,
        "rank_ic": ic_res.get("rank_ic") if ic_res.get("available") else None,
        "ic_p_value": ic_res.get("p_value") if ic_res.get("available") else None,
        "top_mean_return": top_mean,
        "bottom_mean_return": bot_mean,
        "gross_spread": gross_spread,
        "est_rt_impact_bps": mean_impact * 10000.0,
        "net_spread_after_impact": net_spread,
        "top_hit_rate_vs_median": hit_rate,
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
    """Evaluate historical (ticker, as_of_date, label) cases and compute statistical Rank IC / Quantile spreads."""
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

    factor_specs = [
        ("piotroski_f", "Piotroski F-Score", True),
        ("g_implied", "Implied Residual Growth (Low=Cheap)", False),
        ("spec_weight", "Speculation Weight % (Low=Anchored)", False),
        ("beneish_m", "Beneish M-Score (Low=Clean)", False),
        ("dechow_f", "Dechow F-Score (Low=Clean)", False),
        ("modern_flags_count", "Modern EM Flags (Low=Clean)", False),
    ]
    factor_calibration = [
        compute_quantile_spread(valid, key, lbl, higher_is_bullish=bull)
        for key, lbl, bull in factor_specs
    ]
    sample_warning = (
        f"Small cross-section (N={len(valid)} < 30): directional calibration sanity check only — pass --cases-file with >=100 equities across multiple rebalance dates for statistically robust factor IC validation."
        if len(valid) < 30
        else None
    )

    return {
        "cases_total": len(rows),
        "cases_succeeded": len(valid),
        "horizon_days": horizon_days,
        "all_zero_lookahead_ok": all_ok,
        "sample_size_warning": sample_warning,
        "factor_calibration": factor_calibration,
        "rows": rows,
    }


def format_pit_markdown(cal: dict) -> str:
    """Render Point-in-Time historical backtest, zero-lookahead audit, and Rank IC / Quantile table as Markdown."""
    lines: list[str] = []
    lines.append("# EDGAR X-Ray Point-in-Time Calibration & Zero-Lookahead Audit")
    lines.append(
        f"- **Cases**: `{cal['cases_succeeded']} / {cal['cases_total']}` succeeded | **Forward Horizon**: `{cal['horizon_days']}d` | **All Zero-Lookahead & Identity Invariants Passed**: `{cal['all_zero_lookahead_ok']}`"
    )
    if cal.get("sample_size_warning"):
        lines.append(f"> **STATISTICAL POWER NOTICE**: {cal['sample_size_warning']}")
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

    avail_cal = [fc for fc in (cal.get("factor_calibration") or []) if fc.get("available")]
    if avail_cal:
        lines.append("\n## Cross-Sectional Factor Calibration (Rank IC & Quantile Spread Net of $10M Impact)")
        lines.append(
            "| Factor | Alignment | N | Bucket | Rank IC | `p-val` | Top Mean | Bot Mean | Gross Spread | RT Impact | Net Spread | Top Hit vs Med |"
        )
        lines.append(
            "| :--- | :--- | ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
        )
        for fc in avail_cal:
            ic_s = f"{fc['rank_ic']:+.3f}" if fc.get("rank_ic") is not None else "N/A"
            pv_s = f"{fc['ic_p_value']:.3f}" if fc.get("ic_p_value") is not None else "N/A"
            lines.append(
                f"| {fc['factor_label']} | {fc['direction']} | {fc['n']} | {fc['bucket_scheme']} (k={fc['bucket_size']}) | {ic_s} | {pv_s} | {fc['top_mean_return']:+.1%} | {fc['bottom_mean_return']:+.1%} | {fc['gross_spread']:+.1%} | {fc['est_rt_impact_bps']:.0f} bps | {fc['net_spread_after_impact']:+.1%} | {fc['top_hit_rate_vs_median']:.0%} |"
            )

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="EDGAR X-Ray Point-in-Time Historical Validator")
    parser.add_argument(
        "--preset",
        choices=["default4", "institutional20"],
        default="default4",
        help="Built-in historical PIT cohort (default4 or 20-stock stratified institutional20)",
    )
    parser.add_argument(
        "--cases",
        default=None,
        help="Comma-separated cases formatted as TICKER:YYYY-MM-DD[:LABEL] (overrides preset)",
    )
    parser.add_argument(
        "--cases-file",
        default=None,
        help="Path to CSV or JSON file of historical TICKER,YYYY-MM-DD[,LABEL] cases for large-N calibration",
    )
    parser.add_argument("--horizon-days", type=int, default=365, help="Post-hoc forward return horizon in days (default 365)")
    parser.add_argument("--no-forward-return", action="store_true", help="Skip Yahoo Finance realized forward return lookup")
    parser.add_argument("--deep", action="store_true", help="Also run 10-K/20-F and DEF 14A scans at each historical cutoff")
    parser.add_argument("--no-quote", action="store_true", help="Skip entry market quote inside engine")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()

    if args.cases_file:
        cases = load_cases_file(args.cases_file)
    elif args.cases:
        cases = [parse_case_spec(item) for item in args.cases.split(",") if item.strip()]
    elif args.preset == "institutional20":
        cases = INSTITUTIONAL_20_CASES
    else:
        cases = DEFAULT_BENCHMARK_CASES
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
