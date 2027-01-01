#!/usr/bin/env python3
"""EDGAR X-Ray: Institutional US Equity Accounting, Quantitative Diagnostics, Forensic, Alt-Data & Portfolio Engine."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date
import json
import math
import re
import statistics
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from alt_data import collect_public_alt_data  # noqa: E402
from edgar_client import (  # noqa: E402
    ANNUAL_FORMS,
    DEFAULT_CACHE_DIR,
    _parse_iso_date,
    extract_annual_series,
    extract_company_metadata,
    extract_sec_events,
    fetch_company_facts,
    fetch_dated_log_returns,
    fetch_earnings_release_exhibits,
    fetch_exhibit_21,
    fetch_filing_summary_segment_reports,
    fetch_filing_text,
    fetch_foreign_6k_earnings_exhibits,
    fetch_market_quote,
    fetch_recent_form4_transactions,
    fetch_submissions,
    filter_company_facts_as_of,
    filter_submissions_as_of,
    resolve_entity,
)
from filing_diff import (  # noqa: E402
    analyze_audit_report_signals,
    analyze_concentration_exposure,
    analyze_disclosure_quality_and_governance,
    analyze_management_commentary,
    compare_exhibit_21,
    compute_yoy_10k_diff,
    html_to_clean_text,
)
from interrogation import (  # noqa: E402
    build_interrogation_dossier_with_map,
    run_openai_compatible_audit,
    unmask_blind_text,
)
from proxy_audit import analyze_proxy_statement  # noqa: E402
from real_options import compute_real_options_analysis  # noqa: E402
from sector_models import compute_sector_diagnostics  # noqa: E402
from table_parser import extract_segment_table, parse_sec_rfile_segment_table  # noqa: E402
from value_engine import (  # noqa: E402
    _clamp,
    _fmt_days,
    _fmt_money,
    _fmt_mult,
    _fmt_num,
    _fmt_pct,
    _fmt_ps,
    _fmt_ps_sh,
    _safe_div,
    analyze_ticker,
    compute_quant_diagnostics,
    compute_forensic_screen,
    compute_intangible_capital_adjustment,
    compute_valuation_anchor,
    maybe_enrich_multiclass_shares,
    reformulate_statements,
)


CURATED_PEER_BASKETS: list[tuple[set[str], list[str]]] = [
    ({"PLTR", "SNOW", "DDOG", "CRWD", "NOW", "MDB", "AI", "CFLT"}, ["SNOW", "DDOG", "CRWD", "NOW"]),
    ({"PANW", "FTNT", "ZS", "NET", "OKTA", "S"}, ["CRWD", "FTNT", "ZS", "NET"]),
    ({"NVDA", "AMD", "AVGO", "QCOM", "INTC", "MU", "MRVL", "ARM"}, ["AMD", "AVGO", "QCOM", "INTC"]),
    ({"SMCI", "DELL", "HPE", "ANET", "VRT"}, ["DELL", "HPE", "ANET", "VRT"]),
    ({"AAPL", "MSFT", "GOOGL", "GOOG", "META", "AMZN"}, ["MSFT", "AAPL", "GOOGL", "META"]),
    ({"TSLA", "RIVN", "LCID", "GM", "F"}, ["GM", "F", "RIVN", "BYDDY"]),
    ({"CALM", "FDP", "PPC", "TSN", "CELH"}, ["CALM", "PPC", "TSN"]),
    ({"WMT", "COST", "TGT", "DG", "DLTR"}, ["WMT", "COST", "TGT", "DG"]),
    ({"SBUX", "LKNCY", "CMG", "DPZ", "MCD", "BROS"}, ["SBUX", "CMG", "DPZ", "BROS"]),
    ({"DUOL", "COUR", "MTCH", "PINS", "RDDT"}, ["COUR", "PINS", "MTCH", "RDDT"]),
    ({"DECK", "NKE", "LULU", "CROX", "UAA"}, ["NKE", "LULU", "CROX", "UAA"]),
]


# ---------------------------------------------------------------------------
# Module 1: Reserve Quality & RNOA Sustainability (Q-Score, S-Score, Big Bath)
# ---------------------------------------------------------------------------

def compute_reserve_and_sustainability(
    annual: list[dict],
    ref_rows: list[dict],
    sloan_accruals: float | None = None,
) -> dict:
    """Compute Multi-Reserve Q-Score (R&D + Adv + LIFO), Quantitative 0-1 S-Score, and Big-Bath/LIFO signals."""
    if len(annual) < 2:
        return {"available": False, "reason": "Need >= 2 fiscal years for Q-Score and S-Score."}

    weights = [1.0, 0.8, 0.6, 0.4, 0.2]

    def _rd_reserve_at(idx: int, win: int) -> float | None:
        has_any = False
        total = 0.0
        for k in range(win):
            pos = idx - k
            if pos >= 0 and annual[pos].get("rd_expense") is not None:
                has_any = True
                total += weights[k] * float(annual[pos]["rd_expense"])
        return total if has_any else None

    # Compare C_t and C_{t-1} using identical lookback window length across all disclosed reserve types
    idx_t = len(annual) - 1
    idx_t1 = len(annual) - 2
    common_win = min(5, idx_t1 + 1)
    rd_res_t = _rd_reserve_at(idx_t, common_win)
    rd_res_t1 = _rd_reserve_at(idx_t1, common_win)

    adv_curr = annual[-1].get("advertising_expense")
    adv_prev = annual[-2].get("advertising_expense")
    adv_prev2 = annual[-3].get("advertising_expense") if len(annual) >= 3 else None
    adv_res_t = None
    adv_res_t1 = None
    if adv_curr is not None and adv_prev is not None and (adv_curr > 0 or adv_prev > 0):
        if adv_prev2 is not None:
            adv_res_t = float(adv_curr) + 0.5 * float(adv_prev)
            adv_res_t1 = float(adv_prev) + 0.5 * float(adv_prev2)
        else:
            adv_res_t = float(adv_curr)
            adv_res_t1 = float(adv_prev)

    rev_t = annual[-1].get("revenue")
    rev_t1 = annual[-2].get("revenue")
    lifo_curr = annual[-1].get("lifo_reserve")
    lifo_prev = annual[-2].get("lifo_reserve")
    lifo_dip_flag = bool(
        lifo_curr is not None
        and lifo_prev is not None
        and lifo_curr < lifo_prev * 0.92
        and (lifo_prev - lifo_curr) > 0.005 * max(1.0, rev_t or 0.0)
    )

    tot_res_t = 0.0
    tot_res_t1 = 0.0
    components_included: list[str] = []
    if rd_res_t is not None and rd_res_t1 is not None:
        tot_res_t += rd_res_t
        tot_res_t1 += rd_res_t1
        components_included.append("R&D")
    if adv_res_t is not None and adv_res_t1 is not None:
        tot_res_t += adv_res_t
        tot_res_t1 += adv_res_t1
        components_included.append("Advertising")
    if lifo_curr is not None and lifo_prev is not None:
        tot_res_t += float(lifo_curr)
        tot_res_t1 += float(lifo_prev)
        components_included.append("LIFO")

    noa_t = ref_rows[-1]["noa"]
    noa_t1 = ref_rows[-2]["noa"]
    ta_t = annual[-1].get("total_assets")
    ta_t1 = annual[-2].get("total_assets")

    use_noa = (
        noa_t > 0
        and noa_t1 > 0
        and (
            ta_t is None
            or ta_t1 is None
            or ta_t <= 0
            or ta_t1 <= 0
            or (noa_t > 0.15 * ta_t and noa_t1 > 0.15 * ta_t1)
        )
    )
    denom_t = noa_t if use_noa else ta_t
    denom_t1 = noa_t1 if use_noa else ta_t1
    denom_label = "NOA" if use_noa else "Total_Assets (Near-Zero/Negative NOA fallback)"

    c_t = _safe_div(tot_res_t, denom_t) if components_included else None
    c_t1 = _safe_div(tot_res_t1, denom_t1) if components_included else None
    q_score = (c_t - c_t1) if (c_t is not None and c_t1 is not None) else None

    rd_pct_t = _safe_div(annual[-1].get("rd_expense"), annual[-1].get("revenue"))
    rd_pct_t1 = _safe_div(annual[-2].get("rd_expense"), annual[-2].get("revenue"))
    rd_intensity_delta = (rd_pct_t - rd_pct_t1) if (rd_pct_t is not None and rd_pct_t1 is not None) else None

    sga_pct_t = _safe_div(annual[-1].get("sga_expense"), annual[-1].get("revenue"))
    sga_pct_t1 = _safe_div(annual[-2].get("sga_expense"), annual[-2].get("revenue"))
    sga_intensity_delta = (sga_pct_t - sga_pct_t1) if (sga_pct_t is not None and sga_pct_t1 is not None) else None

    opm_t = ref_rows[-1].get("opm")
    opm_t1 = ref_rows[-2].get("opm")
    delta_opm = (opm_t - opm_t1) if (opm_t is not None and opm_t1 is not None) else None

    q_interp = "Neutral / Minimal Hidden-Reserve Shift"
    if q_score is not None:
        if q_score < -0.015:
            q_interp = (
                "RESERVE RELEASE RISK (Q < -1.5%): Unrecorded reserve pool shrinking vs. capital base "
                "(or NOA growing faster than innovation/brand/LIFO reserves), potentially flattering current RNOA."
            )
        elif q_score > 0.015:
            q_interp = (
                "CONSERVATIVE RESERVE BUILD (Q > +1.5%): Expensed reserves expanding relative to capital, "
                "temporarily depressing GAAP RNOA while creating future hidden-asset support."
            )
    if rd_intensity_delta is not None and rd_intensity_delta < -0.01 and delta_opm is not None and delta_opm > 0.01:
        q_interp += " Note: R&D/Rev dropped while OPM rose — verify innovation isn't starved to hit margin targets."

    # Quantitative Operating Sustainability S-Score (0.00 - 1.00)
    sales_growth = _safe_div((rev_t or 0.0) - (rev_t1 or 0.0), rev_t1) if (rev_t is not None and rev_t1) else None
    noa_growth = _safe_div(noa_t - noa_t1, abs(noa_t1)) if abs(noa_t1) > 1e-6 else None
    conservative_reinvestment_note = None
    if q_score is not None and q_score > 0.015 and noa_growth is not None and noa_growth > 0.15:
        conservative_reinvestment_note = (
            f"Conservative-Accounting Reinvestment Distortion: Rapid asset expansion ({noa_growth:+.1%}) paired with rising expensed reserves "
            f"(Q={q_score:+.2%}) temporarily depresses GAAP RNOA while building future operating leverage."
        )
    ato_t = ref_rows[-1].get("ato")
    ato_t1 = ref_rows[-2].get("ato")
    delta_ato = (ato_t - ato_t1) if (ato_t is not None and ato_t1 is not None) else None
    growth_minus_noa = (sales_growth - noa_growth) if (sales_growth is not None and noa_growth is not None) else None

    acc_val = sloan_accruals
    if acc_val is None and annual[-1].get("ocf") is not None and ta_t and ta_t1:
        acc_val = _safe_div(ref_rows[-1]["net_income"] - annual[-1]["ocf"], 0.5 * (ta_t + ta_t1))

    s_numeric = 0.50
    if delta_opm is not None:
        s_numeric += _clamp(delta_opm / 0.04, -1.0, 1.0) * 0.14
    if delta_ato is not None:
        s_numeric += _clamp(delta_ato / 0.30, -1.0, 1.0) * 0.14
    if growth_minus_noa is not None and use_noa:
        s_numeric += _clamp(growth_minus_noa / 0.30, -1.0, 1.0) * 0.12
    if acc_val is not None:
        s_numeric -= _clamp(acc_val / 0.10, -1.0, 1.0) * 0.12
    if q_score is not None:
        s_numeric += _clamp(q_score / 0.03, -1.0, 1.0) * 0.08
    s_numeric = round(_clamp(s_numeric, 0.0, 1.0), 3)

    s_warnings: list[str] = []
    if delta_ato is not None and delta_ato < -0.15:
        s_warnings.append(f"Asset turnover declined ({delta_ato:+.2f}x): marginal capital productivity falling.")
    if growth_minus_noa is not None and use_noa and growth_minus_noa < -0.20:
        s_warnings.append(
            f"NOA grew {noa_growth:+.1%} vs. Sales {sales_growth:+.1%} ({growth_minus_noa:+.1%} gap): CapEx/working-capital intensity dragging RNOA sustainability."
        )
    if delta_opm is not None and delta_opm < -0.02:
        s_warnings.append(f"Operating margin compressed ({delta_opm:+.1%}).")
    if s_numeric >= 0.65 and not s_warnings:
        s_regime = "Strong / High RNOA Persistence"
    elif s_numeric < 0.45 or len(s_warnings) >= 2:
        s_regime = "Fading / Capital-Intensity or Accrual Pressure"
    else:
        s_regime = "Watch / Mixed Drivers"

    # Big Bath, LIFO Dipping & Cookie Jar Scanner
    big_bath_flags: list[str] = []
    if lifo_dip_flag:
        big_bath_flags.append(
            f"LIFO Reserve Liquidation / Dipping: LIFO reserve dropped from {_fmt_money(lifo_prev)} to {_fmt_money(lifo_curr)}, mechanically reducing COGS and inflating gross profit."
        )
    for i in range(1, len(annual)):
        prev_r = annual[i - 1]
        curr_r = annual[i]
        special = abs(prev_r.get("restructuring") or 0.0) + abs(prev_r.get("impairment") or 0.0)
        prev_rev = prev_r.get("revenue") or 0.0
        if prev_rev > 0 and special / prev_rev > 0.02:
            gp_prev = _safe_div(prev_r.get("gross_profit"), prev_rev)
            gp_curr = _safe_div(curr_r.get("gross_profit"), curr_r.get("revenue"))
            if gp_prev is not None and gp_curr is not None and (gp_curr - gp_prev) > 0.02:
                big_bath_flags.append(
                    f"FY{prev_r['fiscal_year']} restructuring/impairment ({_fmt_money(special)}, {special/prev_rev:.1%} of Rev) followed by FY{curr_r['fiscal_year']} GM jump ({gp_curr - gp_prev:+.1%})."
                )

    def_pct_t = _safe_div(ref_rows[-1]["deferred_revenue_total"], rev_t) if rev_t else None
    def_pct_t1 = _safe_div(ref_rows[-2]["deferred_revenue_total"], rev_t1) if rev_t1 else None
    if def_pct_t is not None and def_pct_t1 is not None and ref_rows[-2]["deferred_revenue_total"] > 0:
        if def_pct_t - def_pct_t1 < -0.02:
            big_bath_flags.append(
                f"Deferred revenue fell from {def_pct_t1:.1%} to {def_pct_t:.1%} of revenue (potential backlog/cookie-jar drawdown)."
            )

    return {
        "available": True,
        "q_score_analysis": {
            "rd_reserve_latest": rd_res_t,
            "rd_reserve_prior": rd_res_t1,
            "adv_reserve_latest": adv_res_t,
            "lifo_reserve_latest": lifo_curr,
            "lifo_dip_flag": lifo_dip_flag,
            "total_reserve_latest": tot_res_t if components_included else None,
            "total_reserve_prior": tot_res_t1 if components_included else None,
            "components_included": components_included,
            "window_years": common_win,
            "denominator_basis": denom_label,
            "c_score_latest": c_t,
            "c_score_prior": c_t1,
            "q_score_delta": q_score,
            "rd_pct_rev_latest": rd_pct_t,
            "rd_pct_rev_delta": rd_intensity_delta,
            "sga_pct_rev_latest": sga_pct_t,
            "sga_pct_rev_delta": sga_intensity_delta,
            "interpretation": q_interp,
        },
        "s_score_analysis": {
            "s_score_numeric": s_numeric,
            "sales_growth": sales_growth,
            "noa_growth": noa_growth,
            "delta_opm": delta_opm,
            "delta_ato": delta_ato,
            "sales_minus_noa_growth": growth_minus_noa,
            "conservative_reinvestment_note": conservative_reinvestment_note,
            "sustainability_regime": s_regime,
            "warnings": s_warnings,
        },
        "big_bath_and_cookie_jar_flags": big_bath_flags,
    }


# ---------------------------------------------------------------------------
# Module 2: Accounting-Based 5-Year Scenario Valuation Lattice
# ---------------------------------------------------------------------------

def compute_scenario_lattice(
    annual: list[dict],
    ref_rows: list[dict],
    valuation: dict,
    required_return_eq: float = 0.09,
    required_return_ent: float = 0.08,
    gdp_growth: float = 0.04,
    ttm_snapshot: dict | None = None,
    use_ttm: bool = False,
) -> dict:
    """Auto-calibrate Bear/Base/Bull 5-year accounting scenario pro-formas vs. current stock price."""
    if not valuation.get("available") or len(annual) < 2:
        return {"available": False, "reason": "Requires live market valuation and >=2 years of history."}

    revs = [r["revenue"] for r in annual if r.get("revenue") and r["revenue"] > 0]
    if len(revs) < 2:
        return {"available": False, "reason": "Insufficient positive revenue history."}

    lookback_revs = revs[-min(4, len(revs)):]
    cagr = (lookback_revs[-1] / lookback_revs[0]) ** (1.0 / (len(lookback_revs) - 1)) - 1.0

    # Normalize trailing OPM & Net Margin when abnormal ETR (<5% or >35%) distorts GAAP earnings
    core_opms: list[float] = []
    for r in ref_rows[-min(3, len(ref_rows)):]:
        if r.get("abnormal_tax_flag") and r.get("operating_income_gaap") is not None and r.get("revenue"):
            core_opms.append((r["operating_income_gaap"] * 0.79) / r["revenue"])
        elif r.get("opm") is not None:
            core_opms.append(r["opm"])
    avg_opm = sum(core_opms) / len(core_opms) if core_opms else 0.15
    latest_row = ref_rows[-1]
    if latest_row.get("abnormal_tax_flag") and latest_row.get("operating_income_gaap") is not None and latest_row.get("revenue"):
        latest_opm = (latest_row["operating_income_gaap"] * 0.79) / latest_row["revenue"]
    else:
        latest_opm = latest_row.get("opm") or avg_opm
    core_norm_used = any(r.get("abnormal_tax_flag") for r in ref_rows[-min(3, len(ref_rows)):])
    use_noa_model = (
        ref_rows[-1]["noa_regime"] == "POSITIVE"
        and ref_rows[-1].get("noa", 0) > 0
        and ref_rows[-1].get("ato") is not None
        and ref_rows[-1]["ato"] > 0
    )

    ttm_anchored = bool(
        use_ttm
        and ttm_snapshot
        and ttm_snapshot.get("available")
        and (ttm_snapshot.get("ttm_revenue") or 0.0) > 0.0
        and ttm_snapshot.get("ttm_operating_income") is not None
    )
    latest_sales = revs[-1]
    effective_cagr = cagr
    if ttm_anchored:
        ttm_rev = float(ttm_snapshot["ttm_revenue"])
        ttm_oi_pretax = float(ttm_snapshot["ttm_operating_income"])
        pt_fy = annual[-1].get("pretax_income")
        tax_fy = annual[-1].get("tax_expense")
        if latest_row.get("abnormal_tax_flag") or not pt_fy or pt_fy <= 0 or tax_fy is None:
            etr_ttm = 0.21
        else:
            etr_ttm = _clamp(tax_fy / pt_fy, 0.10, 0.30)
        latest_opm = (ttm_oi_pretax * (1.0 - etr_ttm)) / ttm_rev
        avg_opm = 0.35 * avg_opm + 0.65 * latest_opm
        latest_sales = ttm_rev
        if ttm_snapshot.get("latest_q_yoy_rev_growth") is not None:
            effective_cagr = 0.5 * cagr + 0.5 * float(ttm_snapshot["latest_q_yoy_rev_growth"])

    hist_start_g = _clamp(effective_cagr, -0.05, 0.40)
    shares = valuation["shares_outstanding"]
    price = valuation["price"]
    noa0 = valuation["noa0"]
    nfo0 = valuation["nfo0"]
    b0 = valuation["b0"]

    scenarios_cfg = [
        {
            "name": "Bear (Mean Reversion / Margin Fade)",
            "g1": _clamp(hist_start_g * 0.35, -0.05, 0.14),
            "g_fade": gdp_growth * 0.25,
            "opm_target": max(0.02, min(avg_opm, latest_opm) * 0.65 if min(avg_opm, latest_opm) < 0.12 else min(avg_opm, latest_opm) - 0.045),
            "ato_mult": 0.85,
            "g_term": -0.02,
        },
        {
            "name": "Base (Fade Toward Historical + GDP)",
            "g1": _clamp(hist_start_g * 0.70, 0.02, 0.24),
            "g_fade": min(gdp_growth, 0.035),
            "opm_target": 0.5 * avg_opm + 0.5 * latest_opm,
            "ato_mult": 1.00,
            "g_term": min(0.015, gdp_growth * 0.4),
        },
        {
            "name": "Bull (Sustained Moat & Scale Leverage)",
            "g1": _clamp(hist_start_g * 0.95, 0.06, 0.36),
            "g_fade": min(0.055, gdp_growth + 0.015),
            "opm_target": min(0.60, max(avg_opm, latest_opm) + 0.02),
            "ato_mult": 1.06,
            "g_term_cap": 0.03,
        },
    ]

    basis_suffix = " (TTM-Anchored)" if ttm_anchored else ""
    results: list[dict] = []
    if use_noa_model:
        ato_base = ref_rows[-1]["ato"]
        for cfg in scenarios_cfg:
            sales = latest_sales
            noa_prev = noa0
            pv_reoi = 0.0
            last_reoi = 0.0
            last_sales = sales
            last_oi = 0.0
            for yr in range(1, 6):
                w = (yr - 1) / 4.0
                g_yr = (1.0 - w) * cfg["g1"] + w * cfg["g_fade"]
                opm_yr = (1.0 - w) * latest_opm + w * cfg["opm_target"]
                ato_yr = max(0.2, ato_base * ((1.0 - w) * 1.0 + w * cfg["ato_mult"]))
                sales = sales * (1.0 + g_yr)
                oi = sales * opm_yr
                noa_curr = sales / ato_yr
                reoi = oi - required_return_ent * noa_prev
                pv_reoi += reoi / ((1.0 + required_return_ent) ** yr)
                noa_prev = noa_curr
                last_reoi = reoi
                last_sales = sales
                last_oi = oi
            g_raw = cfg.get("g_term", min(cfg.get("g_term_cap", 0.03), max(0.0, required_return_ent - 0.045)))
            g_t = min(g_raw, required_return_ent - 0.04)
            tv = (last_reoi * (1.0 + g_t)) / (required_return_ent - g_t)
            pv_tv = tv / ((1.0 + required_return_ent) ** 5)
            ev = noa0 + pv_reoi + pv_tv
            eq_val = ev - nfo0
            vps = eq_val / shares
            results.append(
                {
                    "scenario": cfg["name"],
                    "model_basis": f"Enterprise ReOI Lattice{basis_suffix}",
                    "yr5_sales": last_sales,
                    "yr5_earnings_or_oi": last_oi,
                    "intrinsic_equity_value": eq_val,
                    "intrinsic_per_share": vps,
                    "upside_pct": (vps - price) / price,
                }
            )
    else:
        # Equity RE Lattice when NOA <= 0 or financials excluded
        net_margins: list[float] = []
        for r in ref_rows[-min(3, len(ref_rows)):]:
            if r.get("revenue") and r["revenue"] > 0:
                ni_eff = (
                    r["core_normalized_ni"]
                    if (r.get("abnormal_tax_flag") and r.get("core_normalized_ni") is not None)
                    else r["net_income"]
                )
                net_margins.append(ni_eff / r["revenue"])
        avg_nm = sum(net_margins) / len(net_margins) if net_margins else 0.15
        last_ni_eff = (
            latest_row["core_normalized_ni"]
            if (latest_row.get("abnormal_tax_flag") and latest_row.get("core_normalized_ni") is not None)
            else latest_row["net_income"]
        )
        if ttm_anchored and ttm_snapshot.get("ttm_net_income") is not None:
            last_nm = float(ttm_snapshot["ttm_net_income"]) / latest_sales
            avg_nm = 0.35 * avg_nm + 0.65 * last_nm
        else:
            last_nm = (last_ni_eff / latest_row["revenue"]) if latest_row.get("revenue") else avg_nm
        div_paid = abs(annual[-1].get("dividends_paid") or 0.0)
        payout = _clamp(div_paid / max(1.0, last_ni_eff), 0.0, 0.8) if last_ni_eff > 0 else 0.0
        for cfg in scenarios_cfg:
            sales = latest_sales
            b_prev = max(1.0, b0)
            pv_re = 0.0
            last_re = 0.0
            last_sales = sales
            last_ni = 0.0
            nm_target = max(0.03, last_nm + (cfg["opm_target"] - latest_opm))
            for yr in range(1, 6):
                w = (yr - 1) / 4.0
                g_yr = (1.0 - w) * cfg["g1"] + w * cfg["g_fade"]
                nm_yr = (1.0 - w) * last_nm + w * nm_target
                sales = sales * (1.0 + g_yr)
                ni_yr = sales * nm_yr
                re_yr = ni_yr - required_return_eq * b_prev
                pv_re += re_yr / ((1.0 + required_return_eq) ** yr)
                b_prev = b_prev + ni_yr * (1.0 - payout)
                last_re = re_yr
                last_sales = sales
                last_ni = ni_yr
            g_raw = cfg.get("g_term", min(cfg.get("g_term_cap", 0.03), max(0.0, required_return_eq - 0.045)))
            g_t = min(g_raw, required_return_eq - 0.04)
            tv = (last_re * (1.0 + g_t)) / (required_return_eq - g_t)
            pv_tv = tv / ((1.0 + required_return_eq) ** 5)
            eq_val = b0 + pv_re + pv_tv
            vps = eq_val / shares
            results.append(
                {
                    "scenario": cfg["name"],
                    "model_basis": f"Equity RE Lattice (Negative/Excluded NOA){basis_suffix}",
                    "yr5_sales": last_sales,
                    "yr5_earnings_or_oi": last_ni,
                    "intrinsic_equity_value": eq_val,
                    "intrinsic_per_share": vps,
                    "upside_pct": (vps - price) / price,
                }
            )

    bear_vps = results[0]["intrinsic_per_share"]
    base_vps = results[1]["intrinsic_per_share"]
    bull_vps = results[2]["intrinsic_per_share"]
    prob_weighted_vps = 0.25 * bear_vps + 0.50 * base_vps + 0.25 * bull_vps
    prob_weighted_upside = (prob_weighted_vps - price) / price
    jensen_vs_base = prob_weighted_vps - base_vps
    upside_downside_skew = ((bull_vps - price) / (price - bear_vps)) if (bear_vps < price < bull_vps) else None

    return {
        "available": True,
        "historical_sales_cagr": cagr,
        "effective_growth_anchor": effective_cagr,
        "ttm_anchored": ttm_anchored,
        "core_normalized_anchor_used": core_norm_used,
        "scenarios": results,
        "prob_weighted_per_share": prob_weighted_vps,
        "prob_weighted_upside_pct": prob_weighted_upside,
        "jensen_vs_base_gap_ps": jensen_vs_base,
        "upside_downside_skew": upside_downside_skew,
    }


# ---------------------------------------------------------------------------
# Module 3: Dechow F-Score & Benford's Law First-Digit Test
# ---------------------------------------------------------------------------

def compute_dechow_f_score(annual: list[dict], is_financial_sector: bool = False) -> dict:
    """Compute Dechow et al. (2011) Model 1 F-Score for accounting misstatement risk."""
    if is_financial_sector:
        return {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."}
    if len(annual) < 2:
        return {"available": False, "reason": "Need >= 2 fiscal years for Dechow F-Score."}

    t = annual[-1]
    t1 = annual[-2]
    ta_t = t.get("total_assets")
    ta_t1 = t1.get("total_assets")
    if not ta_t or not ta_t1 or ta_t <= 0 or ta_t1 <= 0:
        return {"available": False, "reason": "Missing total assets."}
    avg_ta = 0.5 * (ta_t + ta_t1)

    def _wc_nco_fin(r: dict) -> tuple[float, float, float]:
        ca = r.get("current_assets") or 0.0
        cl = r.get("current_liabilities") or 0.0
        ta = r.get("total_assets") or 0.0
        tl = r.get("total_liabilities") if r.get("total_liabilities") is not None else max(0.0, ta - (r.get("equity") or 0.0))
        cash = r.get("cash") or 0.0
        fin_assets = r.get("financial_assets") or cash
        # RSST (2005) / Dechow (2011): FIN excludes operating cash & equivalents so pure cash accumulation yields zero accrual inflation
        st_inv = (
            r["st_investments_clean"]
            if r.get("st_investments_clean") is not None
            else max(0.0, fin_assets - cash)
        )
        lt_inv = r.get("lt_investments") or 0.0
        st_debt = r.get("st_debt_clean") or 0.0
        lt_debt = r.get("lt_debt_clean") or 0.0
        pref = r.get("preferred_stock") or 0.0
        wc = (ca - fin_assets) - (cl - st_debt)
        nco = (ta - ca - lt_inv) - (tl - cl - lt_debt)
        fin = (st_inv + lt_inv) - (st_debt + lt_debt + pref)
        return wc, nco, fin

    wc_t, nco_t, fin_t = _wc_nco_fin(t)
    wc_t1, nco_t1, fin_t1 = _wc_nco_fin(t1)
    wc_diff = wc_t - wc_t1
    nco_diff = nco_t - nco_t1
    fin_diff = fin_t - fin_t1
    rsst_acc = (wc_diff + nco_diff + fin_diff) / avg_ta
    d_wc_ratio = wc_diff / avg_ta
    d_nco_ratio = nco_diff / avg_ta
    d_fin_ratio = fin_diff / avg_ta

    ch_rec = ((t.get("receivables") or 0.0) - (t1.get("receivables") or 0.0)) / avg_ta
    ch_inv = ((t.get("inventory") or 0.0) - (t1.get("inventory") or 0.0)) / avg_ta
    soft_assets = max(0.0, ta_t - (t.get("cash") or 0.0) - (t.get("ppe_net") or 0.0)) / ta_t

    d_ar_t = (t.get("receivables") or 0.0) - (t1.get("receivables") or 0.0)
    cs_t = (t.get("revenue") or 0.0) - d_ar_t
    if len(annual) >= 3:
        t2 = annual[-3]
        d_ar_t1 = (t1.get("receivables") or 0.0) - (t2.get("receivables") or 0.0)
    else:
        d_ar_t1 = 0.0
    cs_t1 = (t1.get("revenue") or 0.0) - d_ar_t1
    ch_cs = _safe_div(cs_t - cs_t1, abs(cs_t1)) if abs(cs_t1) > 1e-6 else 0.0
    ch_cs = _clamp(ch_cs if ch_cs is not None else 0.0, -1.0, 2.0)

    if len(annual) >= 3 and annual[-3].get("total_assets"):
        avg_ta_prev = 0.5 * (ta_t1 + annual[-3]["total_assets"])
    else:
        avg_ta_prev = ta_t1
    roa_t = (t.get("net_income") or 0.0) / avg_ta
    roa_t1 = (t1.get("net_income") or 0.0) / avg_ta_prev
    ch_roa = roa_t - roa_t1

    eq_iss = t.get("equity_issuance") or 0.0
    shares_t = t.get("shares_diluted") or 0.0
    shares_t1 = t1.get("shares_diluted") or 0.0
    debt_up = (t.get("total_debt") or 0.0) > (t1.get("total_debt") or 0.0) * 1.05 + 1e6
    issue = 1.0 if (eq_iss > 1e6 or debt_up or (shares_t1 > 0 and shares_t > shares_t1 * 1.01)) else 0.0

    pv = (
        -7.893
        + 0.790 * rsst_acc
        + 2.518 * ch_rec
        + 1.191 * ch_inv
        + 1.979 * soft_assets
        + 0.171 * ch_cs
        - 0.932 * ch_roa
        + 1.029 * issue
    )
    prob = math.exp(pv) / (1.0 + math.exp(pv))
    f_score = prob / 0.0037

    if f_score > 2.45:
        tier = "High Risk (> 2.45)"
    elif f_score > 1.85:
        tier = "Substantial Risk (1.85 - 2.45)"
    elif f_score > 1.00:
        tier = "Above Normal Risk (1.00 - 1.85)"
    else:
        tier = "Normal / Low Risk (<= 1.00)"

    return {
        "available": True,
        "f_score": f_score,
        "predicted_probability": prob,
        "risk_tier": tier,
        "components": {
            "rsst_acc": rsst_acc,
            "d_wc_ratio": d_wc_ratio,
            "d_nco_ratio": d_nco_ratio,
            "d_fin_ratio": d_fin_ratio,
            "ch_rec": ch_rec,
            "ch_inv": ch_inv,
            "soft_assets": soft_assets,
            "ch_cs": ch_cs,
            "ch_roa": ch_roa,
            "issue": issue,
        },
    }


def chi2_df8_pvalue(chi2: float) -> float:
    """Exact upper-tail Chi-Square p-value for df=8 using stdlib math."""
    if chi2 <= 0.0:
        return 1.0
    u = 0.5 * chi2
    return min(1.0, math.exp(-u) * (1.0 + u + (u * u) / 2.0 + (u * u * u) / 6.0))


def compute_benford_analysis(
    company_facts: dict,
    latest_fy_end: str,
    prior_fy_end: str | None = None,
    locked_unit: str = "USD",
) -> dict:
    """Run Amiram-Bozanic-Rouen (2015) first-digit Benford test over annual reported XBRL facts."""
    expected = {d: math.log10(1.0 + 1.0 / d) for d in range(1, 10)}

    def _run_for_end(target_end: str) -> dict | None:
        t_dt = _parse_iso_date(target_end)
        if t_dt is None:
            return None
        facts_root = company_facts.get("facts", {})
        seen: dict[tuple[str, str], float] = {}
        for taxonomy in ("us-gaap", "ifrs-full"):
            facts_tax = facts_root.get(taxonomy, {})
            for tag, obj in facts_tax.items():
                for item in obj.get("units", {}).get(locked_unit, []):
                    if str(item.get("form", "")).upper() not in ANNUAL_FORMS:
                        continue
                    end_dt = _parse_iso_date(item.get("end"))
                    if end_dt is None or abs((end_dt - t_dt).days) > 15:
                        continue
                    if item.get("start"):
                        s_dt = _parse_iso_date(item.get("start"))
                        if s_dt is None or not (330 <= (end_dt - s_dt).days <= 385):
                            continue
                    val = item.get("val")
                    if val is None or abs(float(val)) < 1000.0:
                        continue
                    key = (tag, str(item.get("start") or "instant"))
                    seen[key] = float(val)

        magnitudes = [abs(v) for v in seen.values() if abs(v) >= 1000.0]
        if len(magnitudes) < 25:
            return {"n_facts": len(magnitudes), "sufficient": False}

        counts = {d: 0 for d in range(1, 10)}
        for m in magnitudes:
            s = f"{m:.6e}".lstrip("0")
            first_ch = next((ch for ch in s if ch in "123456789"), None)
            if first_ch:
                counts[int(first_ch)] += 1

        n = sum(counts.values())
        obs = {d: counts[d] / n for d in range(1, 10)}
        mad = sum(abs(obs[d] - expected[d]) for d in range(1, 10)) / 9.0
        chi2 = sum(((counts[d] - n * expected[d]) ** 2) / (n * expected[d]) for d in range(1, 10))
        p_val = chi2_df8_pvalue(chi2)
        sig_nonconf = bool(n >= 100 and mad > 0.015 and p_val < 0.05)

        if mad < 0.006:
            conformity = "Close Conformity (MAD < 0.006)"
        elif mad < 0.012:
            conformity = "Acceptable Conformity (0.006 - 0.012)"
        elif mad <= 0.015:
            conformity = "Marginally Acceptable (0.012 - 0.015)"
        elif sig_nonconf:
            conformity = "Statistically Significant Nonconformity (N >= 100, MAD > 0.015, p < 0.05)"
        else:
            conformity = "Elevated MAD — Not Statistically Significant (p >= 0.05 or N < 100; often GAAP aggregation/rounding)"

        top_deviations = sorted(
            [(d, obs[d] - expected[d]) for d in range(1, 10)],
            key=lambda x: abs(x[1]),
            reverse=True,
        )[:3]

        return {
            "sufficient": True,
            "n_facts": n,
            "mad": mad,
            "chi_square": chi2,
            "p_value": p_val,
            "statistically_significant_nonconformity": sig_nonconf,
            "conformity": conformity,
            "top_digit_deviations": [
                {"digit": d, "observed_pct": obs[d], "expected_pct": expected[d], "diff_pct": diff}
                for d, diff in top_deviations
            ],
        }

    latest_res = _run_for_end(latest_fy_end)
    prior_res = _run_for_end(prior_fy_end) if prior_fy_end else None
    mad_drift = None
    if latest_res and latest_res.get("sufficient") and prior_res and prior_res.get("sufficient"):
        mad_drift = latest_res["mad"] - prior_res["mad"]

    return {
        "available": bool(latest_res and latest_res.get("sufficient")),
        "latest_fy": latest_res,
        "prior_fy": prior_res,
        "yoy_mad_drift": mad_drift,
    }


# ---------------------------------------------------------------------------
# Module 4: Live 10-K Auditor & Footnote Scan + NT / 8-K Narrative Extractor
# ---------------------------------------------------------------------------

AUDIT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "PricewaterhouseCoopers (Big 4)",
        re.compile(r"PricewaterhouseCoopers(?:\s+(?:LLP|Zhong\s+Tian))?|PCAOB\s+ID[:\s#]*?(?:238|1424|1425)\b", re.IGNORECASE),
    ),
    (
        "Ernst & Young (Big 4)",
        re.compile(r"Ernst\s*&\s*Young(?:\s+(?:LLP|Hua\s+Ming))?|PCAOB\s+ID[:\s#]*?(?:42|1408|1409)\b", re.IGNORECASE),
    ),
    (
        "Deloitte & Touche (Big 4)",
        re.compile(r"Deloitte\s*(?:&\s*Touche|Touche\s+Tohmatsu)(?:\s+LLP)?|PCAOB\s+ID[:\s#]*?(?:34|1104|1113)\b", re.IGNORECASE),
    ),
    (
        "KPMG (Big 4)",
        re.compile(r"KPMG(?:\s+(?:LLP|Huazhen))?|PCAOB\s+ID[:\s#]*?(?:185|1186|1181)\b", re.IGNORECASE),
    ),
    (
        "BDO USA (Big 6)",
        re.compile(r"BDO\s+USA|PCAOB\s+ID[:\s#]*?243\b", re.IGNORECASE),
    ),
    (
        "Grant Thornton (Big 6)",
        re.compile(r"Grant\s+Thornton(?:\s+LLP)?|PCAOB\s+ID[:\s#]*?248\b", re.IGNORECASE),
    ),
    (
        "RSM US (Top Mid-Tier)",
        re.compile(r"RSM\s+US(?:\s+LLP)?|PCAOB\s+ID[:\s#]*?49\b", re.IGNORECASE),
    ),
]

RED_FLAG_PHRASES: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "material_weakness",
        "Material Weakness in Internal Controls",
        re.compile(
            r"(?:identified|concluded|determined|reported|existence\s+of|remediat(?:e|ing)|there\s+(?:is|are|was|were))\s+(?:a\s+|certain\s+)?material\s+weakness(?:es)?|material\s+weakness(?:es)?\s+in\s+(?:our|the\s+company'?s)\s+internal\s+control",
            re.IGNORECASE,
        ),
    ),
    (
        "going_concern",
        "Going Concern Doubt",
        re.compile(
            r"substantial\s+doubt\s+(?:exists\s+)?about\s+(?:our|the\s+company'?s)\s+ability\s+to\s+continue\s+as\s+a\s+going\s+concern|going\s+concern\s+(?:opinion|explanatory\s+paragraph|modification|qualification)",
            re.IGNORECASE,
        ),
    ),
    ("restatement", "Restatement / Non-Reliance", re.compile(r"non-reliance|restatement\s+of\s+(?:previously|prior)|restated\s+financial\s+statements", re.IGNORECASE)),
    ("related_party", "Related-Party Transactions", re.compile(r"related[- ]party\s+transaction|due\s+from\s+related\s+part", re.IGNORECASE)),
    ("vie_spe", "Variable Interest Entities (VIE / SPE)", re.compile(r"variable\s+interest\s+entit(?:y|ies)|special\s+purpose\s+entit", re.IGNORECASE)),
    ("level_3", "Level 3 Fair-Value Estimates", re.compile(r"Level\s+3\s+(?:assets|liabilities|fair\s+value|inputs|measurements)", re.IGNORECASE)),
    (
        "sec_subpoena",
        "SEC Inquiry / Subpoena / Investigation",
        re.compile(
            r"\bsubpoena|\bformal\s+investigation|SEC\s+(?:inquiry|investigation|enforcement|Division\s+of\s+Enforcement)|board(?:\s+of\s+directors)?(?:\s+\w+){0,8}\s+(?:investigation|special\s+committee)|special\s+committee\s+review",
            re.IGNORECASE,
        ),
    ),
    ("unbilled_ar", "Unbilled Receivables / Contract Assets", re.compile(r"unbilled\s+(?:receivables|revenue|accounts\s+receivable)", re.IGNORECASE)),
    ("est_change", "Change in Accounting Estimate / Useful Life", re.compile(r"change\s+in\s+accounting\s+estimate|extended\s+the\s+estimated\s+useful\s+lives", re.IGNORECASE)),
    ("bill_and_hold", "Bill-and-Hold / Channel Stuffing", re.compile(r"bill[- ]and[- ]hold|channel\s+stuffing", re.IGNORECASE)),
]

COMPLEXITY_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "vie_spe",
        "Variable Interest / Special Purpose Entities (VIE / SPE)",
        re.compile(r"\b(?:VIE|VIEs|SPE|SPEs|QSPE|SIV|SIVs)\b|variable\s+interest\s+entit(?:y|ies)|special\s+purpose\s+entit(?:y|ies)", re.IGNORECASE),
    ),
    (
        "rvg",
        "Residual Value Guarantees (RVG)",
        re.compile(r"residual\s+value\s+guarantee(?:s)?|\bRVG\b", re.IGNORECASE),
    ),
    (
        "supply_chain_finance",
        "Supply Chain Financing / Factoring",
        re.compile(r"supply\s+chain\s+financ(?:ing|e)|reverse\s+factoring|supplier\s+finance\s+program|factoring\s+of\s+receivables", re.IGNORECASE),
    ),
    (
        "structured_credit",
        "Structured Credit Vehicles (CDO/CLO/CoCo/ABCP/MBS)",
        re.compile(r"\b(?:CDO-squared|CDO|CDOs|CLO|CLOs|CoCo|ABCP|CMBS|RMBS)\b", re.IGNORECASE),
    ),
]

SQUEEZE_TRAP_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    (
        "digital_or_pref_dividend",
        "Digital / Non-Transferable Preferred Dividend",
        re.compile(r"digital\s+dividend|non-transferable\s+preferred|preferred\s+stock\s+dividend\s+to\s+common", re.IGNORECASE),
    ),
    (
        "dtc_restriction",
        "DTC Electronic Transfer Restriction",
        re.compile(r"not\s+eligible\s+for\s+electronic\s+transfer|Depository\s+Trust\s+Company.{0,80}(?:ineligible|restricted|non-transferable)", re.IGNORECASE),
    ),
    (
        "short_squeeze_commentary",
        "Naked Short / Squeeze Commentary",
        re.compile(r"\bnaked\s+short(?:ing|s)?\b|engineered\s+short\s+squeeze", re.IGNORECASE),
    ),
]

_CFO_ROLE_RE = re.compile(
    r"(?:chief\s+financial\s+officer|\bCFO\b|chief\s+accounting\s+officer|\bCAO\b|"
    r"principal\s+accounting\s+officer|principal\s+financial\s+officer|"
    r"audit\s+committee\s+chair|corporate\s+controller)",
    re.IGNORECASE,
)

_DEPART_VERB_RE = re.compile(
    r"\b(?:resign(?:ed|ing|ation)?|depart(?:ed|ing|ure)?|step(?:ping|ped)?\s+down|"
    r"terminat(?:ed|ing|ion)|ceas(?:ed|ing|e)\s+to\s+serve|leav(?:e|ing)\s+the\s+company|"
    r"mutual\s+separation|retir(?:e|ed|ing|ement)|transition(?:ed|ing)?\s+out)\b",
    re.IGNORECASE,
)


def parse_8k_502_cfo_departure(clean_text: str) -> list[dict]:
    """Identify confirmed CFO/CAO/Audit-Chair departure clauses in an 8-K 5.02 filing while ignoring routine comp grants."""
    hits: list[dict] = []
    seen_pos: list[int] = []
    for rm in _CFO_ROLE_RE.finditer(clean_text):
        lo = max(0, rm.start() - 260)
        hi = min(len(clean_text), rm.end() + 260)
        win = clean_text[lo:hi]
        if not _DEPART_VERB_RE.search(win):
            continue
        if any(abs(rm.start() - s) < 350 for s in seen_pos):
            continue
        seen_pos.append(rm.start())
        ex_lo = max(0, rm.start() - 160)
        ex_hi = min(len(clean_text), rm.end() + 290)
        excerpt = clean_text[ex_lo:ex_hi].strip()
        if len(excerpt) > 450:
            excerpt = excerpt[:447].rstrip() + "..."
        hits.append({"role_match": rm.group(0), "excerpt": f"...{excerpt}..."})
        if len(hits) >= 2:
            break
    return hits


_HYPOTHETICAL_OR_NEGATED_RE = re.compile(
    r"\b(?:could\s+result|may\s+require|may\s+result|may\s+cause|might|potential\s+future|if\s+we\s+fail|"
    r"even\s+if\s+quickly\s+remediated|does\s+not\s+currently\s+have|did\s+not\s+have\s+any|"
    r"no\s+material\s+weakness(?:es)?|no\s+level\s+3)\b",
    re.IGNORECASE,
)

_TOC_OR_INCORP_RE = re.compile(
    r"\b(?:table\s+of\s+contents|incorporated\s+by\s+reference|item\s+13\.\s+certain\s+relationships|"
    r"definitive\s+proxy\s+statement|proxy\s+statement\s+for\s+our|"
    r"level\s+3\s+inputs\s+are\s+unobservable|fair\s+value\s+hierarchy\s+under\s+the\s+guidance)\b",
    re.IGNORECASE,
)


def _is_hypothetical_or_negated(clean_text: str, start: int, end: int) -> bool:
    """Detect Risk-Factor hypotheticals, negations, or TOC/proxy-reference headers within +/-75 chars."""
    raw_lo = max(0, start - 75)
    raw_hi = min(len(clean_text), end + 75)
    raw_window = clean_text[raw_lo:raw_hi]
    if _TOC_OR_INCORP_RE.search(raw_window):
        return True
    pre = clean_text[raw_lo:start]
    post = clean_text[end:raw_hi]
    # Keep hypothetical/negation check within the current sentence when sentence breaks exist nearby
    for sep in (". ", "; "):
        idx_pre = pre.rfind(sep)
        if idx_pre != -1:
            pre = pre[idx_pre + len(sep):]
        idx_post = post.find(sep)
        if idx_post != -1:
            post = post[:idx_post]
    window = f"{pre} {clean_text[start:end]} {post}"
    return bool(_HYPOTHETICAL_OR_NEGATED_RE.search(window))


def scan_10k_text_for_flags(clean_text: str, market_cap: float | None = None) -> dict:
    """Detect audit firm, complexity acronyms, squeeze traps, and non-boilerplate forensic red flags."""
    # Check ALL occurrences of auditor report header (skipping Table of Contents hits) with full-text fallback
    detected_auditor = "Unknown / Not Detected in Audit Window"
    is_big_6 = False
    audit_matches = list(re.finditer(r"report\s+of\s+independent\s+registered\s+public\s+accounting\s+firm", clean_text, re.IGNORECASE))
    for am in audit_matches:
        win = clean_text[max(0, am.start() - 200): am.end() + 20000]
        for label, pat in AUDIT_PATTERNS:
            if pat.search(win):
                detected_auditor = label
                is_big_6 = "Big 4" in label or "Big 6" in label
                break
        if detected_auditor != "Unknown / Not Detected in Audit Window":
            break
    if detected_auditor == "Unknown / Not Detected in Audit Window":
        for label, pat in AUDIT_PATTERNS:
            if pat.search(clean_text):
                detected_auditor = label
                is_big_6 = "Big 4" in label or "Big 6" in label
                break

    non_big_6_large_cap_flag = bool(market_cap and market_cap > 500_000_000 and not is_big_6)

    phrase_hits: list[dict] = []
    filtered_boilerplate_count = 0
    filtered_by_category: dict[str, int] = {}
    for key, label, pat in RED_FLAG_PHRASES:
        matches = list(pat.finditer(clean_text))
        if not matches:
            continue
        confirmed = []
        filtered_cnt = 0
        for m in matches:
            if _is_hypothetical_or_negated(clean_text, m.start(), m.end()):
                filtered_cnt += 1
            else:
                confirmed.append(m)
        if filtered_cnt:
            filtered_boilerplate_count += filtered_cnt
            filtered_by_category[key] = filtered_cnt
        if not confirmed:
            continue

        snippets: list[str] = []
        seen_starts: list[int] = []
        for m in confirmed:
            if any(abs(m.start() - s) < 400 for s in seen_starts):
                continue
            seen_starts.append(m.start())
            lo = max(0, m.start() - 80)
            hi = min(len(clean_text), m.end() + 140)
            snip = clean_text[lo:hi].strip()
            if len(snip) > 250:
                snip = snip[:247].rstrip() + "..."
            snippets.append(f"...{snip}...")
            if len(snippets) >= 2:
                break
        phrase_hits.append(
            {
                "category": key,
                "label": label,
                "count": len(confirmed),
                "filtered_count": filtered_cnt,
                "snippets": snippets,
            }
        )

    # Complexity & Off-Balance Acronym Counter
    comp_counts: dict[str, int] = {}
    comp_highlights: list[dict] = []
    for key, label, pat in COMPLEXITY_PATTERNS:
        matches = [
            m
            for m in pat.finditer(clean_text)
            if not _TOC_OR_INCORP_RE.search(clean_text[max(0, m.start() - 75): min(len(clean_text), m.end() + 75)])
        ]
        comp_counts[key] = len(matches)
        if matches and key in {"rvg", "supply_chain_finance"}:
            m0 = matches[0]
            lo = max(0, m0.start() - 70)
            hi = min(len(clean_text), m0.end() + 160)
            snip = clean_text[lo:hi].strip()
            if len(snip) > 240:
                snip = snip[:237].rstrip() + "..."
            comp_highlights.append({"category": key, "label": label, "count": len(matches), "snippet": f"...{snip}..."})

    complexity_acronyms = {
        "total_mentions": sum(comp_counts.values()),
        "counts": comp_counts,
        "highlights": comp_highlights,
    }

    # Engineered Short-Squeeze / Corporate-Action Trap Scanner
    squeeze_trap_hits: list[dict] = []
    for key, label, pat in SQUEEZE_TRAP_PATTERNS:
        matches = [m for m in pat.finditer(clean_text) if not _is_hypothetical_or_negated(clean_text, m.start(), m.end())]
        if not matches:
            continue
        m0 = matches[0]
        lo = max(0, m0.start() - 70)
        hi = min(len(clean_text), m0.end() + 150)
        snip = clean_text[lo:hi].strip()
        if len(snip) > 240:
            snip = snip[:237].rstrip() + "..."
        squeeze_trap_hits.append({"category": key, "label": label, "count": len(matches), "snippet": f"...{snip}..."})

    return {
        "available": True,
        "text_length_chars": len(clean_text),
        "auditor": detected_auditor,
        "is_big_6_auditor": is_big_6,
        "non_big_6_large_cap_flag": non_big_6_large_cap_flag,
        "phrase_hits": phrase_hits,
        "complexity_acronyms": complexity_acronyms,
        "squeeze_trap_hits": squeeze_trap_hits,
        "filtered_boilerplate_count": filtered_boilerplate_count,
        "filtered_by_category": filtered_by_category,
    }


def fetch_and_audit_10k_and_events(
    cik_int: int,
    sec_events: dict,
    market_cap: float | None = None,
    skip_10k: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    as_of_date: str | None = None,
) -> dict:
    """Download latest 10-K/20-F, NT/4.01/4.02 narratives, and targeted 8-K 5.02 CFO/CAO departure clauses."""
    annual_audit: dict = {"available": False, "reason": "Skipped (--skip-10k) or no 10-K/20-F."}
    la = sec_events.get("latest_annual_filing")
    if not skip_10k and la and la.get("primary_document"):
        try:
            raw_html = fetch_filing_text(
                cik_int,
                la["accession"],
                la["primary_document"],
                use_cache=use_cache,
                cache_dir=cache_dir,
            )
            clean_txt = html_to_clean_text(raw_html)
            annual_audit = scan_10k_text_for_flags(clean_txt, market_cap=market_cap)
            annual_audit["form"] = la["form"]
            annual_audit["filing_date"] = la["filing_date"]
            annual_audit["accession"] = la["accession"]
            annual_audit["_latest_clean_text"] = clean_txt
            annual_audit["_latest_raw_html"] = raw_html
        except Exception as exc:
            annual_audit = {"available": False, "reason": f"10-K fetch/parse failed: {exc}"}

    # Pull verbatim explanation from up to 2 severe recent events (NT 10-K/Q or 8-K 4.01 / 4.02)
    severe_narratives: list[dict] = []
    for ev in sec_events.get("high_risk_events", []):
        if ev["code"] not in {"LATE_FILING", "8-K 4.01", "8-K 4.02"}:
            continue
        if len(severe_narratives) >= 2:
            break
        doc = ev.get("primary_document")
        if not doc:
            continue
        try:
            raw_ev = fetch_filing_text(
                cik_int, ev["accession"], doc, use_cache=use_cache, cache_dir=cache_dir
            )
            txt_ev = html_to_clean_text(raw_ev)
            excerpt = txt_ev[:900]
            for anchor in ("PART III - NARRATIVE", "Item 4.01", "Item 4.02", "unable to file"):
                pos = txt_ev.lower().find(anchor.lower())
                if pos != -1:
                    excerpt = txt_ev[pos: pos + 950]
                    break
            severe_narratives.append(
                {
                    "date": ev["date"],
                    "code": ev["code"],
                    "form": ev["form"],
                    "accession": ev["accession"],
                    "excerpt": excerpt.strip(),
                }
            )
        except Exception:
            continue

    # Targeted 8-K 5.02 CFO / CAO / Audit-Chair departure scan (up to 3 recent filings in 540d)
    cfo_cao_departures: list[dict] = []
    if not skip_10k:
        today = _parse_iso_date(as_of_date) or date.today()
        scanned_502 = 0
        for ev in sec_events.get("high_risk_events", []):
            if ev["code"] != "8-K 5.02":
                continue
            ev_dt = _parse_iso_date(ev.get("date"))
            if ev_dt is None or ev_dt > today or (today - ev_dt).days > 540:
                continue
            doc = ev.get("primary_document")
            if not doc:
                continue
            if scanned_502 >= 3:
                break
            scanned_502 += 1
            try:
                raw_502 = fetch_filing_text(
                    cik_int, ev["accession"], doc, use_cache=use_cache, cache_dir=cache_dir
                )
                txt_502 = html_to_clean_text(raw_502)
                for h in parse_8k_502_cfo_departure(txt_502):
                    cfo_cao_departures.append(
                        {
                            "date": ev["date"],
                            "accession": ev["accession"],
                            "role_match": h["role_match"],
                            "excerpt": h["excerpt"],
                        }
                    )
            except Exception:
                continue

    return {
        "annual_filing_audit": annual_audit,
        "severe_event_narratives": severe_narratives,
        "cfo_cao_departures": cfo_cao_departures,
    }


# ---------------------------------------------------------------------------
# Module 6: Peer Cross-Sectional Benchmarking
# ---------------------------------------------------------------------------

def resolve_peers(ticker: str, peers_arg: str | None) -> list[str]:
    norm = ticker.strip().upper()
    if peers_arg:
        raw = [p.strip().upper() for p in peers_arg.split(",") if p.strip()]
        return [p for p in raw if p != norm][:5]
    for group, defaults in CURATED_PEER_BASKETS:
        if norm in group:
            return [p for p in defaults if p != norm][:4]
    return []


def run_peer_benchmarking(
    target_res: dict,
    peer_tickers: list[str],
    required_return_eq: float = 0.09,
    skip_quote: bool = False,
    as_of_date: str | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Evaluate peer group with open value_engine and detect cross-sectional divergences."""
    if not peer_tickers:
        return {"available": False, "reason": "No peer tickers specified or mapped (pass --peers T1,T2,...)."}

    rows: list[dict] = []
    for pt in peer_tickers:
        try:
            pres = analyze_ticker(
                pt,
                required_return_eq=required_return_eq,
                years=4,
                skip_quote=skip_quote,
                as_of_date=as_of_date,
                use_cache=use_cache,
                cache_dir=cache_dir,
            )
        except Exception as exc:
            rows.append({"ticker": pt, "error": str(exc)})
            continue

        prefs = pres["reformulated"]
        pval = pres["valuation"]
        pfor = pres["forensic"]
        latest_r = prefs[-1]
        prev_r = prefs[-2] if len(prefs) >= 2 else None
        opm_d = (
            (latest_r["opm"] - prev_r["opm"])
            if (prev_r and latest_r["opm"] is not None and prev_r["opm"] is not None)
            else None
        )
        rows.append(
            {
                "ticker": pres["metadata"]["ticker"],
                "rnoa": latest_r.get("rnoa"),
                "opm": latest_r.get("opm"),
                "opm_delta": opm_d,
                "sbc_pct_rev": latest_r.get("sbc_pct_rev"),
                "dso": pfor.get("working_capital", {}).get("dso_latest") if pfor.get("available") else None,
                "sloan_accruals": pfor.get("sloan_accruals_ratio") if pfor.get("available") else None,
                "m_score": pfor.get("beneish", {}).get("m_score") if pfor.get("available") else None,
                "p_b": pval.get("p_b") if pval.get("available") else None,
                "p_e": pval.get("p_e") if pval.get("available") else None,
                "ev_sales": (
                    _safe_div(pval.get("enterprise_p_noa"), latest_r.get("revenue"))
                    if (pval.get("available") and latest_r.get("revenue"))
                    else None
                ),
                "e_p": pval.get("e_p") if pval.get("available") else None,
                "g_implied": pval.get("g_implied") if pval.get("available") else None,
            }
        )

    valid = [r for r in rows if "error" not in r]
    if not valid:
        return {"available": False, "reason": "All peer lookups failed.", "peers": rows}

    def _med(field: str) -> float | None:
        vals = [r[field] for r in valid if r.get(field) is not None]
        return statistics.median(vals) if vals else None

    medians = {
        k: _med(k)
        for k in (
            "rnoa",
            "opm",
            "opm_delta",
            "sbc_pct_rev",
            "dso",
            "sloan_accruals",
            "m_score",
            "p_b",
            "p_e",
            "ev_sales",
            "e_p",
            "g_implied",
        )
    }

    t_refs = target_res["reformulated"]
    t_last = t_refs[-1]
    t_prev = t_refs[-2] if len(t_refs) >= 2 else None
    t_opm_d = (t_last["opm"] - t_prev["opm"]) if (t_prev and t_last["opm"] is not None and t_prev["opm"] is not None) else None
    t_dso = target_res["forensic"].get("working_capital", {}).get("dso_latest") if target_res["forensic"].get("available") else None
    t_pb = target_res["valuation"].get("p_b") if target_res["valuation"].get("available") else None
    t_ev_sales = (
        _safe_div(target_res["valuation"].get("enterprise_p_noa"), t_last.get("revenue"))
        if (target_res["valuation"].get("available") and t_last.get("revenue"))
        else None
    )

    outliers: list[str] = []
    if t_opm_d is not None and medians["opm_delta"] is not None:
        if t_opm_d > 0.02 and medians["opm_delta"] <= 0.005:
            outliers.append(
                f"Peer Margin Divergence: Target OPM expanded ({t_opm_d:+.1%}) while peer median was flat/declining ({medians['opm_delta']:+.1%})."
            )
    if t_dso is not None and medians["dso"] is not None and (t_dso - medians["dso"]) > 15.0:
        outliers.append(
            f"Receivables Outlier: Target DSO ({t_dso:.1f}d) exceeds peer median ({medians['dso']:.1f}d) by +{t_dso - medians['dso']:.1f} days."
        )
    if t_pb is not None and medians["p_b"] is not None and medians["p_b"] > 0 and t_pb > 2.0 * medians["p_b"]:
        outliers.append(
            f"Valuation Premium: Target P/B ({t_pb:.1f}x) is {t_pb / medians['p_b']:.1f}x peer median ({medians['p_b']:.1f}x)."
        )
    if t_ev_sales is not None and medians["ev_sales"] is not None and medians["ev_sales"] > 0 and t_ev_sales > 2.5 * medians["ev_sales"]:
        outliers.append(
            f"EV/Sales Extreme Premium: Target EV/Sales ({t_ev_sales:.1f}x) exceeds 2.5x peer median ({medians['ev_sales']:.1f}x)."
        )

    return {
        "available": True,
        "peers": rows,
        "medians": medians,
        "outliers": outliers,
    }


# ---------------------------------------------------------------------------
# Module 7: Institutional Short-Seller Risk, Volatility Sizing & Zero-MNPI Research Playbook
# ---------------------------------------------------------------------------

def compute_short_risk_playbook(
    base_res: dict,
    q_s_res: dict,
    lattice_res: dict,
    dechow_res: dict,
    audit_10k_res: dict,
    form4_res: dict,
    peer_res: dict,
    max_loss_bps: float = 100.0,
    modern_res: dict | None = None,
    ads_ratio: float = 1.0,
    alt_data_res: dict | None = None,
    short_interest_pct: float | None = None,
    borrow_fee_bps: float | None = None,
) -> dict:
    """Compute 4-Pillar Scorecard, 5-Axis Short Pitch Evaluator, Tiered Catalysts, Mob Regime & Zero-MNPI Playbook."""
    val = base_res["valuation"]
    q = base_res["quote"]
    m = base_res["metadata"]
    for_sec = base_res["forensic"]
    sec_ev = base_res["sec_events"]
    aa = audit_10k_res.get("annual_filing_audit") or {}
    cfo_exits = audit_10k_res.get("cfo_cao_departures") or []

    # 1. Volatility-based short sizing (2-sigma upside loss cap)
    sigma_6m = q.get("six_month_vol")
    sigma_ann = q.get("annualized_vol")
    adtv_20d = q.get("adtv_20d_usd")
    sizing: dict = {"available": False}
    if sigma_6m and sigma_6m > 0:
        two_sigma_up = 2.0 * sigma_6m
        max_loss_frac = max_loss_bps / 10000.0
        max_pos_pct = min(0.10, max_loss_frac / two_sigma_up)
        if sigma_ann and sigma_ann > 0.55:
            expr = "High-Vol Regime (Ann. Vol > 55%): Prefer ATM/OTM Put Spreads or Short capped with OTM Calls to curb right-tail gamma."
        elif sigma_ann and sigma_ann < 0.30:
            expr = "Low-Vol Regime (Ann. Vol < 30%): Long Outright Puts or Put/Short blends offer attractive convexity."
        else:
            expr = "Moderate-Vol Regime: Sized Equity Short or Put Spreads paired with defined catalyst milestones."
        sizing = {
            "available": True,
            "max_loss_budget_bps": max_loss_bps,
            "six_month_realized_vol": sigma_6m,
            "annualized_vol": sigma_ann,
            "two_sigma_upside_move": two_sigma_up,
            "max_position_size_nav": max_pos_pct,
            "expression_guidance": expr,
        }

    # 2. Squeeze, Liquidity & Crowd/Mob Regime Guardrail
    squeeze_flags: list[str] = []
    lo52 = q.get("fifty_two_week_low")
    hi52 = q.get("fifty_two_week_high")
    mkt_cap = val.get("market_cap") if val.get("available") else None
    ratio_52w = (hi52 / lo52) if (lo52 and hi52 and lo52 > 0) else None
    has_trap = bool(aa.get("squeeze_trap_hits"))

    if has_trap:
        squeeze_flags.append("Engineered Corporate-Action / Squeeze-Trap language detected in 10-K (digital/non-transferable dividend or DTC restriction).")
    if ratio_52w and ratio_52w >= 2.2:
        squeeze_flags.append(f"High-momentum 52w expansion ({ratio_52w:.1f}x low-to-high): potential crowd/momentum squeeze risk; avoid unhedged over-sizing.")
    if mkt_cap and mkt_cap < 1_000_000_000:
        squeeze_flags.append("Small-cap (<$1B Market Cap): elevated float constriction & borrow-recall squeeze risk.")
    if adtv_20d is not None and adtv_20d < 20_000_000.0:
        squeeze_flags.append(f"Thin Liquidity ({_fmt_money(adtv_20d)} 20d ADTV): severe impact & borrow-recall squeeze risk.")
    if sigma_ann and sigma_ann > 0.60:
        squeeze_flags.append(f"Elevated realized volatility ({sigma_ann:.1%} annualized): strict small sizing required.")
    if sec_ev.get("shelf_offerings_count_3y", 0) >= 3:
        squeeze_flags.append(f"Active capital-markets issuance ({sec_ev['shelf_offerings_count_3y']} shelf/ATM filings in 36M) — watch dilution/ATM overhangs.")

    ftd_sig = ((alt_data_res or {}).get("signals") or {}).get("sec_ftd_regsho") or {}
    reg_sho_hit = bool(ftd_sig.get("reg_sho_threshold_flag"))
    if ftd_sig.get("available") and ftd_sig.get("flag"):
        squeeze_flags.append(f"Official SEC FTD / Reg SHO Alert: {ftd_sig.get('note')}")

    short_borrow_metrics: dict = {"available": False}
    if short_interest_pct is not None or borrow_fee_bps is not None:
        dtc = (
            (float(short_interest_pct) / 100.0) * mkt_cap / adtv_20d
            if (short_interest_pct is not None and short_interest_pct > 0 and mkt_cap and adtv_20d and adtv_20d > 0)
            else None
        )
        carry_drag = (float(borrow_fee_bps) / 10000.0) if (borrow_fee_bps is not None and borrow_fee_bps > 0) else None
        sb_flags: list[str] = []
        if short_interest_pct is not None and short_interest_pct >= 15.0:
            sb_flags.append(f"Crowded Short Interest ({short_interest_pct:.1f}% of MktCap/Float)")
        if dtc is not None and dtc >= 5.0:
            sb_flags.append(f"High Days-to-Cover ({dtc:.1f}d based on 20d ADTV)")
        if borrow_fee_bps is not None and borrow_fee_bps >= 500.0:
            sb_flags.append(f"Hard-to-Borrow Carry Drag ({borrow_fee_bps:.0f} bps / {carry_drag:.1%} annualized)")
        squeeze_flags.extend(sb_flags)
        short_borrow_metrics = {
            "available": True,
            "short_interest_pct": short_interest_pct,
            "days_to_cover": dtc,
            "borrow_fee_bps": borrow_fee_bps,
            "annual_carry_drag": carry_drag,
            "flags": sb_flags,
        }

    if reg_sho_hit or has_trap or (ratio_52w and ratio_52w >= 3.0 and sigma_ann and sigma_ann > 0.70) or (mkt_cap and mkt_cap < 5e8 and sigma_ann and sigma_ann > 0.65) or (adtv_20d is not None and adtv_20d < 5_000_000.0):
        mob_regime = "AVOID_OR_OPTIONS_ONLY"
    elif (short_interest_pct is not None and short_interest_pct >= 20.0) or (ftd_sig.get("flag")) or (ratio_52w and ratio_52w >= 2.2) or (sigma_ann and sigma_ann > 0.55) or ((q.get("six_month_return") or 0) > 0.60) or (adtv_20d is not None and adtv_20d < 20_000_000.0):
        mob_regime = "WAIT_TO_FADE_OR_CAPPED_SPREADS"
    elif (sigma_ann and sigma_ann > 0.35) or (mkt_cap and mkt_cap < 2e9):
        mob_regime = "PLAY_SMALL_SIZED"
    else:
        mob_regime = "STANDARD_INSTITUTIONAL_SIZING"

    # 3. 4-Pillar Short Scorecard
    necessity_1_mispricing: list[str] = []
    if val.get("available"):
        if (val.get("speculation_weight_pct") or 0) > 0.70:
            necessity_1_mispricing.append(f"Speculation weight = {val['speculation_weight_pct']:.1%} (g_implied={_fmt_pct(val.get('g_implied'))}).")
        if lattice_res.get("available"):
            base_case = next((s for s in lattice_res["scenarios"] if s["scenario"].startswith("Base")), None)
            if base_case and base_case["upside_pct"] < -0.20:
                necessity_1_mispricing.append(f"Base Scenario fair value implies {base_case['upside_pct']:+.1%} gap to current price.")
    if base_res.get("is_foreign_20f") and ads_ratio == 1.0:
        necessity_1_mispricing.append(
            "Foreign 20-F ordinary share count unadjusted for ADR conversion ratio (pass --ads-ratio to align Market Cap and Scenario Lattice per-share values)."
        )
    if q_s_res.get("available") and q_s_res["s_score_analysis"]["warnings"]:
        necessity_1_mispricing.extend(q_s_res["s_score_analysis"]["warnings"])

    necessity_2_sell_triggers: list[str] = []
    if for_sec.get("available"):
        if for_sec["beneish"]["flag"]:
            necessity_2_sell_triggers.append(f"Beneish M-Score = {for_sec['beneish']['m_score']:.2f} (> -1.78).")
        necessity_2_sell_triggers.extend(for_sec["divergences"])
    if dechow_res.get("available") and dechow_res["f_score"] > 1.0:
        necessity_2_sell_triggers.append(f"Dechow F-Score = {dechow_res['f_score']:.2f} ({dechow_res['risk_tier']}).")
    if cfo_exits:
        necessity_2_sell_triggers.append(f"Targeted 8-K 5.02 finance leadership departure(s): {len(cfo_exits)} confirmed event(s).")
    if form4_res.get("cluster_selling_flag"):
        necessity_2_sell_triggers.append(
            f"Form 4 Insider Cluster Selling: {len(form4_res['distinct_sellers'])} sellers (${form4_res['open_market_sells_usd']/1e6:.1f}M) with $0 open-market buying."
        )
    if peer_res.get("available"):
        necessity_2_sell_triggers.extend(peer_res["outliers"])

    # Tiered Catalysts (Known-Dated / Expected-Reporting / Probabilistic)
    known_dated: list[str] = []
    expected_reporting: list[str] = []
    probabilistic_cat: list[str] = []

    ipo_l = sec_ev.get("ipo_lockup") or {}
    if ipo_l.get("lockup_window_alert"):
        known_dated.append(f"IPO 180-day lockup expiry window around {ipo_l['est_lockup_expiry']} (IPO {ipo_l['ipo_date']}).")
    own_alt = sec_ev.get("ownership_alt_events") or {}
    if own_alt.get("form144_accel_flag"):
        known_dated.append(f"Form 144 insider pre-sale acceleration ({own_alt['form144_90d']} filings in 90d vs {own_alt['form144_prior_275d']} prior 275d).")
    if val.get("available") and (val.get("convertible_pct_mktcap") or 0.0) > 0.05:
        known_dated.append(f"Convertible debt overhang ({val['convertible_pct_mktcap']:.1%} of MktCap) creating refinancing/dilution checkpoints.")
    for ev in sec_ev.get("high_risk_events", [])[:4]:
        if ev["code"] == "LATE_FILING":
            known_dated.append(f"[{ev['date']}] {ev['code']}: {ev['description']} (strict SEC cure deadline).")
        elif ev["code"] in {"8-K 4.01", "8-K 4.02"}:
            expected_reporting.append(f"[{ev['date']}] {ev['code']}: {ev['description']}.")
    if cfo_exits:
        expected_reporting.append(f"Follow-through from confirmed 8-K 5.02 {cfo_exits[0]['role_match']} departure ({cfo_exits[0]['date']}).")
    if own_alt.get("sc13d_365d"):
        expected_reporting.append(f"Active SC 13D campaign ({len(own_alt['sc13d_365d'])} filings in 365d).")
    comp_cnts = (aa.get("complexity_acronyms") or {}).get("counts") or {}
    if comp_cnts.get("rvg", 0) > 0 or comp_cnts.get("supply_chain_finance", 0) > 0:
        expected_reporting.append(
            f"Off-balance complexity footnote updates (RVG={comp_cnts.get('rvg', 0)}, Supply-Chain Finance={comp_cnts.get('supply_chain_finance', 0)}) in upcoming 10-Q/10-K."
        )
    if val.get("available") and val.get("g_implied") and val["g_implied"] > 0.06:
        probabilistic_cat.append(f"Quarterly revenue/margin deceleration vs. {val['g_implied']:.1%} market-implied residual-earnings hurdle.")
    if peer_res.get("available") and peer_res.get("outliers"):
        probabilistic_cat.append("Mean reversion of margin or multiple premium against peer basket.")
    if alt_data_res:
        for af in alt_data_res.get("active_alt_flags", [])[:3]:
            probabilistic_cat.append(f"Alt-Data Divergence: {af}")

    necessity_4_catalysts = (known_dated + expected_reporting + probabilistic_cat)[:6]
    catalyst_tiers = {
        "known_dated": known_dated or ["No dated lockup, NT cure deadline, or Form 144 spike detected."],
        "expected_reporting": expected_reporting or ["Monitor upcoming 10-Q/10-K footnote and guidance updates."],
        "probabilistic": probabilistic_cat or ["Fundamental mean reversion if consensus growth moderates."],
    }

    # 4. Zero-MNPI Primary Research Playbook tailored to SIC & subscription mix
    sic = m.get("sic_int") or 0
    latest_ref_row = base_res["reformulated"][-1] if base_res.get("reformulated") else {}
    latest_def_rev = latest_ref_row.get("deferred_revenue_total") or 0.0
    latest_rev_p = latest_ref_row.get("revenue") or 0.0
    is_sw_sub = bool(
        sic in {7370, 7371, 7372, 7373, 7374}
        or (3500 <= sic <= 3699 and latest_rev_p > 0 and latest_def_rev > 0.25 * latest_rev_p)
    )
    var_tasks = [
        "Verify top triggered 10-K footnote clauses directly in MD&A and Note on Commitments/Related Parties (zero-MNPI public filings).",
        "Cross-check SEC EDGAR CORRESP/UPLOAD letters for unresolved SEC Staff accounting comments.",
    ]
    if is_sw_sub:
        var_tasks.extend([
            "Cross-check public USASpending.gov / SAM.gov federal contract awards against disclosed government backlog & RPO.",
            "Track public customer churn & seat-expansion sentiment via G2/Gartner reviews and public hiring trends.",
            "Conduct compliant former-AE / systems-integrator interviews (>6 months post-employment, strictly no MNPI) on discounting & quarter-end pull-forward.",
        ])
    elif 3500 <= sic <= 3699:
        var_tasks.extend([
            "Cross-check Asia/Taiwan supplier monthly revenues and public customs bills of lading against inventory/DSI expansion.",
            "Monitor secondary-market component spot pricing, lead-time compression, and distributor rebate chatter across channel partners.",
            "Track power-utility interconnection delays or hyperscaler CapEx guidance revisions governing end-demand timing.",
        ])
    else:
        var_tasks.extend([
            "Cross-check physical store/traffic/app-download trends or public pricing scrapes against disclosed same-store sales growth.",
            "Verify key customer/supplier concentrations via public trade registries and former-distributor calls (zero MNPI).",
        ])

    # Integrate Modern 2026 Earnings-Management flags into Pillar 1 & Pillar 2 if available
    var_tasks_tail: list[str] = []
    if modern_res and modern_res.get("available"):
        ai_c = modern_res.get("ai_circularity_and_commitments", {})
        if ai_c.get("investment_gains_flag"):
            necessity_1_mispricing.append(
                f"GAAP NI boosted by non-operating investment gains ({_fmt_money(ai_c.get('investment_gains'))}, {_fmt_pct(ai_c.get('inv_gains_pct_pretax'))} of pretax)."
            )
        if ai_c.get("purchase_obligations_flag"):
            necessity_1_mispricing.append(
                f"Large off-balance-sheet purchase obligations ({_fmt_money(ai_c.get('purchase_obligations'))}, {_fmt_pct(ai_c.get('po_pct_rev'))} of Rev)."
            )
        for mf in modern_res.get("active_modern_flags", []):
            necessity_2_sell_triggers.append(mf)
        if ai_c.get("nonmarketable_equity_flag"):
            var_tasks_tail.append(
                "Trace non-marketable equity / strategic ecosystem investments against customer concentration, circular cloud-credit deals, and purchase commitments."
            )
    var_tasks.extend(var_tasks_tail)

    # 5. 5-Axis Institutional Short Pitch Evaluator (1-5 deterministic score)
    spec_w = (val.get("speculation_weight_pct") or 0.0) if val.get("available") else 0.0
    g_imp = (val.get("g_implied") or 0.0) if val.get("available") else 0.0
    narr_pts = 1 + int(spec_w > 0.65) + int(g_imp > 0.055) + int(bool(ratio_52w and ratio_52w >= 2.0)) + int(bool(peer_res.get("outliers")))
    narr_pts = min(5, narr_pts)

    mod_flag_cnt = len(modern_res.get("active_modern_flags", [])) if (modern_res and modern_res.get("available")) else 0
    q_neg = bool(q_s_res.get("available") and q_s_res["q_score_analysis"].get("q_score_delta") is not None and q_s_res["q_score_analysis"]["q_score_delta"] < -0.015)
    acc_pts = 1
    if for_sec.get("available") and (for_sec["beneish"]["flag"] or for_sec["montier"]["c_score"] >= 4):
        acc_pts += 1
    if dechow_res.get("available") and dechow_res["f_score"] > 1.85:
        acc_pts += 1
    if mod_flag_cnt >= 2 or q_neg:
        acc_pts += 1
    if bool(aa.get("phrase_hits")) or bool(audit_10k_res.get("severe_event_narratives")) or bool(cfo_exits) or comp_cnts.get("rvg", 0) > 0:
        acc_pts += 1
    acc_pts = min(5, acc_pts)

    dil_hooks = (
        int(bool(aa.get("phrase_hits")))
        + int(bool(sec_ev.get("comment_letters_3y")))
        + int(bool(form4_res.get("filings_scanned", 0) >= 5))
        + int(bool(peer_res.get("available")))
        + int(bool(alt_data_res and any(s.get("available") for k, s in (alt_data_res.get("signals") or {}).items() if k not in {"sec_ownership", "liquidity_adtv"})))
    )
    dil_pts = min(5, max(1, 1 + dil_hooks))

    base_downside = False
    if lattice_res.get("available"):
        b_row = next((s for s in lattice_res["scenarios"] if s["scenario"].startswith("Base")), None)
        base_downside = bool(b_row and b_row["upside_pct"] < -0.20)
    s_num = (q_s_res.get("s_score_analysis") or {}).get("s_score_numeric") if q_s_res.get("available") else None
    edge_pts = min(
        5,
        1
        + int(base_downside)
        + int(bool(s_num is not None and s_num < 0.45))
        + int(bool(peer_res.get("outliers")))
        + int(bool(form4_res.get("cluster_selling_flag")) or mod_flag_cnt >= 2),
    )

    risk_map = {
        "STANDARD_INSTITUTIONAL_SIZING": 5,
        "PLAY_SMALL_SIZED": 4,
        "WAIT_TO_FADE_OR_CAPPED_SPREADS": 2,
        "AVOID_OR_OPTIONS_ONLY": 1,
    }
    risk_pts = risk_map.get(mob_regime, 3)

    short_pitch_evaluator = {
        "narrative_behavioral": {"score": narr_pts, "note": f"SpecWeight={_fmt_pct(spec_w)}, g_implied={_fmt_pct(g_imp, 2)}, 52wRatio={_fmt_mult(ratio_52w)}"},
        "accounting": {"score": acc_pts, "note": f"ModernFlags={mod_flag_cnt}, Q_neg={q_neg}, Confirmed10K={len(aa.get('phrase_hits', []))}, CFO_Exits={len(cfo_exits)}"},
        "diligence_readiness": {"score": dil_pts, "note": f"Public verification hooks count={dil_hooks}/5"},
        "variant_edge": {"score": edge_pts, "note": f"BaseLatticeDownside={base_downside}, S-Score={s_num if s_num is not None else 'N/A'}, PeerOutliers={len(peer_res.get('outliers', []))}"},
        "risk_mitigation": {"score": risk_pts, "note": f"MobRegime={mob_regime}, AnnVol={_fmt_pct(sigma_ann)}, ADTV={_fmt_money(adtv_20d)}"},
        "composite_average": round((narr_pts + acc_pts + dil_pts + edge_pts + risk_pts) / 5.0, 2),
    }

    return {
        "four_necessities": {
            "1_fundamentals_or_multiple": necessity_1_mispricing or ["No extreme multiple/S-Score distortion detected automatically."],
            "2_reasons_longs_sell": necessity_2_sell_triggers or ["No severe accrual/insider/peer trigger detected."],
            "3_borrow_and_squeeze_guardrails": squeeze_flags or ["No extreme small-cap or 52w-parabolic squeeze flag triggered."],
            "4_catalysts_6_to_12m": necessity_4_catalysts or ["Monitor upcoming 10-Q/10-K earnings and guidance revisions."],
        },
        "catalyst_tiers": catalyst_tiers,
        "crowd_mob_regime": mob_regime,
        "short_borrow_metrics": short_borrow_metrics,
        "short_pitch_evaluator": short_pitch_evaluator,
        "volatility_sizing": sizing,
        "zero_mnpi_var_playbook": var_tasks,
    }


# ---------------------------------------------------------------------------
# Module 8: Modern 2026 Earnings-Management & Manipulation Suite
# ---------------------------------------------------------------------------

def compute_modern_earnings_management(
    annual: list[dict],
    ref_rows: list[dict],
    forensic: dict,
    dechow_res: dict,
    q4_seasonality: dict | None = None,
    ttm: dict | None = None,
    is_financial_sector: bool = False,
) -> dict:
    """Detect late-2026 earnings-management, capitalization, circularity, and false-positive regimes."""
    if len(annual) < 2:
        return {
            "available": False,
            "reason": "Need >= 2 fiscal years for modern earnings-management checks.",
            "active_modern_flags": [],
        }

    t = annual[-1]
    t1 = annual[-2]
    latest_ref = ref_rows[-1]
    rev_t = t.get("revenue") or 0.0
    rev_t1 = t1.get("revenue") or 0.0
    pretax_t = t.get("pretax_income")
    rev_g = _safe_div(rev_t - rev_t1, rev_t1) if rev_t1 > 0 else None
    active_flags: list[str] = []

    # (a) Useful-Life / Depreciation Extension Boost
    ppe_g_t = t.get("ppe_gross")
    ppe_g_t1 = t1.get("ppe_gross")
    da_t = t.get("da")
    da_t1 = t1.get("da")
    if ppe_g_t and ppe_g_t > 0 and ppe_g_t1 and ppe_g_t1 > 0 and da_t and da_t > 0 and da_t1 and da_t1 > 0:
        life_t = ppe_g_t / da_t
        life_t1 = ppe_g_t1 / da_t1
        rate_t = da_t / ppe_g_t
        rate_t1 = da_t1 / ppe_g_t1
        delta_life = life_t - life_t1
        ep_boost_usd = (rate_t1 - rate_t) * ppe_g_t
        boost_pct_pretax = _safe_div(ep_boost_usd, abs(pretax_t)) if pretax_t and abs(pretax_t) > 1e-6 else None
        capex_to_gross_ppe = _safe_div(abs(t.get("capex") or 0.0), ppe_g_t)
        dep_flag = bool(
            delta_life >= 1.0
            and (rate_t1 - rate_t) >= 0.008
            and ep_boost_usd > 0
            and (boost_pct_pretax is None or boost_pct_pretax >= 0.05)
        )
        dep_note = (
            "Implied PP&E useful life extended sharply; check 10-K Note on PP&E for asset-life changes vs. back-end CapEx additions."
            if capex_to_gross_ppe and capex_to_gross_ppe > 0.25
            else "Implied PP&E depreciable life extended, reducing annual D&A drag on operating earnings."
        )
        dep_res = {
            "available": True,
            "implied_life_yrs_latest": life_t,
            "implied_life_yrs_prior": life_t1,
            "delta_implied_life_yrs": delta_life,
            "da_pct_gross_ppe_latest": rate_t,
            "da_pct_gross_ppe_prior": rate_t1,
            "estimated_pretax_boost_usd": ep_boost_usd if ep_boost_usd > 0 else 0.0,
            "boost_pct_of_pretax": boost_pct_pretax,
            "capex_to_gross_ppe": capex_to_gross_ppe,
            "flag": dep_flag,
            "note": dep_note if dep_flag else "Stable D&A / Gross PP&E cadence.",
        }
        if dep_flag:
            active_flags.append(
                f"Useful-Life / D&A Slowdown: Implied Gross PP&E life extended {life_t1:.1f}y -> {life_t:.1f}y "
                f"(+{delta_life:.1f}y, est. {_fmt_money(ep_boost_usd)} pretax boost)."
            )
    else:
        dep_res = {"available": False, "flag": False, "reason": "Gross PP&E or D&A missing in XBRL."}

    # (b) Bad-Debt Allowance Dipping (Credit Reserve Release)
    ar_t = t.get("receivables")
    ar_t1 = t1.get("receivables")
    all_t = t.get("bad_debt_allowance")
    all_t1 = t1.get("bad_debt_allowance")
    prov_t = t.get("allowance_provision")
    if ar_t is not None and ar_t1 is not None and all_t is not None and all_t1 is not None and (ar_t + all_t) > 0 and (ar_t1 + all_t1) > 0:
        gross_ar_t = ar_t + all_t
        gross_ar_t1 = ar_t1 + all_t1
        rate_t = all_t / gross_ar_t
        rate_t1 = all_t1 / gross_ar_t1
        delta_bps = (rate_t - rate_t1) * 10000.0
        ar_growth = _safe_div(ar_t - ar_t1, ar_t1) if ar_t1 > 0 else None
        release_est = max(0.0, (rate_t1 - rate_t) * gross_ar_t)
        prov_reversal = bool(prov_t is not None and prov_t < 0 and pretax_t and abs(prov_t) > 0.02 * abs(pretax_t))
        bd_flag = bool((delta_bps <= -30.0 and (ar_growth is None or ar_growth > 0.05)) or prov_reversal)
        bad_debt_res = {
            "available": True,
            "allowance_rate_latest": rate_t,
            "allowance_rate_prior": rate_t1,
            "delta_bps": delta_bps,
            "ar_yoy_growth": ar_growth,
            "allowance_provision": prov_t,
            "estimated_release_usd": release_est,
            "flag": bd_flag,
        }
        if bd_flag:
            active_flags.append(
                f"Bad-Debt Reserve Dipping: Allowance/Gross-AR fell {delta_bps:+.0f} bps "
                f"({rate_t1:.2%} -> {rate_t:.2%}) while AR grew {_fmt_pct(ar_growth)} (est. {_fmt_money(release_est)} boost)."
            )
    else:
        bad_debt_res = {"available": False, "flag": False, "reason": "Bad-debt allowance XBRL tags not disclosed."}

    # (c) Finished-Goods vs. Raw-Materials Inventory Skew
    inv_fg_t = t.get("inv_finished")
    inv_fg_t1 = t1.get("inv_finished")
    inv_raw_t = t.get("inv_raw")
    inv_raw_t1 = t1.get("inv_raw")
    if not is_financial_sector and inv_fg_t is not None and inv_fg_t1 is not None and inv_fg_t1 > 0:
        tot_inv_t = t.get("inventory") or ((inv_fg_t or 0.0) + (inv_raw_t or 0.0) + (t.get("inv_wip") or 0.0))
        tot_inv_t1 = t1.get("inventory") or ((inv_fg_t1 or 0.0) + (inv_raw_t1 or 0.0) + (t1.get("inv_wip") or 0.0))
        fg_share_t = _safe_div(inv_fg_t, tot_inv_t)
        fg_share_t1 = _safe_div(inv_fg_t1, tot_inv_t1)
        fg_yoy = _safe_div(inv_fg_t - inv_fg_t1, inv_fg_t1)
        raw_yoy = _safe_div(inv_raw_t - inv_raw_t1, inv_raw_t1) if (inv_raw_t is not None and inv_raw_t1 and inv_raw_t1 > 0) else None
        fg_minus_raw = (fg_yoy - raw_yoy) if (fg_yoy is not None and raw_yoy is not None) else None
        skew_flag = bool(
            fg_yoy is not None
            and (rev_g is None or fg_yoy > rev_g + 0.10)
            and (
                (fg_share_t is not None and fg_share_t1 is not None and (fg_share_t - fg_share_t1) > 0.04)
                or (fg_minus_raw is not None and fg_minus_raw > 0.20)
            )
        )
        raw_front_load = bool(raw_yoy is not None and fg_yoy is not None and (raw_yoy - fg_yoy) > 0.25)
        regime = (
            "Demand Stall / Finished-Goods Glut Risk"
            if skew_flag
            else ("Raw-Material Front-Loading (Supply/Backlog Build)" if raw_front_load else "Balanced Inventory Mix")
        )
        inv_res = {
            "available": True,
            "finished_goods_share_latest": fg_share_t,
            "finished_goods_share_prior": fg_share_t1,
            "finished_goods_yoy": fg_yoy,
            "raw_materials_yoy": raw_yoy,
            "fg_minus_raw_yoy": fg_minus_raw,
            "regime": regime,
            "flag": skew_flag,
        }
        if skew_flag:
            active_flags.append(
                f"Finished-Goods Inventory Skew: Finished Goods surged {fg_yoy:+.1%} YoY (vs Raw Materials {_fmt_pct(raw_yoy)} / Rev {_fmt_pct(rev_g)})."
            )
    else:
        inv_res = {"available": False, "flag": False, "reason": "Finished-goods inventory sub-tags not disclosed or excluded."}

    # (d) SaaS Software & Deferred Contract-Cost Capitalization Creep
    cc_t = t.get("cap_contract_cost_total")
    cc_t1 = t1.get("cap_contract_cost_total")
    sw_t = t.get("cap_software")
    sw_t1 = t1.get("cap_software")
    has_cap = any(x is not None and x > 0 for x in (cc_t, sw_t))
    if has_cap and rev_t > 0:
        cc_pct_t = _safe_div(cc_t, rev_t)
        cc_pct_t1 = _safe_div(cc_t1, rev_t1) if rev_t1 > 0 else None
        sw_pct_t = _safe_div(sw_t, rev_t)
        sw_pct_t1 = _safe_div(sw_t1, rev_t1) if rev_t1 > 0 else None
        delta_cc = (cc_t - cc_t1) if (cc_t is not None and cc_t1 is not None) else None
        delta_sw = (sw_t - sw_t1) if (sw_t is not None and sw_t1 is not None) else None
        comb_delta = max(0.0, delta_cc or 0.0) + max(0.0, delta_sw or 0.0)
        comb_pct_pretax = _safe_div(comb_delta, abs(pretax_t)) if pretax_t and abs(pretax_t) > 1e-6 else None
        cc_creep = cc_pct_t is not None and cc_pct_t1 is not None and (cc_pct_t - cc_pct_t1) > 0.01
        sw_creep = sw_pct_t is not None and sw_pct_t1 is not None and (sw_pct_t - sw_pct_t1) > 0.01
        material_shield = bool(
            comb_pct_pretax is not None
            and comb_pct_pretax > 0.15
            and ((cc_t or 0.0) + (sw_t or 0.0)) > 0.01 * rev_t
        )
        cap_flag = bool(cc_creep or sw_creep or material_shield)
        cap_res = {
            "available": True,
            "cap_contract_cost_latest": cc_t,
            "cap_contract_cost_pct_rev": cc_pct_t,
            "cap_contract_cost_delta": delta_cc,
            "cap_software_latest": sw_t,
            "cap_software_pct_rev": sw_pct_t,
            "cap_software_delta": delta_sw,
            "combined_yoy_build": comb_delta,
            "combined_build_pct_pretax": comb_pct_pretax,
            "flag": cap_flag,
        }
        if cap_flag:
            active_flags.append(
                f"Capitalization Creep (Software / ASC 606 Contract Costs): Balance rose by {_fmt_money(comb_delta)} "
                f"({_fmt_pct(comb_pct_pretax)} of Pretax Income; Contract Costs={_fmt_money(cc_t)}, {_fmt_pct(cc_pct_t)} of Rev)."
            )
    else:
        cap_res = {"available": False, "flag": False, "reason": "No capitalized software or contract-cost asset tagged."}

    # (e) AI Ecosystem Circularity, Non-Marketable Stakes & Unrecorded Purchase Obligations
    nme_t = t.get("nonmarketable_equity")
    nme_t1 = t1.get("nonmarketable_equity")
    inv_gains = t.get("investment_gains")
    po = t.get("purchase_obligations")
    rp_rev = t.get("related_party_rev")
    rpo = t.get("rpo")
    ta_t = t.get("total_assets")

    nme_pct_ta = _safe_div(nme_t, ta_t)
    nme_yoy = _safe_div(nme_t - nme_t1, nme_t1) if (nme_t is not None and nme_t1 and nme_t1 > 0) else None
    inv_gains_pct_pretax = _safe_div(inv_gains, pretax_t) if (inv_gains is not None and pretax_t and abs(pretax_t) > 1e-6) else None
    po_pct_rev = _safe_div(po, rev_t) if (po is not None and rev_t > 0) else None
    noa_t = latest_ref.get("noa")
    po_pct_noa = _safe_div(po, noa_t) if (po is not None and noa_t and noa_t > 0) else None
    rp_pct_rev = _safe_div(rp_rev, rev_t) if (rp_rev is not None and rev_t > 0) else None
    rpo_pct_rev = _safe_div(rpo, rev_t) if (rpo is not None and rev_t > 0) else None

    nme_flag = bool(nme_t and ((nme_pct_ta and nme_pct_ta > 0.05) or (nme_yoy and nme_yoy > 0.50 and nme_t > 100_000_000)))
    inv_gains_flag = bool(inv_gains is not None and pretax_t and pretax_t > 0 and ((inv_gains / pretax_t) > 0.08 or abs(inv_gains / pretax_t) > 0.15))
    po_flag = bool(po and ((po_pct_rev and po_pct_rev > 0.15) or po > 5_000_000_000))
    rp_flag = bool(rp_pct_rev and rp_pct_rev > 0.02)
    ai_available = any(x is not None for x in (nme_t, inv_gains, po, rp_rev, rpo))
    ai_res = {
        "available": ai_available,
        "nonmarketable_equity": nme_t,
        "nme_pct_assets": nme_pct_ta,
        "nme_yoy": nme_yoy,
        "nonmarketable_equity_flag": nme_flag,
        "investment_gains": inv_gains,
        "inv_gains_pct_pretax": inv_gains_pct_pretax,
        "investment_gains_flag": inv_gains_flag,
        "purchase_obligations": po,
        "po_pct_rev": po_pct_rev,
        "po_pct_noa": po_pct_noa,
        "purchase_obligations_flag": po_flag,
        "related_party_rev": rp_rev,
        "rp_pct_rev": rp_pct_rev,
        "related_party_rev_flag": rp_flag,
        "rpo": rpo,
        "rpo_pct_rev": rpo_pct_rev,
        "flag": bool(nme_flag or inv_gains_flag or po_flag or rp_flag),
    }
    if nme_flag:
        active_flags.append(
            f"Ecosystem / Strategic Stakes: Non-marketable equity = {_fmt_money(nme_t)} ({_fmt_pct(nme_pct_ta)} of Assets, YoY {_fmt_pct(nme_yoy)}) — inspect for customer/compute circularity."
        )
    if inv_gains_flag:
        active_flags.append(
            f"Non-Operating Equity Gain Boost: Investment gains = {_fmt_money(inv_gains)} ({_fmt_pct(inv_gains_pct_pretax)} of Pretax Income)."
        )
    if po_flag:
        active_flags.append(
            f"Off-Balance-Sheet Purchase Obligations: {_fmt_money(po)} ({_fmt_pct(po_pct_rev)} of Rev, {_fmt_pct(po_pct_noa)} of NOA)."
        )
    if rp_flag:
        active_flags.append(
            f"Material Related-Party Revenue: {_fmt_money(rp_rev)} ({_fmt_pct(rp_pct_rev)} of Rev)."
        )

    # (f) Q4 Hockey-Stick & Live 10-Q DSO Drift (prefer same-quarter YoY DSO to avoid seasonal false alarms)
    q4_avail = bool(q4_seasonality and q4_seasonality.get("available"))
    q4_flag = bool(q4_avail and q4_seasonality.get("hockey_stick_flag"))
    ann_dso = forensic.get("working_capital", {}).get("dso_latest") if forensic.get("available") else None
    ttm_dso = ttm.get("latest_q_dso") if (ttm and ttm.get("available")) else None
    prior_q_dso = ttm.get("prior_q_dso") if (ttm and ttm.get("available")) else None
    yoy_q_dso_delta = ttm.get("yoy_q_dso_delta") if (ttm and ttm.get("available")) else None
    if yoy_q_dso_delta is not None:
        ttm_dso_drift = yoy_q_dso_delta
        dso_cmp_basis = "vs_prior_yr_same_q"
        baseline_dso = prior_q_dso
    else:
        ttm_dso_drift = (ttm_dso - ann_dso) if (ttm_dso is not None and ann_dso is not None) else None
        dso_cmp_basis = "vs_fy_10k"
        baseline_dso = ann_dso
    ttm_dso_flag = bool(ttm_dso_drift is not None and ttm_dso_drift > 10.0)
    q4_res = {
        "available": q4_avail or (ttm_dso is not None),
        "q4_seasonality": q4_seasonality,
        "ttm_dso": ttm_dso,
        "prior_q_dso": prior_q_dso,
        "annual_dso": ann_dso,
        "ttm_dso_drift_days": ttm_dso_drift,
        "dso_comparison_basis": dso_cmp_basis,
        "flag": bool(q4_flag or ttm_dso_flag),
    }
    if q4_flag:
        active_flags.append(
            f"Q4 Hockey-Stick Shift: Implied Q4 Rev share jumped {q4_seasonality['q4_share_delta']:+.1%} "
            f"({q4_seasonality['prior_fy']['q4_share']:.1%} -> {q4_seasonality['latest_fy']['q4_share']:.1%})."
        )
    if ttm_dso_flag and baseline_dso is not None:
        cmp_lbl = f"YoY vs. same-quarter prior year ({baseline_dso:.1f}d)" if dso_cmp_basis == "vs_prior_yr_same_q" else f"above FY10-K DSO ({baseline_dso:.1f}d)"
        active_flags.append(
            f"Live 10-Q DSO Expansion: Latest-Q DSO ({ttm_dso:.1f}d) expanded {ttm_dso_drift:+.1f}d {cmp_lbl}."
        )

    # (g) SaaS / High-Growth Beneish & Dechow False-Positive Context Interpreter
    bm_comp = forensic.get("beneish", {}).get("components", {}) if forensic.get("available") else {}
    bm_flag = bool(forensic.get("available") and forensic.get("beneish", {}).get("flag"))
    f_score_val = dechow_res.get("f_score") if dechow_res.get("available") else None
    f_elevated = bool(f_score_val is not None and f_score_val > 1.0)
    dechow_comp = dechow_res.get("components", {}) if dechow_res.get("available") else {}
    rsst_acc = dechow_comp.get("rsst_acc")
    d_fin_ratio = dechow_comp.get("d_fin_ratio")
    sgi = bm_comp.get("SGI")
    dsri = bm_comp.get("DSRI")
    dso_delta = forensic.get("working_capital", {}).get("dso_delta") if forensic.get("available") else None
    sloan_acc = forensic.get("sloan_accruals_ratio") if forensic.get("available") else None
    soft_assets = dechow_comp.get("soft_assets")
    ocf_t = latest_ref.get("ocf")
    ni_t = latest_ref.get("net_income")
    fcf_after_sbc = latest_ref.get("fcf_after_sbc")
    def_rev_pct = _safe_div(latest_ref.get("deferred_revenue_total"), rev_t) if rev_t > 0 else None

    structural_drivers: list[str] = []
    if sgi is not None and sgi > 1.25 and (dsri is None or dsri <= 1.05):
        structural_drivers.append(f"Rapid organic sales expansion (SGI={sgi:.2f}) without receivables stretch (DSRI={dsri or 0:.2f})")
    if soft_assets is not None and soft_assets > 0.70 and ((ocf_t is not None and ni_t is not None and ocf_t >= ni_t) or (fcf_after_sbc is not None and fcf_after_sbc > 0)):
        structural_drivers.append(f"Asset-light balance sheet (SoftAssets={soft_assets:.1%}) paired with positive cash conversion / FCF after SBC")
    if d_fin_ratio is not None and rsst_acc is not None and rsst_acc > 0 and d_fin_ratio > 0.6 * rsst_acc:
        structural_drivers.append(f"Dechow RSST_acc ({rsst_acc:.3f}) is predominantly driven by short/long-term financial-investment (T-bill) parking (ΔFIN/AvgTA={d_fin_ratio:.3f}) rather than operating accrual inflation")
    if def_rev_pct is not None and def_rev_pct > 0.10 and sloan_acc is not None and sloan_acc <= 0.0:
        structural_drivers.append(f"Upfront ASC 606 deferred revenue ({def_rev_pct:.1%} of Rev) drives negative Sloan accruals ({sloan_acc:.1%})")
    gw_t = t.get("goodwill")
    gw_t1 = t1.get("goodwill")
    avg_ta_m = 0.5 * (ta_t + t1.get("total_assets")) if (ta_t and t1.get("total_assets")) else None
    if gw_t and gw_t1 is not None and avg_ta_m and avg_ta_m > 0:
        gw_diff = gw_t - gw_t1
        if (gw_diff / avg_ta_m > 0.15) or (ta_t and gw_t > 0.25 * ta_t and gw_t > 2.0 * max(1.0, gw_t1)):
            structural_drivers.append(
                f"Major M&A / purchase-accounting jump (Goodwill +{_fmt_money(gw_diff)}, {gw_diff / avg_ta_m:.1%} of Avg Assets) "
                "mechanically inflates NOA, SoftAssets, and Dechow RSST_acc"
            )

    confirmations: list[str] = []
    if dsri is not None and dsri > 1.15:
        confirmations.append(f"DSRI elevated ({dsri:.2f})")
    if dso_delta is not None and dso_delta > 10.0:
        confirmations.append(f"DSO expanded +{dso_delta:.1f}d")
    if sloan_acc is not None and sloan_acc > 0.05:
        confirmations.append(f"Positive Sloan accruals ({sloan_acc:+.1%})")
    if ocf_t is not None and ni_t is not None and ni_t > 0 and ocf_t < ni_t * 0.85:
        confirmations.append("Cash conversion shortfall (OCF < 0.85x NI)")
    if dep_res.get("flag") or bad_debt_res.get("flag") or cap_res.get("flag") or q4_res.get("flag"):
        confirmations.append("Corroborated by modern capitalization / reserve / DSO / D&A signals")

    if not bm_flag and not f_elevated:
        fp_verdict = "Not Elevated (M-Score <= -1.78 & F-Score <= 1.00)"
    elif confirmations:
        fp_verdict = "Elevated + Fundamental / Cash-Conversion Confirmation (Investigate)"
    elif structural_drivers:
        fp_verdict = "Likely Structural Asset-Light / Hypergrowth False Positive (No Cash-Conversion Red Flag)"
    else:
        fp_verdict = "Mixed Statistical Signal — Inspect 10-K Footnotes"

    fp_res = {
        "elevated_legacy_score": bool(bm_flag or f_elevated),
        "verdict": fp_verdict,
        "structural_drivers": structural_drivers,
        "confirmatory_red_flags": confirmations,
    }

    # (h) Workforce Overbuilding / Contraction Divergence & Equity-Only Cash-Burn Financing Check
    emp_t = t.get("employee_count")
    emp_t1 = t1.get("employee_count")
    emp_yoy = None
    emp_flag = False
    emp_overbuild_flag = False
    rev_per_emp_t = None
    rev_per_emp_t1 = None
    rev_per_emp_delta = None
    if emp_t is not None and emp_t1 is not None and emp_t1 >= 50:
        emp_yoy = (emp_t - emp_t1) / emp_t1
        rev_per_emp_t = _safe_div(rev_t, emp_t) if emp_t > 0 else None
        rev_per_emp_t1 = _safe_div(rev_t1, emp_t1) if emp_t1 > 0 else None
        if rev_per_emp_t is not None and rev_per_emp_t1 and rev_per_emp_t1 > 0:
            rev_per_emp_delta = (rev_per_emp_t - rev_per_emp_t1) / rev_per_emp_t1
        emp_flag = bool(emp_yoy <= -0.10 or (rev_g is not None and rev_g > 0.10 and emp_yoy <= -0.05))
        emp_overbuild_flag = bool(
            emp_yoy >= 0.15
            and (
                (rev_per_emp_delta is not None and rev_per_emp_delta < 0.0)
                or (rev_g is not None and (emp_yoy - rev_g) >= 0.10)
            )
        )
        if emp_flag:
            active_flags.append(
                f"Workforce Contraction Divergence: Headcount changed {emp_yoy:+.1%} ({emp_t1:,.0f} -> {emp_t:,.0f}) vs. Revenue {_fmt_pct(rev_g)}."
            )
        if emp_overbuild_flag:
            active_flags.append(
                f"Workforce Overbuilding Divergence: Headcount surged {emp_yoy:+.1%} ({emp_t1:,.0f} -> {emp_t:,.0f}) vs. Revenue {_fmt_pct(rev_g)} (Rev/Employee {_fmt_pct(rev_per_emp_delta)})."
            )

    eq_iss = t.get("equity_issuance") or 0.0
    debt_iss = t.get("debt_issuance") or 0.0
    fcf_cash_t = latest_ref.get("fcf_cash")
    equity_only_issuance_flag = bool(eq_iss > 5_000_000.0 and debt_iss == 0.0 and fcf_cash_t is not None and fcf_cash_t < 0.0)
    if equity_only_issuance_flag:
        active_flags.append(
            f"Equity-Only Cash-Burn Financing: Issued {_fmt_money(eq_iss)} common equity with $0 debt proceeds while FCF was negative ({_fmt_money(fcf_cash_t)})."
        )

    workforce_financing_res = {
        "available": bool(emp_yoy is not None or eq_iss > 0 or debt_iss > 0),
        "employee_count_latest": emp_t,
        "employee_count_prior": emp_t1,
        "employee_yoy": emp_yoy,
        "rev_per_employee_latest": rev_per_emp_t,
        "rev_per_employee_prior": rev_per_emp_t1,
        "rev_per_employee_delta": rev_per_emp_delta,
        "headcount_drop_flag": emp_flag,
        "overbuilding_divergence_flag": emp_overbuild_flag,
        "equity_issuance": eq_iss,
        "debt_issuance": debt_iss,
        "equity_only_issuance_flag": equity_only_issuance_flag,
        "flag": bool(emp_flag or emp_overbuild_flag or equity_only_issuance_flag),
    }

    return {
        "available": True,
        "depreciation_life_extension": dep_res,
        "bad_debt_reserve_dipping": bad_debt_res,
        "inventory_mix_skew": inv_res,
        "capitalization_creep": cap_res,
        "ai_circularity_and_commitments": ai_res,
        "q4_hockey_stick": q4_res,
        "statistical_false_positive_context": fp_res,
        "workforce_and_financing": workforce_financing_res,
        "active_modern_flags": active_flags,
    }


def compute_attention_insider_signal(
    form4_res: dict | None,
    alt_data_res: dict | None,
    quote: dict | None,
) -> dict:
    """Detect discretionary (non-10b5-1) Form 4 selling occurring alongside elevated retail/market attention."""
    if not form4_res or form4_res.get("skipped"):
        return {"available": False, "reason": "Form 4 insider scan skipped or unavailable."}

    disc_cnt = int(form4_res.get("discretionary_sells_count") or 0)
    disc_usd = float(form4_res.get("discretionary_sells_usd") or 0.0)
    disc_c_usd = float(form4_res.get("discretionary_c_suite_sells_usd") or 0.0)
    disc_flag = bool(form4_res.get("discretionary_selling_flag"))
    buys_usd = float(form4_res.get("open_market_buys_usd") or 0.0)

    sigs = (alt_data_res or {}).get("signals") or {}
    attention_drivers: list[str] = []

    wiki = sigs.get("wikipedia_attention") or {}
    if wiki.get("available"):
        w_mom = wiki.get("yoy_pct") if wiki.get("yoy_pct") is not None else wiki.get("qoq_pct")
        if w_mom is not None and w_mom >= 0.25:
            attention_drivers.append(f"Wikipedia Pageviews Surge ({w_mom:+.1%})")

    hn = sigs.get("hn_mindshare") or {}
    if hn.get("available"):
        h_mom = hn.get("yoy_pct") if hn.get("yoy_pct") is not None else hn.get("qoq_pct")
        if h_mom is not None and h_mom >= 0.30:
            attention_drivers.append(f"Developer Mindshare Surge ({h_mom:+.1%})")

    pct_hi = (quote or {}).get("pct_from_52w_high")
    six_m_vol = (quote or {}).get("six_month_vol")
    if pct_hi is not None and pct_hi >= -0.10 and six_m_vol is not None and six_m_vol >= 0.45:
        attention_drivers.append(f"Near 52w High ({pct_hi:+.1%}) w/ Elevated 6M Vol ({six_m_vol:.1%})")

    attention_elevated = bool(attention_drivers)
    attn_timed_flag = bool(disc_flag and attention_elevated and buys_usd == 0.0)
    score = (
        (1 if disc_cnt >= 2 else 0)
        + (1 if (disc_usd >= 5_000_000.0 or disc_c_usd >= 2_000_000.0) else 0)
        + (1 if attention_elevated else 0)
    )
    if attn_timed_flag:
        regime = "ATTENTION_TIMED_DISCRETIONARY_SELLING"
    elif disc_flag:
        regime = "DISCRETIONARY_SELLING"
    elif (form4_res.get("open_market_sells_count") or 0) > 0:
        regime = "PLANNED_OR_LOW_SELLING"
    else:
        regime = "NEUTRAL"

    note = f"{disc_cnt} non-10b5-1 sells ({_fmt_money(disc_usd)}, C-suite {_fmt_money(disc_c_usd)})"
    if attention_drivers:
        note += f" into {', '.join(attention_drivers)}"

    return {
        "available": True,
        "discretionary_sells_count": disc_cnt,
        "discretionary_sells_usd": disc_usd,
        "discretionary_c_suite_sells_usd": disc_c_usd,
        "discretionary_selling_flag": disc_flag,
        "attention_elevated": attention_elevated,
        "attention_drivers": attention_drivers,
        "attention_timed_selling_flag": attn_timed_flag,
        "score": score,
        "regime": regime,
        "note": note,
    }


def run_xray_analysis(
    ticker: str,
    peers_arg: str | None = None,
    price_override: float | None = None,
    required_return_eq: float = 0.09,
    required_return_ent: float = 0.08,
    gdp_growth: float = 0.04,
    risk_free_rate: float = 0.043,
    forward_ni: float | None = None,
    max_loss_bps: float = 100.0,
    use_ttm: bool = False,
    ads_ratio: float = 1.0,
    skip_quote: bool = False,
    skip_10k: bool = False,
    skip_form4: bool = False,
    skip_peers: bool = False,
    use_alt_data: bool = False,
    alt_data_all: bool = False,
    diff_10k: bool = False,
    proxy_audit: bool = False,
    as_of_date: str | None = None,
    transcript_path: str | None = None,
    option_pv_b: float | None = None,
    option_capex_b: float | None = None,
    option_years: float = 5.0,
    option_vol: float = 0.50,
    option_prob: float = 1.0,
    consensus_eps: float | None = None,
    short_interest_pct: float | None = None,
    borrow_fee_bps: float | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Execute complete Value Investing, Quantitative Diagnostics, Forensic, Proxy, and Public Alt-Data pipeline."""
    cik_info = resolve_entity(ticker, use_cache=use_cache, cache_dir=cache_dir)
    submissions = fetch_submissions(cik_info["cik10"], use_cache=use_cache, cache_dir=cache_dir, as_of_date=as_of_date)
    company_facts = fetch_company_facts(cik_info["cik10"], use_cache=use_cache, cache_dir=cache_dir)
    if as_of_date:
        submissions = filter_submissions_as_of(submissions, as_of_date)
        company_facts = filter_company_facts_as_of(company_facts, as_of_date)
    metadata = extract_company_metadata(submissions, cik_info)

    quote_err = None
    if price_override is not None:
        quote = {"symbol": metadata["ticker"], "currency": "USD", "price": float(price_override)}
    elif cik_info.get("resolved_via") == "direct_cik":
        quote_err = "Resolved directly by CIK without ticker quote; pass --price for valuation."
        quote = {"price": None, "currency": "USD"}
    elif skip_quote:
        quote_err = "Live quote skipped (--no-quote); SEC EDGAR fundamental & forensic mode only."
        quote = {"price": None, "currency": "USD"}
    else:
        try:
            quote = fetch_market_quote(
                metadata["ticker"], use_cache=use_cache, cache_dir=cache_dir, as_of_date=as_of_date
            )
        except Exception as exc:
            quote_err = str(exc)
            quote = {"price": None, "currency": "USD"}

    extracted = extract_annual_series(company_facts, max_years=8)
    annual = extracted["annual"]
    if not annual:
        raise ValueError(f"No annual XBRL statements found for {metadata['ticker']}.")

    resolved_shares, resolved_cur_warn = maybe_enrich_multiclass_shares(
        extracted,
        submissions,
        metadata,
        as_of_date=as_of_date,
        always_check_r1=bool(as_of_date is not None or not skip_peers or not skip_10k),
        use_cache=use_cache,
        cache_dir=cache_dir,
    )
    extracted["latest_shares"] = resolved_shares
    extracted["currency_warning"] = resolved_cur_warn

    pos_revs = [r["revenue"] for r in annual if r.get("revenue") and r["revenue"] > 0]
    hist_rev_cagr = (
        (pos_revs[-1] / pos_revs[0]) ** (1.0 / (len(pos_revs) - 1)) - 1.0
        if len(pos_revs) >= 2
        else None
    )

    ref_objs = reformulate_statements(
        annual,
        is_financial_sector=metadata["is_financial_sector"],
        required_return_ent=required_return_ent,
    )
    ref_dicts = [asdict(r) for r in ref_objs]
    valuation = compute_valuation_anchor(
        annual[-1],
        ref_objs[-1],
        extracted["latest_shares"],
        price=quote.get("price"),
        required_return_eq=required_return_eq,
        required_return_ent=required_return_ent,
        gdp_growth=gdp_growth,
        forward_ni=forward_ni,
        ttm_snapshot=extracted.get("ttm"),
        use_ttm=use_ttm,
        ads_ratio=ads_ratio,
        risk_free_rate=risk_free_rate,
        hist_rev_cagr=hist_rev_cagr,
        prior_rec=annual[-2] if len(annual) >= 2 else None,
        prior_ref=ref_objs[-2] if len(ref_objs) >= 2 else None,
        quote_splits=quote.get("splits_up_to_cutoff"),
        consensus_eps=consensus_eps,
    )
    forensic = compute_forensic_screen(
        annual,
        ref_objs,
        valuation,
        is_financial_sector=metadata["is_financial_sector"],
        sic_int=metadata.get("sic_int"),
    )
    sec_events = extract_sec_events(submissions, lookback_days=1095, as_of_date=as_of_date)
    quant = compute_quant_diagnostics(
        annual,
        ref_objs,
        valuation,
        quote,
        is_financial_sector=metadata["is_financial_sector"],
    )
    intangible_cap = compute_intangible_capital_adjustment(
        annual,
        ref_objs,
        valuation,
        is_financial_sector=metadata["is_financial_sector"],
    )
    xbrl_tag_count = sum(
        len(ns_dict) for ns_dict in (company_facts.get("facts") or {}).values() if isinstance(ns_dict, dict)
    )
    debt_wall = (
        {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."}
        if metadata["is_financial_sector"]
        else (extracted.get("debt_maturity_wall") or {"available": False})
    )

    base_res = {
        "as_of_date": as_of_date,
        "metadata": metadata,
        "quote": quote,
        "quote_error": quote_err,
        "currencies": extracted["currencies"],
        "currency_warning": extracted["currency_warning"],
        "is_foreign_20f": extracted.get("is_foreign_20f", False),
        "ttm": extracted.get("ttm"),
        "q4_seasonality": extracted.get("q4_seasonality"),
        "quarterly_trajectory": extracted.get("quarterly_trajectory"),
        "debt_maturity_wall": debt_wall,
        "reformulated": ref_dicts,
        "valuation": valuation,
        "intangible_capital": intangible_cap,
        "xbrl_tag_count": xbrl_tag_count,
        "forensic": forensic,
        "quant_diagnostics": quant,
        "sec_events": sec_events,
        "restatement_diffs": extracted["restatement_diffs"][:12],
    }

    sloan_acc = forensic.get("sloan_accruals_ratio") if forensic.get("available") else None
    q_s_res = compute_reserve_and_sustainability(annual, ref_dicts, sloan_accruals=sloan_acc)
    lattice_res = compute_scenario_lattice(
        annual,
        ref_dicts,
        valuation,
        required_return_eq=required_return_eq,
        required_return_ent=required_return_ent,
        gdp_growth=gdp_growth,
        ttm_snapshot=extracted.get("ttm"),
        use_ttm=use_ttm,
    )
    dechow_res = compute_dechow_f_score(annual, is_financial_sector=metadata["is_financial_sector"])
    prior_end = annual[-2]["period_end"] if len(annual) >= 2 else None
    locked_unit = extracted["currencies"][0] if extracted.get("currencies") else "USD"
    benford_res = compute_benford_analysis(company_facts, annual[-1]["period_end"], prior_end, locked_unit=locked_unit)

    mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
    audit_10k_res = fetch_and_audit_10k_and_events(
        metadata["cik_int"],
        sec_events,
        market_cap=mkt_cap,
        skip_10k=skip_10k,
        use_cache=use_cache,
        cache_dir=cache_dir,
        as_of_date=as_of_date,
    )
    cached_latest_clean_10k = (audit_10k_res.get("annual_filing_audit") or {}).pop("_latest_clean_text", None)
    cached_latest_raw_10k = (audit_10k_res.get("annual_filing_audit") or {}).pop("_latest_raw_html", None)
    cached_latest_acc = (audit_10k_res.get("annual_filing_audit") or {}).get("accession")
    if cached_latest_raw_10k and not skip_10k:
        segment_res = extract_segment_table(
            cached_latest_raw_10k,
            consolidated_revenue=annual[-1].get("revenue"),
        )
    else:
        segment_res = {"available": False, "reason": "Skipped (--skip-10k) or no 10-K/20-F HTML."}

    # Upgrade missing or geography-only segment disclosures using structured SEC FilingSummary.xml R*.htm schedules
    if not skip_10k and (diff_10k or not skip_peers) and (
        not segment_res.get("available") or segment_res.get("table_kind") == "GEOGRAPHIC_DISAGGREGATION"
    ):
        ann_list = sec_events.get("recent_annual_filings") or []
        if ann_list:
            try:
                r_reports = fetch_filing_summary_segment_reports(
                    metadata["cik_int"],
                    ann_list[0],
                    max_reports=3,
                    use_cache=use_cache,
                    cache_dir=cache_dir,
                )
                r_best: dict | None = None
                for rpt in r_reports:
                    cand_r = parse_sec_rfile_segment_table(
                        rpt["raw_html"],
                        short_name=rpt["short_name"],
                        consolidated_revenue=annual[-1].get("revenue"),
                    )
                    if cand_r.get("available"):
                        if cand_r.get("table_kind") == "REPORTABLE_SEGMENTS":
                            r_best = cand_r
                            break
                        if r_best is None:
                            r_best = cand_r
                if r_best is not None:
                    segment_res = r_best
            except Exception:
                pass

    if skip_form4:
        form4_res = {"filings_scanned": 0, "skipped": True}
    else:
        form4_res = fetch_recent_form4_transactions(
            submissions,
            metadata["cik_int"],
            max_filings=25,
            lookback_days=365,
            use_cache=use_cache,
            cache_dir=cache_dir,
            as_of_date=as_of_date,
        )

    if skip_peers:
        peer_res = {"available": False, "reason": "Skipped (--watchlist mode)."}
    else:
        peer_list = resolve_peers(metadata["ticker"], peers_arg)
        peer_res = run_peer_benchmarking(
            base_res,
            peer_list,
            required_return_eq=required_return_eq,
            skip_quote=skip_quote,
            as_of_date=as_of_date,
            use_cache=use_cache,
            cache_dir=cache_dir,
        )
    modern_res = compute_modern_earnings_management(
        annual,
        ref_dicts,
        forensic,
        dechow_res,
        q4_seasonality=extracted.get("q4_seasonality"),
        ttm=extracted.get("ttm"),
        is_financial_sector=metadata["is_financial_sector"],
    )
    alt_data_res = collect_public_alt_data(
        metadata,
        sec_events,
        quote,
        skip_external=(not use_alt_data) or bool(as_of_date),
        force_all=alt_data_all,
        skip_quote=skip_quote,
        use_cache=use_cache,
        cache_dir=cache_dir,
    )
    if as_of_date and use_alt_data:
        alt_data_res.setdefault("skipped_sources", []).append(
            {
                "name": "live_alt_data",
                "source": "External Alt-Data APIs",
                "reason": f"Disabled under --as-of {as_of_date} point-in-time mode to prevent future leakage.",
            }
        )
    sector_res = compute_sector_diagnostics(
        metadata,
        annual,
        ref_objs,
        valuation,
        ttm=extracted.get("ttm"),
        sec_events=sec_events,
        alt_data=alt_data_res,
        modern_em=modern_res,
    )
    real_opt_res = compute_real_options_analysis(
        valuation,
        annual,
        scenario_lattice=lattice_res,
        option_pv_b=option_pv_b,
        option_capex_b=option_capex_b,
        option_years=option_years,
        option_vol=option_vol,
        option_prob=option_prob,
    )

    attention_insider_res = compute_attention_insider_signal(form4_res, alt_data_res, quote)

    filing_diff_res: dict = {"available": False, "reason": "Skipped (--diff-10k not enabled)."}
    audit_report_sig: dict = {"available": False, "reason": "Skipped (--diff-10k not enabled)."}
    ex21_diff_res: dict = {"available": False, "reason": "Skipped (--diff-10k not enabled)."}
    disclosure_q_res: dict = {"available": False, "reason": "Skipped (--diff-10k not enabled)."}
    concentration_res: dict = {"available": False, "reason": "Skipped (--diff-10k not enabled)."}
    proxy_res: dict = {"available": False, "reason": "Skipped (--proxy-audit / --diff-10k not enabled)."}
    commentary_res: dict = {"available": False, "reason": "Skipped (--diff-10k not enabled)."}
    if diff_10k and not skip_10k:
        filings_2y = sec_events.get("recent_annual_filings") or []
        if len(filings_2y) >= 2 and filings_2y[0].get("primary_document") and filings_2y[1].get("primary_document"):
            try:
                if cached_latest_clean_10k and cached_latest_acc == filings_2y[0]["accession"]:
                    clean_new = cached_latest_clean_10k
                else:
                    raw_new = fetch_filing_text(
                        metadata["cik_int"],
                        filings_2y[0]["accession"],
                        filings_2y[0]["primary_document"],
                        use_cache=use_cache,
                        cache_dir=cache_dir,
                    )
                    clean_new = html_to_clean_text(raw_new)
                raw_old = fetch_filing_text(
                    metadata["cik_int"],
                    filings_2y[1]["accession"],
                    filings_2y[1]["primary_document"],
                    use_cache=use_cache,
                    cache_dir=cache_dir,
                )
                clean_old = html_to_clean_text(raw_old)
                filing_diff_res = compute_yoy_10k_diff(
                    clean_new,
                    clean_old,
                    latest_meta=filings_2y[0],
                    prior_meta=filings_2y[1],
                )
                audit_report_sig = analyze_audit_report_signals(clean_new, clean_old)
                disclosure_q_res = analyze_disclosure_quality_and_governance(
                    clean_new, clean_old, xbrl_tag_count=xbrl_tag_count
                )
                concentration_res = analyze_concentration_exposure(clean_new)
                ex21_new = fetch_exhibit_21(
                    metadata["cik_int"], filings_2y[0], use_cache=use_cache, cache_dir=cache_dir
                )
                ex21_old = fetch_exhibit_21(
                    metadata["cik_int"], filings_2y[1], use_cache=use_cache, cache_dir=cache_dir
                )
                ex21_diff_res = compare_exhibit_21(ex21_new, ex21_old)
            except Exception as exc:
                filing_diff_res = {"available": False, "reason": f"2-year 10-K diff failed: {exc}"}
        elif len(filings_2y) >= 1 and filings_2y[0].get("primary_document"):
            filing_diff_res = {"available": False, "reason": "Fewer than 2 annual 10-K/20-F filings in submissions."}
            try:
                if cached_latest_clean_10k and cached_latest_acc == filings_2y[0]["accession"]:
                    clean_new = cached_latest_clean_10k
                else:
                    raw_new = fetch_filing_text(
                        metadata["cik_int"],
                        filings_2y[0]["accession"],
                        filings_2y[0]["primary_document"],
                        use_cache=use_cache,
                        cache_dir=cache_dir,
                    )
                    clean_new = html_to_clean_text(raw_new)
                audit_report_sig = analyze_audit_report_signals(clean_new, None)
                disclosure_q_res = analyze_disclosure_quality_and_governance(
                    clean_new, None, xbrl_tag_count=xbrl_tag_count
                )
                concentration_res = analyze_concentration_exposure(clean_new)
                ex21_new = fetch_exhibit_21(
                    metadata["cik_int"], filings_2y[0], use_cache=use_cache, cache_dir=cache_dir
                )
                ex21_diff_res = compare_exhibit_21(ex21_new, None)
            except Exception:
                pass
        else:
            filing_diff_res = {"available": False, "reason": "Fewer than 2 annual 10-K/20-F filings in submissions."}

        e8ks = sec_events.get("recent_earnings_8ks") or []
        exhibits: list[dict] = []
        for idx_e, e8k in enumerate(e8ks[:3]):
            exhibits.extend(
                fetch_earnings_release_exhibits(
                    metadata["cik_int"],
                    e8k,
                    use_cache=use_cache,
                    cache_dir=cache_dir,
                    max_exhibits=2 if idx_e == 0 else 1,
                )
            )
        if not exhibits and sec_events.get("recent_foreign_6ks"):
            exhibits.extend(
                fetch_foreign_6k_earnings_exhibits(
                    metadata["cik_int"],
                    sec_events.get("recent_foreign_6ks") or [],
                    max_releases=3,
                    use_cache=use_cache,
                    cache_dir=cache_dir,
                )
            )
        core_snapshot = {
            "reformulated": ref_dicts,
            "forensic": forensic,
            "ttm": extracted.get("ttm"),
            "modern_inv_fg_yoy": (modern_res.get("inventory_mix_skew") or {}).get("finished_goods_yoy"),
        }
        try:
            commentary_res = analyze_management_commentary(exhibits, transcript_path, core_snapshot)
        except Exception as exc:
            commentary_res = {"available": False, "reason": f"Commentary analysis failed: {exc}"}
    elif transcript_path:
        core_snapshot = {
            "reformulated": ref_dicts,
            "forensic": forensic,
            "ttm": extracted.get("ttm"),
            "modern_inv_fg_yoy": (modern_res.get("inventory_mix_skew") or {}).get("finished_goods_yoy"),
        }
        try:
            commentary_res = analyze_management_commentary([], transcript_path, core_snapshot)
        except Exception as exc:
            commentary_res = {"available": False, "reason": f"Transcript analysis failed: {exc}"}

    if (diff_10k or proxy_audit) and not skip_10k:
        proxies = sec_events.get("recent_proxy_filings") or []
        if proxies and proxies[0].get("primary_document"):
            try:
                raw_proxy = fetch_filing_text(
                    metadata["cik_int"],
                    proxies[0]["accession"],
                    proxies[0]["primary_document"],
                    use_cache=use_cache,
                    cache_dir=cache_dir,
                )
                proxy_res = analyze_proxy_statement(raw_proxy, proxies[0], annual_records=annual)
                # Special-meeting proxies omit SCT & Say-on-Pay; enrich from prior annual DEF 14A if available
                if (
                    len(proxies) >= 2
                    and proxies[1].get("primary_document")
                    and not (proxy_res.get("sct_ceo_comp") or {}).get("available")
                ):
                    try:
                        raw_proxy_ann = fetch_filing_text(
                            metadata["cik_int"],
                            proxies[1]["accession"],
                            proxies[1]["primary_document"],
                            use_cache=use_cache,
                            cache_dir=cache_dir,
                        )
                        proxy_ann = analyze_proxy_statement(raw_proxy_ann, proxies[1], annual_records=annual)
                        if (proxy_ann.get("sct_ceo_comp") or {}).get("available"):
                            if proxy_res.get("available"):
                                proxy_res["sct_ceo_comp"] = proxy_ann["sct_ceo_comp"]
                                if proxy_res.get("say_on_pay_approval_pct") is None and proxy_ann.get("say_on_pay_approval_pct") is not None:
                                    proxy_res["say_on_pay_approval_pct"] = proxy_ann["say_on_pay_approval_pct"]
                                    proxy_res["say_on_pay_dissent_flag"] = proxy_ann["say_on_pay_dissent_flag"]
                                if proxy_res.get("ceo_pay_ratio") is None and proxy_ann.get("ceo_pay_ratio") is not None:
                                    proxy_res["ceo_pay_ratio"] = proxy_ann["ceo_pay_ratio"]
                                for gf in proxy_ann.get("governance_risk_flags") or []:
                                    if gf not in (proxy_res.get("governance_risk_flags") or []):
                                        proxy_res.setdefault("governance_risk_flags", []).append(gf)
                            else:
                                proxy_res = proxy_ann
                    except Exception:
                        pass
            except Exception as exc:
                proxy_res = {"available": False, "reason": f"DEF 14A proxy audit failed: {exc}"}
        else:
            proxy_res = {"available": False, "reason": "No DEF 14A proxy statement found in submissions window."}

    playbook = compute_short_risk_playbook(
        base_res,
        q_s_res,
        lattice_res,
        dechow_res,
        audit_10k_res,
        form4_res,
        peer_res,
        max_loss_bps=max_loss_bps,
        modern_res=modern_res,
        ads_ratio=ads_ratio,
        alt_data_res=alt_data_res,
        short_interest_pct=short_interest_pct,
        borrow_fee_bps=borrow_fee_bps,
    )

    return {
        "core": base_res,
        "pro": {
            "reserve_and_sustainability": q_s_res,
            "scenario_lattice": lattice_res,
            "sector_specialization": sector_res,
            "real_options": real_opt_res,
            "dechow_f_score": dechow_res,
            "benford_analysis": benford_res,
            "modern_earnings_management": modern_res,
            "filing_10k_audit": audit_10k_res,
            "segment_disaggregation": segment_res,
            "audit_report_signals": audit_report_sig,
            "exhibit_21_diff": ex21_diff_res,
            "disclosure_quality": disclosure_q_res,
            "concentration_exposure": concentration_res,
            "proxy_audit": proxy_res,
            "filing_diff": filing_diff_res,
            "management_commentary": commentary_res,
            "form4_insiders": form4_res,
            "attention_insider_signal": attention_insider_res,
            "alt_data": alt_data_res,
            "peer_benchmark": peer_res,
            "short_risk_playbook": playbook,
        },
    }


# ---------------------------------------------------------------------------
# Module 10: Multi-Ticker Watchlist Anomaly, Correlation & Risk-Parity Screener
# ---------------------------------------------------------------------------

def compute_correlation_matrix(
    return_series: dict[str, dict[str, float]],
    min_overlap: int = 20,
) -> dict:
    """Compute pairwise Pearson return correlations over overlapping trading dates."""
    tickers = list(return_series.keys())
    matrix: dict[str, dict[str, float | None]] = {t: {} for t in tickers}
    pair_corrs: list[float] = []
    high_corr_pairs: list[dict] = []

    for i, t1 in enumerate(tickers):
        matrix[t1][t1] = 1.0
        s1 = return_series[t1]
        for j in range(i + 1, len(tickers)):
            t2 = tickers[j]
            s2 = return_series[t2]
            common = sorted(set(s1.keys()) & set(s2.keys()))
            if len(common) < min_overlap:
                matrix[t1][t2] = None
                matrix[t2][t1] = None
                continue
            x = [s1[d] for d in common]
            y = [s2[d] for d in common]
            mx = sum(x) / len(x)
            my = sum(y) / len(y)
            num = sum((a - mx) * (b - my) for a, b in zip(x, y))
            den_x = math.sqrt(sum((a - mx) ** 2 for a in x))
            den_y = math.sqrt(sum((b - my) ** 2 for b in y))
            if den_x <= 1e-12 or den_y <= 1e-12:
                corr = None
            else:
                corr = max(-1.0, min(1.0, num / (den_x * den_y)))
            matrix[t1][t2] = corr
            matrix[t2][t1] = corr
            if corr is not None:
                pair_corrs.append(corr)
                if corr >= 0.65:
                    high_corr_pairs.append({"pair": [t1, t2], "corr": corr, "overlap_days": len(common)})

    high_corr_pairs.sort(key=lambda d: d["corr"], reverse=True)
    avg_corr = (sum(pair_corrs) / len(pair_corrs)) if pair_corrs else None
    return {
        "tickers": tickers,
        "matrix": matrix,
        "avg_pairwise_corr": avg_corr,
        "high_corr_pairs": high_corr_pairs,
    }


def compute_risk_parity_weights(vols: dict[str, float]) -> dict[str, float]:
    """Compute inverse-volatility risk-parity weights across tickers with valid positive vols."""
    valid = {k: v for k, v in vols.items() if v is not None and v > 1e-6}
    if not valid:
        return {}
    inv = {k: 1.0 / v for k, v in valid.items()}
    tot = sum(inv.values())
    return {k: round(val / tot, 4) for k, val in inv.items()}


def run_watchlist_screen(
    tickers: list[str],
    required_return_eq: float = 0.09,
    required_return_ent: float = 0.08,
    gdp_growth: float = 0.04,
    risk_free_rate: float = 0.043,
    max_loss_bps: float = 100.0,
    deep: bool = False,
    skip_quote: bool = False,
    sort_by: str = "priority",
    as_of_date: str | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Screen up to 50 tickers, rank by anomaly priority, and build correlation + risk-parity matrix."""
    clean_tickers: list[str] = []
    seen_t: set[str] = set()
    for raw in tickers:
        tok = raw.strip().upper()
        if tok and tok not in seen_t:
            seen_t.add(tok)
            clean_tickers.append(tok)
    clean_tickers = clean_tickers[:50]

    rows: list[dict] = []
    return_series: dict[str, dict[str, float]] = {}
    vols: dict[str, float] = {}

    for t in clean_tickers:
        try:
            payload = run_xray_analysis(
                ticker=t,
                required_return_eq=required_return_eq,
                required_return_ent=required_return_ent,
                gdp_growth=gdp_growth,
                risk_free_rate=risk_free_rate,
                max_loss_bps=max_loss_bps,
                skip_quote=skip_quote,
                skip_10k=not deep,
                skip_form4=not deep,
                skip_peers=True,
                use_alt_data=False,
                as_of_date=as_of_date,
                use_cache=use_cache,
                cache_dir=cache_dir,
            )
            core = payload["core"]
            pro = payload["pro"]
            m = core["metadata"]
            val = core["valuation"]
            for_sec = core["forensic"]
            q = core["quote"]
            qs = pro["reserve_and_sustainability"]
            dec = pro["dechow_f_score"]
            mod = pro["modern_earnings_management"]
            srp = pro["short_risk_playbook"]
            sec_ev = core["sec_events"]
            own = sec_ev.get("ownership_alt_events") or {}

            silent_revisions = len(core.get("restatement_diffs") or [])
            gov_alerts = (
                len(sec_ev.get("high_risk_events") or [])
                + (1 if own.get("form144_accel_flag") else 0)
                + (1 if (sec_ev.get("ipo_lockup") or {}).get("lockup_window_alert") else 0)
            )
            mod_cnt = len(mod.get("active_modern_flags") or []) if mod.get("available") else 0
            ben_flag = int(bool(for_sec.get("available") and for_sec["beneish"]["flag"]))
            div_cnt = len(for_sec.get("divergences") or []) if for_sec.get("available") else 0
            priority_score = mod_cnt * 2 + div_cnt + ben_flag * 2 + gov_alerts + min(3, silent_revisions) + (val.get("speculation_weight_pct") or 0.0)

            norm_t = m["ticker"]
            v6 = q.get("six_month_vol")
            if v6 and v6 > 0:
                vols[norm_t] = v6
            if not skip_quote:
                try:
                    rets = fetch_dated_log_returns(
                        norm_t, use_cache=use_cache, cache_dir=cache_dir, as_of_date=as_of_date
                    )
                    if rets:
                        return_series[norm_t] = rets
                except Exception:
                    pass

            quant_w = core.get("quant_diagnostics") or {}
            pio_w = (quant_w.get("piotroski_f_score") or {}).get("score")
            adtv_val = q.get("adtv_20d_usd")
            if adtv_val and adtv_val > 0:
                sigma_d = (v6 / math.sqrt(252.0)) if (v6 and v6 > 0) else 0.02
                est_10m_impact_bps = round(10000.0 * (0.0005 + 0.50 * sigma_d * math.sqrt(10_000_000.0 / adtv_val)), 1)
                impl_score = round(max(0.0, priority_score) / (1.0 + est_10m_impact_bps / 50.0), 3)
            else:
                est_10m_impact_bps = None
                impl_score = round(priority_score, 3)
            rows.append(
                {
                    "ticker": norm_t,
                    "name": m["name"],
                    "ent_p_e": val.get("enterprise_p_e") if val.get("available") else None,
                    "g_implied": val.get("g_implied") if val.get("available") else None,
                    "spec_pct": val.get("speculation_weight_pct") if val.get("available") else None,
                    "piotroski_f": pio_w,
                    "q_score": (qs.get("q_score_analysis") or {}).get("q_score_delta") if qs.get("available") else None,
                    "s_score": (qs.get("s_score_analysis") or {}).get("s_score_numeric") if qs.get("available") else None,
                    "m_score": (for_sec.get("beneish") or {}).get("m_score") if for_sec.get("available") else None,
                    "f_score": dec.get("f_score") if dec.get("available") else None,
                    "modern_flags": mod_cnt,
                    "silent_restatements": silent_revisions,
                    "gov_144_alerts": gov_alerts,
                    "six_month_vol": v6,
                    "adtv_20d_usd": adtv_val,
                    "est_10m_impact_bps": est_10m_impact_bps,
                    "max_short_nav": (srp.get("volatility_sizing") or {}).get("max_position_size_nav"),
                    "mob_regime": srp.get("crowd_mob_regime"),
                    "priority_score": round(priority_score, 3),
                    "implementable_score": impl_score,
                }
            )
        except Exception as exc:
            rows.append({"ticker": t, "error": str(exc), "priority_score": -1.0, "implementable_score": -1.0})

    rp_weights = compute_risk_parity_weights(vols)
    for r in rows:
        if "error" not in r:
            r["risk_parity_wt"] = rp_weights.get(r["ticker"])

    sort_key = "implementable_score" if sort_by == "implementable" else "priority_score"
    rows.sort(key=lambda r: r.get(sort_key, -1.0), reverse=True)
    corr_res = compute_correlation_matrix(return_series) if len(return_series) >= 2 else None

    return {
        "tickers_requested": clean_tickers,
        "deep_mode": deep,
        "sort_by": sort_by,
        "rows": rows,
        "risk_parity_weights": rp_weights,
        "correlation": corr_res,
    }


def format_watchlist_markdown(wl: dict) -> str:
    """Render ranked multi-ticker Watchlist Anomaly, Risk-Parity, and Correlation Matrix Markdown report."""
    lines: list[str] = []
    lines.append("# EDGAR X-Ray Multi-Ticker Watchlist & Correlation Screen")
    lines.append(
        f"- **Tickers Audited**: `{len(wl['rows'])}` | **Sort Basis**: `{wl.get('sort_by', 'priority')}` | **Deep Filing Mode (`10-K/Form 4`)**: `{'On' if wl['deep_mode'] else 'Off (fast XBRL/Quote screen)'}`"
    )
    lines.append("\n## 1. Ranked Anomaly & Risk Scorecard")
    lines.append(
        "| Rank | Ticker | Ent P/E | `g_imp` | Spec% | P-F | Q-Score | S-Score | M-Score | F-Score | ModFlags | Restatements | Gov/144 | 6M Vol | 20d ADTV | $10M Imp(bps) | ImplScore | MaxShort% | RP Wt% | Mob Regime |"
    )
    lines.append(
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |"
    )
    for idx, r in enumerate(wl["rows"], start=1):
        if "error" in r:
            lines.append(f"| {idx} | {r['ticker']} | Error: {r['error']} | | | | | | | | | | | | | | | | | |")
            continue
        pf_str = f"{r['piotroski_f']}/9" if r.get("piotroski_f") is not None else "N/A"
        lines.append(
            f"| {idx} | **{r['ticker']}** | {_fmt_mult(r['ent_p_e'])} | {_fmt_pct(r['g_implied'])} | {_fmt_pct(r['spec_pct'])} | {pf_str} | "
            f"{_fmt_pct(r['q_score'], 2)} | {_fmt_num(r['s_score'])} | {_fmt_num(r['m_score'])} | {_fmt_num(r['f_score'])} | "
            f"{r['modern_flags']} | {r['silent_restatements']} | {r['gov_144_alerts']} | {_fmt_pct(r['six_month_vol'])} | "
            f"{_fmt_money(r['adtv_20d_usd'])} | {_fmt_num(r.get('est_10m_impact_bps'), 1)} | {_fmt_num(r.get('implementable_score'), 2)} | {_fmt_pct(r['max_short_nav'])} | {_fmt_pct(r['risk_parity_wt'])} | `{r['mob_regime']}` |"
        )

    corr = wl.get("correlation")
    if corr:
        tks = corr["tickers"]
        lines.append("\n## 2. 6-Month Daily Return Correlation Matrix (Squeeze-Cluster Control)")
        lines.append(f"- **Average Pairwise Correlation**: `{_fmt_num(corr.get('avg_pairwise_corr'), 3)}`")
        lines.append("| Ticker | " + " | ".join(tks) + " |")
        lines.append("| :--- | " + " | ".join(["---:"] * len(tks)) + " |")
        for t1 in tks:
            cells = []
            for t2 in tks:
                v = corr["matrix"][t1].get(t2)
                cells.append(f"{v:.2f}" if v is not None else "N/A")
            lines.append(f"| **{t1}** | " + " | ".join(cells) + " |")
        if corr["high_corr_pairs"]:
            lines.append("\n- **Correlated Factor / Squeeze Exposure Alerts (`rho >= 0.65`)**:")
            for p in corr["high_corr_pairs"]:
                lines.append(
                    f"  - `{p['pair'][0]} / {p['pair'][1]}`: `r = {p['corr']:.3f}` ({p['overlap_days']} trading days) — treat combined positions as one shared factor bucket."
                )
        else:
            lines.append("- No pairwise 6M return correlation >= `0.65` detected across basket.")

    lines.append(
        "\n> *Analytical Notice: Outputs summarize deterministic SEC EDGAR XBRL signals, market quote risk metrics, and filing alerts — not personalized investment advice or allegations of misconduct.*"
    )
    return "\n".join(lines)


def format_xray_markdown(payload: dict) -> str:
    """Render unified EDGAR X-Ray Value, Quantitative Diagnostics, Forensic, and Alt-Data Markdown report."""
    core = payload["core"]
    pro = payload["pro"]
    m = core["metadata"]
    q = core["quote"]
    val = core["valuation"]
    for_sec = core["forensic"]
    quant = core.get("quant_diagnostics") or {}
    ttm = core.get("ttm") or {}
    q4s = core.get("q4_seasonality") or {}
    qs = pro["reserve_and_sustainability"]
    lat = pro["scenario_lattice"]
    dec = pro["dechow_f_score"]
    ben = pro["benford_analysis"]
    mod = pro.get("modern_earnings_management") or {}
    a10k = pro["filing_10k_audit"]
    f4 = pro["form4_insiders"]
    alt = pro.get("alt_data") or {}
    peer = pro["peer_benchmark"]
    srp = pro["short_risk_playbook"]

    lines: list[str] = []
    lines.append(f"# EDGAR X-Ray Equity Diligence Report: {m['name']} ({m['ticker']})")
    as_of_hdr = f" | **As-Of (Point-in-Time)**: `{core['as_of_date']}`" if core.get("as_of_date") else ""
    lines.append(
        f"- **CIK**: `{m['cik10']}` | **SIC**: `{m['sic'] or 'N/A'}` ({m['sic_description'] or 'N/A'}){as_of_hdr}"
    )
    if core.get("currency_warning"):
        lines.append(f"> **CURRENCY / ADR WARNING**: {core['currency_warning']}")
    if m.get("is_financial_sector"):
        lines.append(
            "> **GUARDRAIL (Financial Sector SIC 6000-6999)**: Operating/financing separation, Beneish M-Score, and Dechow F-Score are excluded for banks/insurers."
        )
    if val.get("available"):
        adtv_str = _fmt_money(q.get("adtv_20d_usd"))
        lines.append(
            f"- **Market & Liquidity**: `{_fmt_ps(val['price'])}` ({_fmt_pct(q.get('pct_from_52w_high'))} from 52w high `${q.get('fifty_two_week_high') or 0:,.2f}`) | MktCap `{_fmt_money(val['market_cap'])}` | 20d ADTV `{adtv_str}` | **Quadrant**: {val['quadrant']}"
        )
        ent_str = (
            f" | `Ent P/B {_fmt_mult(val.get('enterprise_p_b'))}`, `Ent P/E {_fmt_mult(val.get('enterprise_p_e'))}`"
            if (val.get("enterprise_p_b") is not None or val.get("enterprise_p_e") is not None)
            else ""
        )
        lines.append(
            f"- **Valuation Multiples**: `P/B {_fmt_mult(val['p_b'])}` | `P/E {_fmt_mult(val['p_e'])}` (`E/P {_fmt_pct(val['e_p'], 2)}`){ent_str}"
        )
        if val.get("leverage_pe_note"):
            lines.append(f"  - *Leverage Effect on P/E*: {val['leverage_pe_note']}")
        vng_note = " (trailing E_1 <= 0; >100% of market cap rides on turnaround)" if val["v_no_growth"] <= 0 else ""
        vrisky_str = (
            f" | **`V_risky` (`r_f={val['risk_free_rate']:.2%}`)**: `{_fmt_ps_sh(val['v_risky_growth_per_share'])}`"
            if val.get("v_risky_growth_per_share") is not None
            else ""
        )
        unlev_str = (
            f" | **Unlevered Anchor**: `{_fmt_ps_sh(val['v_no_growth_unlevered_per_share'])}`"
            if val.get("v_no_growth_unlevered_per_share") is not None
            else ""
        )
        lines.append(
            f"- **No-Growth Anchor**: `{_fmt_ps_sh(val['v_no_growth_per_share'])}` (`Spec Wt = {_fmt_pct(val['speculation_weight_pct'])}`){vng_note}{unlev_str}{vrisky_str} | **Implied `g`**: `{_fmt_pct(val.get('g_implied'), 2)}` | **No-Growth Return `r_E(0%)`**: `{_fmt_pct(val['no_growth_return_r0'], 2)}`"
        )
        aeg = val.get("aeg_analysis") or {}
        if aeg.get("available"):
            trap_str = " **[LOW-HURDLE EARNINGS GROWTH TRAP: AEG < 0]**" if aeg.get("aeg_below_hurdle_trap") else ""
            lines.append(
                f"- **Abnormal Earnings Growth (`AEG`)**: `Normal P/E = {_fmt_mult(aeg.get('normal_pe'), 1)}` | `Cum-Div Earnings Growth = {_fmt_pct(aeg.get('cum_div_earnings_growth'))}` | `AEG = {_fmt_money(aeg.get('aeg_latest'))}`{trap_str}"
            )
        if val.get("below_bond_floor_flag"):
            lines.append(
                f"- **Bond-Floor Alert**: No-growth enterprise yield `{_fmt_pct(val.get('no_growth_enterprise_return'), 2)}` < benchmark credit floor `{_fmt_pct(val.get('bond_floor_rate'), 2)}`."
            )
        fade = val.get("competitive_fade")
        if fade:
            if fade.get("capped"):
                lines.append(f"- **Competitive Fade Weight (`w`)**: `w >= {fade['w']:.3f}` from `{fade['g_start']:.1%}` — {fade['note']}")
            else:
                lines.append(f"- **Competitive Fade Weight (`w`)**: **`w = {fade['w']:.3f}`** (Half-Life ~`{fade['half_life_years']:.1f}` yrs from `{fade['g_start']:.1%}` toward `{val['gdp_growth_anchor']:.1%}` GDP)")
        if val.get("core_normalized"):
            cn = val["core_normalized"]
            lines.append(
                f"- **Core-Normalized Anchor ({cn['reason']})**: `Core Norm. NI = {_fmt_money(cn['core_normalized_ni'])}` -> **`P/E_norm = {_fmt_mult(cn['p_e_normalized'])}`**, `V_no_growth_norm = {_fmt_ps_sh(cn['v_no_growth_per_share_normalized'])}`, `g_implied_norm = {_fmt_pct(cn['g_implied_normalized'], 2)}`"
            )
        cons = val.get("street_consensus") or {}
        if cons.get("available"):
            lines.append(
                f"- **Street Consensus Comparison (`${cons['consensus_eps']:,.2f}/sh`)**: `Consensus Fwd NI = {_fmt_money(cons['consensus_forward_ni'])}` (`{_fmt_pct(cons.get('consensus_vs_audited_ni_pct'))}` vs E_1) | `Consensus P/E = {_fmt_mult(cons.get('consensus_pe'))}` | `Consensus g_implied = {_fmt_pct(cons.get('consensus_g_implied'), 2)}`"
            )
    elif core.get("quote_error"):
        lines.append(f"> **QUOTE NOTICE**: {core['quote_error']}")
    if ttm.get("available"):
        lines.append(
            f"- **Live 10-Q TTM Freshness (`thru {ttm['latest_q_end']}`)**: TTM Rev = `{_fmt_money(ttm['ttm_revenue'])}` (Latest-Q YoY `{_fmt_pct(ttm.get('latest_q_yoy_rev_growth'))}`) | TTM OI = `{_fmt_money(ttm['ttm_operating_income'])}` | TTM NI = `{_fmt_money(ttm['ttm_net_income'])}` | TTM FCF-after-SBC = `{_fmt_money(ttm['ttm_fcf_after_sbc'])}` | Latest-Q DSO = `{_fmt_days(ttm.get('latest_q_dso'), 1)}`"
        )

    # 1. Historical Reformulated Table (compact last 5Y with ReOI)
    lines.append("\n## 1. Historical Operating Reformulation (Last 5 FYs)")
    lines.append("| FY | Revenue | OI (After-Tax) | GAAP NI | Unus. Gap | CSE | NFO | NOA | ReOI | RNOA | OPM | ATO | FCF - CapEx | FCF After SBC |")
    lines.append("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in core["reformulated"][-5:]:
        lines.append(
            f"| FY{r['fiscal_year']} | {_fmt_money(r['revenue'])} | {_fmt_money(r['oi'])} | {_fmt_money(r['net_income'])} | {_fmt_money(r['unusual_items_gap'])} | {_fmt_money(r['cse'])} | {_fmt_money(r['nfo'])} | {_fmt_money(r['noa'])} | {_fmt_money(r.get('reoi'))} | {_fmt_pct(r['rnoa'])} | {_fmt_pct(r['opm'])} | {_fmt_mult(r['ato'])} | {_fmt_money(r['fcf_cash'])} | {_fmt_money(r['fcf_after_sbc'])} |"
        )
    latest_ref_x = core["reformulated"][-1]
    extra_id_parts: list[str] = [
        f"BS `NOA-(CSE+NFO) = ${latest_ref_x['identity_bs_error']:.2f}`",
        f"IS `OI-NFE-NI = ${latest_ref_x['identity_is_error']:.2f}`",
    ]
    if latest_ref_x.get("ollev") is not None:
        extra_id_parts.append(f"`OLLEV = {_fmt_mult(latest_ref_x['ollev'])}`")
    if latest_ref_x.get("float_value_created"):
        extra_id_parts.append(f"Neg-NOA Float Value = `{_fmt_money(latest_ref_x['float_value_created'])}` (`{latest_ref_x['noa_float_class']}`)")
    if latest_ref_x.get("fcf_regime"):
        extra_id_parts.append(f"FCF Regime: `{latest_ref_x['fcf_regime']}`")
    lines.append(f"- **Identity & Cash Classification Audit**: {' | '.join(extra_id_parts)}")
    ic = core.get("intangible_capital") or {}
    if ic.get("available"):
        ps_part = f" (`{_fmt_ps_sh(ic['b_int_per_share'])}`)" if ic.get("b_int_per_share") is not None else ""
        pb_part = f" | `P/B_int = {_fmt_mult(ic.get('p_b_int'))}`" if ic.get("p_b_int") is not None else ""
        dist_tag = " **[GAAP BOOK DISTORTION]**" if ic.get("gaap_book_distortion_flag") else ""
        lines.append(
            f"- **Off-Balance Intangible Capital (`K_know + K_org`)**: Total `{_fmt_money(ic['total_intangible_capital'])}` (`Knowledge = {_fmt_money(ic['knowledge_capital'])}`, `Org = {_fmt_money(ic['organization_capital'])}`) | **`B_int = {_fmt_money(ic.get('b_int'))}`**{ps_part}{pb_part} | `Intang% = {_fmt_pct(ic.get('intangible_share_of_adj_book'))}` | `RNOA_int = {_fmt_pct(ic.get('rnoa_int'))}`{dist_tag}"
        )

    # 2. Institutional Quantitative Diagnostics
    if quant.get("available"):
        lines.append("\n## 2. Institutional Quantitative Diagnostics")
        dp = quant.get("dupont_5_factor") or {}
        if dp.get("available"):
            lines.append(
                f"- **5-Factor DuPont**: Tax Burden `{_fmt_mult(dp['tax_burden'])}` x Int Burden `{_fmt_mult(dp['interest_burden'])}` x EBIT Margin `{_fmt_pct(dp['ebit_margin'])}` x Asset Turn `{_fmt_mult(dp['asset_turnover'])}` x Leverage `{_fmt_mult(dp['financial_leverage'])}` = **ROE `{_fmt_pct(dp['roe_product'])}`**"
            )
        ccc = quant.get("cash_conversion_cycle") or {}
        liq_r = quant.get("liquidity_ratios") or {}
        lev_o = quant.get("operating_financial_leverage") or {}
        pio = quant.get("piotroski_f_score") or {}
        cre = quant.get("credit_and_refinancing") or {}
        sy = quant.get("shareholder_yield_and_justified") or {}
        lines.append(
            f"- **Cash Conversion & Liquidity**: `Current = {_fmt_mult(liq_r.get('current_ratio'))}`, `Quick = {_fmt_mult(liq_r.get('quick_ratio'))}`, `Cash = {_fmt_mult(liq_r.get('cash_ratio'))}` | `DPO = {_fmt_days(ccc.get('dpo_days'), 1)}` (`Δ {_fmt_days(ccc.get('dpo_delta_days'), 1)}`) | `CCC = {_fmt_days(ccc.get('ccc_days'), 1)}` | `EBIT/Int = {_fmt_mult(ccc.get('interest_coverage'))}` | `OCF/NI = {_fmt_mult(ccc.get('ocf_to_ni'))}`"
        )
        if pio.get("available"):
            lines.append(
                f"- **Piotroski F-Score & Operating Leverage**: **`F-Score = {pio['score']} / 9`** (**{pio['tier']}**) | `DOL = {_fmt_mult(lev_o.get('dol'))}`, `DFL = {_fmt_mult(lev_o.get('dfl'))}`, `DTL = {_fmt_mult(lev_o.get('dtl'))}`"
            )
        if cre.get("capex_to_da") is not None or cre.get("implied_pretax_debt_rate") is not None:
            refi_str = (
                f" | `Embedded Debt Rate = {_fmt_pct(cre.get('implied_pretax_debt_rate'), 2)}` vs `Refi Bench {_fmt_pct(cre.get('refi_benchmark_rate'), 2)}` (Est. Roll Hit `{_fmt_money(cre.get('refi_annual_pretax_hit_usd'))}`)"
                if cre.get("implied_pretax_debt_rate") is not None
                else ""
            )
            lines.append(
                f"- **Credit & Reinvestment Cadence**: `CapEx/D&A = {_fmt_mult(cre.get('capex_to_da'))}` | `OCF/Debt = {_fmt_mult(cre.get('ocf_to_debt'))}`{refi_str}"
            )
        if sy.get("available"):
            lines.append(
                f"- **Shareholder Yield & Justified P/B**: `Gross Payout Yield = {_fmt_pct(sy.get('gross_payout_yield'))}` | **`Net Shareholder Yield = {_fmt_pct(sy.get('net_shareholder_yield'))}`** (after equity/option issuance) | `Justified P/B (GDP) = {_fmt_mult(sy.get('justified_pb_gdp'))}`"
            )
        da = quant.get("dual_accruals") or {}
        sg = quant.get("sustainable_growth") or {}
        ds = quant.get("dirty_surplus") or {}
        ip = quant.get("intangibles_and_pension") or {}
        lq = quant.get("liquidity_and_erp") or {}
        lines.append(
            f"- **Dual Accruals & SGR**: `BS Accruals = {_fmt_pct(da.get('bs_accruals_ratio'))}` vs `CF Accruals = {_fmt_pct(da.get('cf_accruals_ratio'))}` | `SGR = {_fmt_pct(sg.get('sgr'))}` vs `Sales Growth = {_fmt_pct(sg.get('latest_rev_growth'))}`"
        )
        lines.append(
            f"- **OCI Bleed & Intangibles**: `Dirty-Surplus (CI - NI) = {_fmt_money(ds.get('dirty_surplus_gap'))}` | `AOCI = {_fmt_money(ds.get('aoci'))}` | `GW+Intang / Eq = {_fmt_pct(ip.get('gw_intang_to_eq'))}` (ASC 350 Risk: `{'YES' if ip.get('asc350_impairment_risk') else 'No'}`)"
        )
        if lq.get("adtv_20d_usd") is not None or lq.get("implied_erp_spread") is not None or lq.get("max_drawdown_6m") is not None:
            days_str = f"{lq['days_to_liquidate_10m']:.1f}d" if lq.get("days_to_liquidate_10m") is not None else "N/A"
            tail_str = (
                f" | `6M MaxDD = {_fmt_pct(lq.get('max_drawdown_6m'))}`, `Downside Vol = {_fmt_pct(lq.get('downside_vol_ann'))}`, `Skew = {_fmt_num(lq.get('daily_skewness'))}`, `95% Daily CVaR = {_fmt_pct(lq.get('hist_cvar_95_daily'), 2)}`"
                if lq.get("max_drawdown_6m") is not None
                else ""
            )
            lines.append(
                f"- **Liquidity, Tail Risk & ERP**: `20d ADTV = {_fmt_money(lq.get('adtv_20d_usd'))}` (`{lq.get('liquidity_tier') or 'N/A'}`, `10% Vol Exit $10M = {days_str}`) | `Implied ERP (E/P - r_f) = {_fmt_pct(lq.get('implied_erp_spread'), 2)}`{tail_str}"
            )
        for df in quant.get("diagnostic_flags", []):
            lines.append(f"  - **Diagnostic Alert**: {df}")

    dmw = core.get("debt_maturity_wall") or {}
    if dmw.get("available"):
        wall_tag = " **[NEAR-TERM REFINANCING WALL]**" if dmw.get("maturity_wall_flag") else ""
        cov_s = f"{dmw['near_term_cash_coverage']:.2f}x" if dmw.get("near_term_cash_coverage") is not None else "N/A"
        lines.append(
            f"- **5Y Debt Maturity Wall (`{dmw.get('as_of_period_end')}`)**: Due <=12M `{_fmt_money(dmw.get('due_12m'))}` | Due <=24M `{_fmt_money(dmw.get('due_24m'))}` (`{_fmt_pct(dmw.get('pct_due_24m'))}` of `{_fmt_money(dmw.get('total_scheduled'))}` sched.) | Liquid Cash Coverage = `{cov_s}`{wall_tag}"
        )

    qtraj = core.get("quarterly_trajectory") or {}
    if qtraj.get("available") and qtraj.get("quarters"):
        lines.append("\n### Quarterly Inflection Trajectory (Standalone Quarters w/ Derived Q4)")
        lines.append("| Period End | Rev | Rev YoY | GM% | GM YoY | DSO (d) | DefRev YoY |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
        for qr in qtraj["quarters"][-6:]:
            q_lbl = f"{qr['period_end']}{'*' if qr.get('is_derived_q4') else ''}"
            gm_d = f"{qr['gm_yoy_bps']:+.0f}bps" if qr.get("gm_yoy_bps") is not None else "N/A"
            lines.append(
                f"| {q_lbl} | {_fmt_money(qr.get('revenue'))} | {_fmt_pct(qr.get('rev_yoy'))} | {_fmt_pct(qr.get('gm'))} | {gm_d} | {_fmt_num(qr.get('dso_days'), 1)} | {_fmt_pct(qr.get('def_rev_yoy'))} |"
            )
        for qfl in qtraj.get("inflection_flags", []):
            lines.append(f"- **Quarterly Inflection Alert**: {qfl}")

    seg_dis = pro.get("segment_disaggregation") or {}
    if seg_dis.get("available") and seg_dis.get("segments"):
        lines.append(
            f"\n### ASC 280 Business Segment / Product Disaggregation (`{seg_dis.get('table_kind')}`, FY{seg_dis.get('latest_year')} vs FY{seg_dis.get('prior_year')})"
        )
        lines.append("| Segment / Category | Latest Rev | Prior Rev | YoY Growth | Mix Share |")
        lines.append("| :--- | ---: | ---: | ---: | ---: |")
        for sr in seg_dis["segments"][:6]:
            lines.append(
                f"| {sr['name']} | {_fmt_money(sr.get('latest_rev'))} | {_fmt_money(sr.get('prior_rev'))} | {_fmt_pct(sr.get('yoy_growth'))} | {_fmt_pct(sr.get('rev_share_pct'))} |"
            )
        for sfl in seg_dis.get("segment_flags", []):
            lines.append(f"- **Segment Alert**: {sfl}")

    sec_sp = pro.get("sector_specialization") or {}
    if sec_sp.get("available"):
        lines.append(f"\n### Vertical Sector Lens: `{sec_sp['sector_code']}` ({sec_sp['sector_label']})")
        lines.append(f"- **Primary Lens**: {sec_sp['valuation_lens']}")
        sm = sec_sp.get("metrics") or {}
        sc = sec_sp["sector_code"]
        if sc == "SAAS_CYBER":
            lines.append(
                f"- **Metrics (`{sm.get('basis')}`)**: Rev Growth `{_fmt_pct(sm.get('rev_growth'))}` | FCF Margin `{_fmt_pct(sm.get('fcf_margin'))}` | Post-SBC FCF Margin `{_fmt_pct(sm.get('fcf_after_sbc_margin'))}` | **Headline Rule-of-40 `{_fmt_num(sm.get('rule_of_40_fcf'), 1)}` vs True Post-SBC Rule-of-40 `{_fmt_num(sm.get('true_rule_of_40_post_sbc'), 1)}`**"
            )
            lines.append(
                f"- **Software Valuation & Backlog**: `SBC/Rev = {_fmt_pct(sm.get('sbc_pct_rev'))}` | `P/FCF = {_fmt_mult(sm.get('p_fcf'), 1)}` | **`P/(FCF-SBC) = {_fmt_mult(sm.get('p_fcf_after_sbc'), 1)}`** | `Magic Number = {_fmt_mult(sm.get('magic_number'), 2)}` | `GAAP-FCF Gap = {_fmt_money(sm.get('gaap_vs_fcf_gap'))}` | `DefRev Growth = {_fmt_pct(sm.get('def_rev_growth'))}`"
            )
        elif sc == "SEMI_AI_HARDWARE":
            bps_str = f"{sm['gross_margin_vs_median_bps']:+.0f} bps" if sm.get("gross_margin_vs_median_bps") is not None else "N/A"
            lines.append(
                f"- **Cycle & Supply Chain**: Gross Margin `{_fmt_pct(sm.get('gross_margin_latest'))}` (5Y Median `{_fmt_pct(sm.get('gross_margin_5y_median'))}`, `{bps_str}`) | Inv/Rev `{_fmt_pct(sm.get('inv_pct_rev'))}` (`DSI = {_fmt_days(sm.get('dsi_latest'), 1)}`) | FG-vs-Raw Skew `{_fmt_pct(sm.get('fg_minus_raw_skew'))}` | Purchase Oblig/Rev `{_fmt_pct(sm.get('purchase_obligations_pct_rev'))}` | Non-Mkt Eq/Assets `{_fmt_pct(sm.get('nonmarketable_equity_pct_assets'))}`"
            )
        elif sc == "BANK_FINANCIAL":
            lines.append(
                f"- **Bank Balance Sheet & Capital**: `TCE = {_fmt_money(sm.get('tangible_common_equity'))}` | **`P/TBV = {_fmt_mult(sm.get('p_tbv'))}`** (`P/B = {_fmt_mult(sm.get('p_b'))}`) | **`ROTCE = {_fmt_pct(sm.get('rotce'))}`** (`ROE = {_fmt_pct(sm.get('roe'))}`) | `AOCI/TCE = {_fmt_pct(sm.get('aoci_pct_tce'))}` | `NIM Proxy = {_fmt_pct(sm.get('nim_proxy'), 2)}` | `Credit Prov/NII = {_fmt_pct(sm.get('credit_provision_pct_nii'))}` | `Loans/Deposits = {_fmt_pct(sm.get('loans_to_deposits'))}`"
            )
        elif sc == "REIT":
            lines.append(
                f"- **REIT Cash Flows & Payout**: `FFO = {_fmt_money(sm.get('ffo'))}` (`{_fmt_ps_sh(sm.get('ffo_per_share'))}`, **`P/FFO = {_fmt_mult(sm.get('p_ffo'))}`**) | `AFFO Proxy = {_fmt_money(sm.get('affo_proxy'))}` (`{_fmt_ps_sh(sm.get('affo_per_share'))}`, `P/AFFO = {_fmt_mult(sm.get('p_affo'))}`) | `Div/FFO = {_fmt_pct(sm.get('dividend_payout_ffo'))}` | `Div/AFFO = {_fmt_pct(sm.get('dividend_payout_affo'))}` | `NetDebt/EBITDA = {_fmt_mult(sm.get('net_debt_to_ebitda_proxy'))}`"
            )
        elif sc == "BIOTECH_PHARMA":
            lines.append(
                f"- **Runway & Pipeline Liquidity**: Cash & ST Inv `{_fmt_money(sm.get('cash_and_st'))}` | Quarterly OCF Burn `{_fmt_money(sm.get('quarterly_ocf_burn'))}` | **Runway = `{sm.get('cash_runway_status')}`** | `R&D/OpEx = {_fmt_pct(sm.get('rd_pct_opex'))}` | `1Y Share Dilution = {_fmt_pct(sm.get('dilution_1y_pct'))}` | `3Y Shelves = {sm.get('shelf_offerings_3y')}`"
            )
        else:
            lines.append(
                f"- **Operating Snapshot**: `EV/Sales = {_fmt_mult(sm.get('ev_sales'))}` | `P/FCF = {_fmt_mult(sm.get('p_fcf'), 1)}` | `P/(FCF-SBC) = {_fmt_mult(sm.get('p_fcf_after_sbc'), 1)}` | `5Y GM Range = {_fmt_pct(sm.get('gross_margin_5y_min'))}–{_fmt_pct(sm.get('gross_margin_5y_max'))}` | `RNOA - r_F = {_fmt_pct(sm.get('rnoa_spread_vs_rf'))}`"
            )
        for sf in sec_sp.get("sector_flags", []):
            lines.append(f"  - **Sector Alert**: {sf}")

    # 3. Reserve Quality / Sustainability & Scenario Lattice
    lines.append("\n## 3. Reserve Quality, RNOA Sustainability & 5-Year Scenario Lattice")
    if qs.get("available"):
        qa = qs["q_score_analysis"]
        sa = qs["s_score_analysis"]
        comp_str = ", ".join(qa.get("components_included") or ["R&D"])
        lines.append(
            f"- **Multi-Reserve Q-Score ({comp_str}; {qa['window_years']}Y / {qa['denominator_basis']})**: `C_t={_fmt_pct(qa['c_score_latest'])}` vs `C_{{t-1}}={_fmt_pct(qa['c_score_prior'])}` -> **`Q = {_fmt_pct(qa['q_score_delta'], 2)}`** | {qa['interpretation']}"
        )
        lines.append(
            f"  - R&D/Rev = `{_fmt_pct(qa['rd_pct_rev_latest'])}` (`Δ {_fmt_pct(qa['rd_pct_rev_delta'])}`) | SG&A/Rev = `{_fmt_pct(qa['sga_pct_rev_latest'])}` (`Δ {_fmt_pct(qa['sga_pct_rev_delta'])}`) | Adv Reserve = `{_fmt_money(qa.get('adv_reserve_latest'))}` | LIFO Reserve = `{_fmt_money(qa.get('lifo_reserve_latest'))}`"
        )
        lines.append(
            f"- **Quantitative Sustainability S-Score**: **`{sa['s_score_numeric']:.3f} / 1.00`** (**{sa['sustainability_regime']}**) — Sales Growth `{_fmt_pct(sa['sales_growth'])}`, NOA Growth `{_fmt_pct(sa['noa_growth'])}`, `ΔOPM {_fmt_pct(sa['delta_opm'])}`, `ΔATO {_fmt_mult(sa['delta_ato'])}`"
        )
        for w in sa["warnings"]:
            lines.append(f"  - **S-Score Warning**: {w}")
        if qs["big_bath_and_cookie_jar_flags"]:
            for bf in qs["big_bath_and_cookie_jar_flags"]:
                lines.append(f"  - **Big Bath / LIFO / Cookie-Jar Signal**: {bf}")
        else:
            lines.append("- **Big Bath / LIFO / Cookie-Jar Scanner**: No significant post-impairment margin rebound, LIFO dipping, or backlog-drawdown pattern detected.")

    if lat.get("available"):
        anchor_note = " | Core-Normalized OPM/NM Anchor" if lat.get("core_normalized_anchor_used") else ""
        ttm_note = " | TTM-Anchored" if lat.get("ttm_anchored") else ""
        lines.append(f"\n### 5-Year Accounting Valuation Lattice (Calibrated from Hist. CAGR `{_fmt_pct(lat['historical_sales_cagr'])}`{ttm_note}{anchor_note})")
        lines.append("| Scenario | Basis | Yr+5 Sales | Yr+5 NI/OI | Intrinsic Equity | Intrinsic / Sh | Implied Upside/Downside |")
        lines.append("| :--- | :--- | ---: | ---: | ---: | ---: | ---: |")
        for sc in lat["scenarios"]:
            lines.append(
                f"| {sc['scenario']} | {sc['model_basis']} | {_fmt_money(sc['yr5_sales'])} | {_fmt_money(sc['yr5_earnings_or_oi'])} | {_fmt_money(sc['intrinsic_equity_value'])} | {_fmt_ps(sc['intrinsic_per_share'])} | {_fmt_pct(sc['upside_pct'])} |"
            )
        skew_str = (
            f" | Bull/Bear Asymmetry Skew = `{lat['upside_downside_skew']:.2f}x`"
            if lat.get("upside_downside_skew") is not None
            else ""
        )
        lines.append(
            f"- **Probability-Weighted Lattice (`25% Bear / 50% Base / 25% Bull`)**: **`{_fmt_ps_sh(lat.get('prob_weighted_per_share'))}`** (`{_fmt_pct(lat.get('prob_weighted_upside_pct'))}` vs price; Jensen vs Base gap `{_fmt_ps(lat.get('jensen_vs_base_gap_ps'))}`{skew_str})"
        )

    ro = pro.get("real_options") or {}
    if ro.get("available") and (ro.get("embedded_option_pct_mktcap", 0.0) >= 0.25 or (ro.get("bs_rnpv_pricer") or {}).get("provided")):
        lines.append("\n### Embedded Real-Options & Reverse-Engineered Break-Even Hurdles")
        lines.append(
            f"- **Core vs. Option Split**: Core Accounting Floor `{_fmt_ps_sh(ro['core_floor_per_share'])}` ({ro['core_floor_basis']}) | **Unrecorded Embedded Option = `{_fmt_money(ro['embedded_option_total_usd'])}` (`{_fmt_ps_sh(ro['embedded_option_per_share'])}`, `{_fmt_pct(ro['embedded_option_pct_mktcap'])}` of MktCap)** -> `{ro['option_regime']}`"
        )
        if ro.get("hurdle_matrix"):
            lines.append("| Horizon | Exit Assumption | Req. Future Equity Value | Req. New Annual NI | Req. New Annual Revenue | vs Current Revenue |")
            lines.append("| ---: | :--- | ---: | ---: | ---: | ---: |")
            for hm in ro["hurdle_matrix"]:
                mult_s = f"{hm['incremental_rev_vs_current']:.2f}x" if hm.get("incremental_rev_vs_current") is not None else "N/A"
                lines.append(
                    f"| {hm['horizon_years']}Y | {hm['assumption']} | {_fmt_money(hm['required_future_equity_usd'])} | {_fmt_money(hm['required_incremental_ni_usd'])} | {_fmt_money(hm['required_incremental_rev_usd'])} | {mult_s} |"
                )
        bs_p = ro.get("bs_rnpv_pricer") or {}
        if bs_p.get("provided"):
            inp = bs_p["inputs"]
            lines.append(
                f"- **Black-Scholes / rNPV Boundary (`S_PV={_fmt_money(inp['option_pv_usd'])}`, `K={_fmt_money(inp['option_capex_usd'])}`, `T={inp['horizon_years']:.1f}y`, `σ={inp['volatility']:.0%}`, `p={inp['prob_success']:.0%}`)**: `Gross BS = {_fmt_money(bs_p['gross_bs_value'])}` | `N(d2) Exercise Prob = {_fmt_pct(bs_p.get('n_d2'))}` | `rNPV Option Value = {_fmt_ps_sh(bs_p['option_value_per_share'])}` -> **`SOTP Intrinsic = {_fmt_ps_sh(bs_p['sotp_value_per_share'])}`** (`{_fmt_pct(bs_p.get('sotp_vs_price_pct'))}` vs price)"
            )
            if bs_p.get("sensitivity_grid"):
                vol_cols = list(bs_p["sensitivity_grid"][0]["sotp_per_share_by_vol"].keys())
                lines.append("| Success Prob `p` | " + " | ".join(f"SOTP @ `{vc}`" for vc in vol_cols) + " |")
                lines.append("| ---: | " + " | ".join(["---:"] * len(vol_cols)) + " |")
                for row_s in bs_p["sensitivity_grid"]:
                    vals_s = " | ".join(_fmt_ps(row_s["sotp_per_share_by_vol"][vc]) for vc in vol_cols)
                    lines.append(f"| `{row_s['prob_success']:.0%}` | {vals_s} |")

    # 4. Institutional Forensic Scores + Benford
    lines.append("\n## 4. Institutional Forensic Scores & Statistical Digit Integrity")
    if for_sec.get("available"):
        bm = for_sec["beneish"]
        mc = for_sec["montier"]
        altm = for_sec.get("altman") or {}
        lev = for_sec.get("leverage", {})
        lease_str = (
            f" | Lease-Adj Debt/EBITDA: `{_fmt_mult(lev.get('lease_adjusted_debt_ebitda'))}`"
            if lev.get("lease_adjusted_debt_ebitda") is not None
            else ""
        )
        alt_str = f" | **{altm['model']}**: `{altm['score']:.2f}` ({altm['zone']})" if altm.get("available") else ""
        lines.append(
            f"- **Beneish M-Score**: `{bm['m_score']:.2f}` ({'FLAG (> -1.78)' if bm['flag'] else 'Normal'}) | **Montier C-Score**: `{mc['c_score']} / {mc['max_score']}` | **Sloan Accruals**: `{_fmt_pct(for_sec['sloan_accruals_ratio'])}`{alt_str}{lease_str}"
        )
        for d in for_sec.get("divergences", []):
            lines.append(f"  - **Core Forensic Signal**: {d}")
    elif for_sec.get("reason"):
        lines.append(f"- **Core Forensic Screens**: {for_sec['reason']}")
    if dec.get("available"):
        c = dec["components"]
        lines.append(
            f"- **Dechow F-Score**: **`{dec['f_score']:.2f}`** -> **{dec['risk_tier']}** (RSST_acc={c['rsst_acc']:.3f}, ΔRec={c['ch_rec']:.3f}, SoftAssets={c['soft_assets']:.1%}, Issue={int(c['issue'])})"
        )
    elif dec.get("reason"):
        lines.append(f"- **Dechow F-Score**: {dec['reason']}")
    if ben.get("available"):
        bl = ben["latest_fy"]
        drift_str = f" (YoY ΔMAD `{ben['yoy_mad_drift']:+.4f}`)" if ben.get("yoy_mad_drift") is not None else ""
        pval = bl.get("p_value")
        pval_str = f", `p = {pval:.4f}`" if pval is not None else ""
        lines.append(
            f"- **Benford's Law First-Digit XBRL Audit (`N={bl['n_facts']}` annual facts)**: `MAD = {bl['mad']:.4f}`, `Chi2 = {bl['chi_square']:.2f}`{pval_str} -> **{bl['conformity']}**{drift_str}"
        )
        top_devs = ", ".join(
            f"Digit {d['digit']}: {d['observed_pct']:.1%} vs {d['expected_pct']:.1%} ({d['diff_pct']:+.1%})"
            for d in bl["top_digit_deviations"]
        )
        lines.append(f"  - Top Digit Deviations: {top_devs}")
    elif ben.get("latest_fy"):
        lines.append(f"- **Benford's Law**: Insufficient distinct annual XBRL facts (`N={ben['latest_fy'].get('n_facts', 0)} < 25`).")

    # 5. Modern 2026 Earnings-Management & Circularity Diagnostics
    lines.append("\n## 5. Modern 2026 Earnings-Management, Circularity & Workforce Diagnostics")
    if mod.get("available"):
        dep = mod["depreciation_life_extension"]
        bd = mod["bad_debt_reserve_dipping"]
        inv = mod["inventory_mix_skew"]
        cap = mod["capitalization_creep"]
        ai = mod["ai_circularity_and_commitments"]
        q4h = mod["q4_hockey_stick"]
        fpc = mod["statistical_false_positive_context"]
        wff = mod.get("workforce_and_financing") or {}

        if dep.get("available"):
            dep_tag = "**[FLAG]** " if dep["flag"] else ""
            lines.append(
                f"- **PP&E Useful-Life & D&A Cadence**: {dep_tag}Implied Gross PP&E Life `{dep['implied_life_yrs_prior']:.1f}y` -> `{dep['implied_life_yrs_latest']:.1f}y` (`{dep['delta_implied_life_yrs']:+.1f}y`, est. pretax boost `{_fmt_money(dep['estimated_pretax_boost_usd'])}`)"
            )
        if bd.get("available"):
            bd_tag = "**[FLAG]** " if bd["flag"] else ""
            lines.append(
                f"- **Bad-Debt Reserve Dipping**: {bd_tag}Allowance / Gross AR `{bd['allowance_rate_prior']:.2%}` -> `{bd['allowance_rate_latest']:.2%}` (`{bd['delta_bps']:+.0f} bps` vs AR YoY `{_fmt_pct(bd['ar_yoy_growth'])}`)"
            )
        if inv.get("available"):
            inv_tag = "**[FLAG]** " if inv["flag"] else ""
            lines.append(
                f"- **Inventory Mix Skew**: {inv_tag}**{inv['regime']}** — Finished Goods YoY `{_fmt_pct(inv['finished_goods_yoy'])}` (Share `{_fmt_pct(inv['finished_goods_share_prior'])}` -> `{_fmt_pct(inv['finished_goods_share_latest'])}`) vs. Raw Materials YoY `{_fmt_pct(inv['raw_materials_yoy'])}`"
            )
        if cap.get("available"):
            cap_tag = "**[FLAG]** " if cap["flag"] else ""
            lines.append(
                f"- **Software & ASC 606 Contract-Cost Capitalization**: {cap_tag}Contract Cost Asset `{_fmt_money(cap['cap_contract_cost_latest'])}` (`{_fmt_pct(cap['cap_contract_cost_pct_rev'])}` of Rev, `Δ {_fmt_money(cap['cap_contract_cost_delta'])}`) | Cap Software `{_fmt_money(cap['cap_software_latest'])}` (`{_fmt_pct(cap['cap_software_pct_rev'])}` of Rev, `Δ {_fmt_money(cap['cap_software_delta'])}`)"
            )
        if ai.get("available"):
            lines.append(
                f"- **AI Circularity & Off-Balance Commitments**: Non-Mkt Equity `{_fmt_money(ai['nonmarketable_equity'])}` (`{_fmt_pct(ai['nme_pct_assets'])}` TA, YoY `{_fmt_pct(ai['nme_yoy'])}`) | MTM Inv. Gains `{_fmt_money(ai['investment_gains'])}` (`{_fmt_pct(ai['inv_gains_pct_pretax'])}` Pretax) | Purchase Obligations `{_fmt_money(ai['purchase_obligations'])}` (`{_fmt_pct(ai['po_pct_rev'])}` Rev) | RPO `{_fmt_money(ai['rpo'])}` (`{_fmt_pct(ai['rpo_pct_rev'])}` Rev)"
            )
        if wff.get("available"):
            emp_str = (
                f"Headcount `{wff['employee_count_prior']:,.0f}` -> `{wff['employee_count_latest']:,.0f}` (`{_fmt_pct(wff['employee_yoy'])}`, Rev/Emp `{_fmt_pct(wff.get('rev_per_employee_delta'))}`)"
                if wff.get("employee_yoy") is not None
                else "Headcount N/A"
            )
            ob_tag = " **[OVERBUILDING]**" if wff.get("overbuilding_divergence_flag") else ""
            lines.append(
                f"- **Workforce & Financing Mix**: {emp_str}{ob_tag} | Equity Issuance `{_fmt_money(wff.get('equity_issuance'))}` vs Debt Issuance `{_fmt_money(wff.get('debt_issuance'))}` (Equity-Only Burn: `{'YES' if wff.get('equity_only_issuance_flag') else 'No'}`)"
            )
        if q4h.get("available") and q4s.get("available"):
            q4_tag = "**[Q4 HOCKEY-STICK FLAG]** " if q4s.get("hockey_stick_flag") else ""
            if q4h.get("ttm_dso_drift_days") is not None:
                dso_basis_lbl = "YoY same-Q" if q4h.get("dso_comparison_basis") == "vs_prior_yr_same_q" else "vs FY"
                ttm_dso_str = f" | Live 10-Q DSO `{q4h['ttm_dso']:.1f}d` (`{q4h['ttm_dso_drift_days']:+.1f}d` {dso_basis_lbl})"
            else:
                ttm_dso_str = ""
            lines.append(
                f"- **Q4 Seasonality & Live 10-Q Receivables**: {q4_tag}FY{q4s['latest_fy']['fiscal_year']} Q4 Rev Share `{_fmt_pct(q4s['latest_fy']['q4_share'])}` vs FY{q4s['prior_fy']['fiscal_year']} `{_fmt_pct(q4s['prior_fy']['q4_share'])}` (`{q4s['q4_share_delta']:+.1%}`){ttm_dso_str}"
            )
        lines.append(f"- **Legacy Statistical Score Context (`Beneish M / Dechow F`)**: **{fpc['verdict']}**")
        if fpc.get("elevated_legacy_score") and fpc["structural_drivers"]:
            lines.append(f"  - *Structural Asset-Light / Hypergrowth Drivers*: {'; '.join(fpc['structural_drivers'])}")
        if fpc.get("elevated_legacy_score") and fpc["confirmatory_red_flags"]:
            lines.append(f"  - *Fundamental Confirmations*: {'; '.join(fpc['confirmatory_red_flags'])}")
        for mf in mod["active_modern_flags"]:
            lines.append(f"  - **Modern Signal**: {mf}")
    else:
        lines.append(f"- {mod.get('reason', 'Modern diagnostics unavailable.')}")

    # 6. Primary 10-K Audit, Complexity Acronyms, Squeeze Traps & 8-K Events
    lines.append("\n## 6. Primary 10-K Audit, Complexity Acronyms & 8-K Governance Narratives")
    aa = a10k["annual_filing_audit"]
    if aa.get("available"):
        flag_str = " **[NON-BIG-6 MID/LARGE-CAP ALERT]**" if aa["non_big_6_large_cap_flag"] else ""
        lines.append(
            f"- **Latest Filing**: `{aa['form']}` filed `{aa['filing_date']}` (`{aa['accession']}`) | **Auditor**: `{aa['auditor']}`{flag_str}"
        )
        ca = aa.get("complexity_acronyms") or {}
        if ca.get("total_mentions", 0) > 0:
            cnt = ca["counts"]
            lines.append(
                f"- **Complexity & Off-Balance Acronyms**: Total `{ca['total_mentions']}` mentions (`VIE/SPE={cnt.get('vie_spe', 0)}`, `RVG={cnt.get('rvg', 0)}`, `SupplyChainFin={cnt.get('supply_chain_finance', 0)}`, `StructuredCredit={cnt.get('structured_credit', 0)}`)"
            )
            for ch in ca.get("highlights", []):
                lines.append(f"  - **{ch['label']}** (`{ch['count']}` mentions): {ch['snippet']}")
        for tr in aa.get("squeeze_trap_hits", []):
            lines.append(f"- **[SQUEEZE TRAP CLAUSE] {tr['label']}** (`{tr['count']}` mentions): {tr['snippet']}")
        if aa["phrase_hits"]:
            for ph in aa["phrase_hits"]:
                lines.append(f"- **{ph['label']}** (`{ph['count']}` confirmed mentions):")
                for sn in ph["snippets"]:
                    lines.append(f"  > {sn}")
        else:
            lines.append("- No confirmed non-boilerplate red-flag footnote disclosures detected in normalized 10-K text.")
        if aa.get("filtered_boilerplate_count", 0) > 0:
            lines.append(
                f"- *Filtered Hypothetical / Negated Risk-Factor Boilerplate*: `{aa['filtered_boilerplate_count']}` generic phrasing matches suppressed."
            )
    else:
        lines.append(f"- Annual filing scan: {aa.get('reason')}")

    if a10k.get("severe_event_narratives"):
        lines.append("\n### Extracted `NT 10-K/Q` or `8-K 4.01 / 4.02` Disclosure Narratives")
        for sn in a10k["severe_event_narratives"]:
            lines.append(f"- **[{sn['date']}] {sn['form']} / {sn['code']} (`{sn['accession']}`)**:")
            lines.append(f"  > {sn['excerpt']}")

    cfo_exits = a10k.get("cfo_cao_departures") or []
    if cfo_exits:
        lines.append("\n### Confirmed `8-K 5.02` CFO / CAO / Audit-Chair Departures")
        for ce in cfo_exits:
            lines.append(f"- **[{ce['date']}] {ce['role_match']} (`{ce['accession']}`)**:")
            lines.append(f"  > {ce['excerpt']}")

    cls = core["sec_events"].get("comment_letters_3y", [])
    if cls:
        lines.append(f"- **SEC Comment Letters (`CORRESP`/`UPLOAD`, 36M)**: `{len(cls)}` found — latest `{cls[0]['date']}` (`{cls[0]['form']}`, `{cls[0]['accession']}`).")

    fdiff = pro.get("filing_diff") or {}
    if fdiff.get("available"):
        lf = fdiff.get("latest_filing") or {}
        pf = fdiff.get("prior_filing") or {}
        lines.append(
            f"\n### 2-Year Annual Filing Footnote Diff (`{pf.get('filing_date')}` -> `{lf.get('filing_date')}`, `{fdiff.get('sections_matched', 0)}` sections)"
        )
        for hl in fdiff.get("diff_highlights", []):
            lines.append(f"- {hl}")
        for sd in (fdiff.get("high_churn_sections") or [])[:4]:
            if not sd.get("added_clauses") and not sd.get("removed_clauses"):
                continue
            lines.append(f"- **{sd['label']}** (`Churn {sd['churn_ratio']:.1%}`):")
            if sd.get("added_numeric_tokens") or sd.get("removed_numeric_tokens"):
                lines.append(
                    f"  - Numeric Shifts: `+[{', '.join(sd['added_numeric_tokens'][:5])}]` | `-[{', '.join(sd['removed_numeric_tokens'][:5])}]`"
                )
            for s in sd.get("added_clauses", [])[:2]:
                lines.append(f"  - `[+ ADDED]` {s}")
            for s in sd.get("removed_clauses", [])[:2]:
                lines.append(f"  - `[- DROPPED]` {s}")

    comm = pro.get("management_commentary") or {}
    if comm.get("available"):
        lines.append("\n### 8-K Item 2.02 / 6-K Earnings Release & Transcript Cross-Check")
        lines.append(f"- **Sources**: {'; '.join(comm.get('sources') or [])}")
        gsig = comm.get("guidance_signals") or {}
        if gsig.get("direction") and gsig["direction"] != "UNSPECIFIED":
            lines.append(f"- **Guidance Signal**: `{gsig['direction']}`")
            for rg in (gsig.get("revenue_guidance_snippets") or [])[:2]:
                lines.append(f"  - `[Rev Guidance]` {rg}")
            for mg in (gsig.get("margin_or_eps_snippets") or [])[:2]:
                lines.append(f"  - `[Margin/EPS Guidance]` {mg}")
        ngp = comm.get("nongaap_persistence") or {}
        if ngp.get("persistent_categories"):
            lines.append(
                f"- **Multi-Quarter Non-GAAP Persistence (`{ngp.get('filings_checked', 0)}` releases)**: Recurring exclusions -> {', '.join(ngp['persistent_categories'])}"
            )
        for rc in comm.get("reality_cross_checks", []):
            lines.append(f"- **Reality Cross-Check**: {rc}")
        for s in comm.get("non_gaap_excerpts", [])[:3]:
            lines.append(f"  - `[Non-GAAP / Add-Back]` {s}")
        for s in comm.get("guidance_excerpts", [])[:3]:
            lines.append(f"  - `[Guidance / Demand]` {s}")
        for s in comm.get("qa_excerpts", [])[:3]:
            lines.append(f"  - `[Q&A Cue]` {s}")

    audit_sig = pro.get("audit_report_signals") or {}
    ex21_diff = pro.get("exhibit_21_diff") or {}
    disc_q = pro.get("disclosure_quality") or {}
    conc = pro.get("concentration_exposure") or {}
    pxy = pro.get("proxy_audit") or {}
    if any(d.get("available") for d in (audit_sig, ex21_diff, disc_q, conc, pxy)):
        lines.append("\n### PCAOB CAMs, Exhibit 21, Concentration, Proxy & Disclosure Quality")
        if audit_sig.get("available"):
            cam_tag = " **[NEW HIGH-RISK CAM]**" if audit_sig.get("new_high_risk_cam_flag") else ""
            re_tag = " **[PREDECESSOR RE-AUDIT]**" if audit_sig.get("re_audit_flag") else ""
            lines.append(
                f"- **Auditor CAMs & Re-Audit**: Latest Themes `{', '.join(audit_sig.get('cam_latest_themes') or []) or 'None'}` | New YoY `{', '.join(audit_sig.get('new_cam_themes') or []) or 'None'}`{cam_tag}{re_tag}"
            )
        if ex21_diff.get("available"):
            bloat_tag = " **[SUBSIDIARY BLOAT]**" if ex21_diff.get("subsidiary_bloat_flag") else ""
            delta_s = f"{ex21_diff['delta_count']:+d}" if ex21_diff.get("delta_count") is not None else "N/A"
            ex_lbl = "Exhibit 8.1 (20-F)" if "ex8" in str(ex21_diff.get("latest_filename") or "").lower() else "Exhibit 21"
            lines.append(
                f"- **{ex_lbl} Subsidiary Footprint**: Total `{ex21_diff.get('latest_count', 0)}` (YoY `{delta_s}`) | Offshore/Conduit `{ex21_diff.get('offshore_latest', 0)}` (`{_fmt_pct(ex21_diff.get('offshore_share_latest'))}`){bloat_tag}"
            )
        if disc_q.get("available"):
            pa_inf = disc_q.get("asc606_principal_agent") or {}
            lines.append(
                f"- **Disclosure & Governance Checks**: Fog `{_fmt_num(disc_q.get('gunning_fog_latest'), 1)}` (`{_fmt_num(disc_q.get('gunning_fog_delta'), 1)}` YoY) | 10-K Bloat `{_fmt_pct(disc_q.get('length_bloat_pct'))}` | XBRL Tags `{disc_q.get('xbrl_tag_count') or 'N/A'}` | ASC 606 P-vs-A `{bool(pa_inf.get('detected'))}` | Principal RPT `{bool(disc_q.get('principal_rpt_flag'))}` | Poison Pill `{bool(disc_q.get('poison_pill_flag'))}` | Item 408(a) Alert `{bool(disc_q.get('item_408_flag'))}`"
            )
        if conc.get("available"):
            c_pct_s = f"{conc['max_single_customer_pct']:.1f}%" if conc.get("max_single_customer_pct") is not None else "N/A"
            ch_pct_s = f"{conc['china_max_pct']:.1f}%" if conc.get("china_max_pct") is not None else "N/A"
            lines.append(
                f"- **Customer & Geopolitical Concentration**: Max Single Customer `{c_pct_s}` (`Flag: {bool(conc.get('single_customer_risk_flag'))}`) | China/TW Exposure `{ch_pct_s}` (`Flag: {bool(conc.get('china_exposure_flag'))}`)"
            )
        if pxy.get("available"):
            sop_s = f"{pxy['say_on_pay_approval_pct']:.1f}%" if pxy.get("say_on_pay_approval_pct") is not None else "N/A"
            pr_s = f"{pxy['ceo_pay_ratio']}:1" if pxy.get("ceo_pay_ratio") is not None else "N/A"
            lines.append(
                f"- **DEF 14A Proxy Governance Audit (`{pxy.get('filing_date') or 'N/A'}`)**: Pledging `{pxy.get('pledging_status', 'N/A')}` | Dual-Class `{bool(pxy.get('dual_class_flag'))}` | Staggered Board `{bool(pxy.get('staggered_board_flag'))}` | Say-on-Pay `{sop_s}` | CEO Pay Ratio `{pr_s}` | Non-GAAP Bonus Metrics `{', '.join(pxy.get('nongaap_bonus_metrics') or []) or 'None'}` | Proxy Item 404 RPT `{bool(pxy.get('proxy_rpt_flag'))}`"
            )
            sct = pxy.get("sct_ceo_comp") or {}
            if sct.get("available"):
                sct_div = " **[PAY-FOR-NON-PERFORMANCE DIVERGENCE]**" if sct.get("pay_performance_divergence_flag") else ""
                lines.append(
                    f"  - **CEO Summary Comp Table (`{sct.get('ceo_name')}`, {sct.get('latest_year')})**: Total `{_fmt_money(sct.get('latest_total_usd'))}` (`YoY {_fmt_pct(sct.get('yoy_total_change_pct'))}`) | Equity Share `{_fmt_pct(sct.get('equity_pay_share_pct'))}`{sct_div}"
                )
            for gf in pxy.get("governance_risk_flags", []):
                lines.append(f"  - **Proxy Flag**: {gf}")

    # 7. Form 4 Insiders & Real Public Alt-Data Signals
    lines.append("\n## 7. Form 4 Insiders & Public Alt-Data Verification")
    if f4.get("skipped"):
        lines.append("- Form 4 scan skipped (`--skip-form4`).")
    else:
        p10b5 = _fmt_pct(f4["pct_10b5_1_sells"]) if f4.get("pct_10b5_1_sells") is not None else "N/A"
        lines.append(
            f"- **Form 4 Summary (`{f4['filings_scanned']}` XMLs)**: Open-Market Buys = `{f4['open_market_buys_count']}` (`{_fmt_money(f4['open_market_buys_usd'])}`) | Open-Market Sells = `{f4['open_market_sells_count']}` (`{_fmt_money(f4['open_market_sells_usd'])}`) across `{len(f4['distinct_sellers'])}` sellers (`{p10b5}` 10b5-1)"
        )
        lines.append(
            f"- **Discretionary (Non-10b5-1) Sells**: `{f4.get('discretionary_sells_count', 0)}` sales (`{_fmt_money(f4.get('discretionary_sells_usd'))}`, C-suite `{_fmt_money(f4.get('discretionary_c_suite_sells_usd'))}`) | Discretionary Flag: `{'TRIGGERED' if f4.get('discretionary_selling_flag') else 'No'}`"
        )
        attn_sig = pro.get("attention_insider_signal") or {}
        if attn_sig.get("available"):
            lines.append(
                f"- **Attention-Timed Insider Signal**: `{attn_sig['regime']}` (Score `{attn_sig['score']}/3`) — {attn_sig['note']}"
            )
        if f4.get("c_suite_sellers"):
            lines.append(
                f"- **C-Suite Sellers**: `{', '.join(f4['c_suite_sellers'])}` (`{_fmt_money(f4['c_suite_sells_usd'])}`) | **Cluster-Selling Flag**: `{'TRIGGERED' if f4.get('cluster_selling_flag') else 'No'}`"
            )
        else:
            lines.append(f"- **Cluster-Selling Flag**: `{'TRIGGERED' if f4.get('cluster_selling_flag') else 'No'}`")
        if f4.get("top_buys"):
            tb = ", ".join(f"{b['owner']} ({_fmt_money(b['usd_value'])} on {b['tx_date']})" for b in f4["top_buys"][:3])
            lines.append(f"  - Notable Open-Market Buys: {tb}")
        if f4.get("top_sells"):
            ts = ", ".join(f"{s['owner']} ({_fmt_money(s['usd_value'])} on {s['tx_date']})" for s in f4["top_sells"][:3])
            lines.append(f"  - Largest Open-Market Sells: {ts}")

    sigs = alt.get("signals") or {}
    if sigs:
        sec_o = sigs.get("sec_ownership") or {}
        if sec_o.get("available"):
            lines.append(
                f"- **SEC Form 144 & Ownership Pulse (`{sec_o['source']}`)**: Form 144 = `{sec_o['form144_90d']}` (90d) vs `{sec_o['form144_prior_275d']}` (prior 275d){' **[ACCELERATED PRE-SALE]**' if sec_o.get('form144_accel_flag') else ''} | `SC 13D` = `{len(sec_o.get('sc13d_365d') or [])}`, `SC 13G` = `{sec_o.get('sc13g_365d_count', 0)}`"
            )
            ipo_i = sec_o.get("ipo_lockup") or {}
            if ipo_i.get("detected"):
                lines.append(
                    f"  - **IPO Lockup Window**: Est. IPO `{ipo_i['ipo_date']}` (`{ipo_i['days_since_ipo']}d` ago), est. 180d expiry `{ipo_i['est_lockup_expiry']}`"
                )
        for key in ("macro_10y_yield", "sec_ftd_regsho", "usaspending", "wikipedia_attention", "hn_mindshare", "cfpb_complaints", "fda_and_trials"):
            sd = sigs.get(key)
            if not sd or not sd.get("available"):
                continue
            tag_f = " **[ALT-DATA ALERT]**" if sd.get("flag") else ""
            lines.append(
                f"- **{sd['source']}** (`query=\"{sd['query']}\"`, `{sd.get('window', '')}`){tag_f}: {sd.get('note', '')}"
            )
        if alt.get("external_enabled") and alt.get("skipped_sources"):
            sk_str = "; ".join(f"{s['source']} ({s['reason']})" for s in alt["skipped_sources"])
            lines.append(f"- *External Alt-Data Connectors Skipped / Unavailable*: {sk_str}")

    # 8. Peer Cross-Sectional Benchmarking
    lines.append("\n## 8. Peer Cross-Sectional Benchmarking")
    if peer.get("available"):
        lines.append("| Ticker | RNOA | OPM | ΔOPM (YoY) | SBC/Rev | DSO (d) | Sloan Accr. | Beneish M | EV/Sales | P/B | P/E | Implied `g` |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
        t_refs = core["reformulated"]
        t_last = t_refs[-1]
        t_prev = t_refs[-2] if len(t_refs) >= 2 else None
        t_opm_d = (t_last["opm"] - t_prev["opm"]) if (t_prev and t_last["opm"] is not None and t_prev["opm"] is not None) else None
        t_ev_sales = _safe_div(val.get("enterprise_p_noa"), t_last.get("revenue")) if (val.get("available") and t_last.get("revenue")) else None
        lines.append(
            f"| **{m['ticker']} (Target)** | **{_fmt_pct(t_last.get('rnoa'))}** | **{_fmt_pct(t_last.get('opm'))}** | **{_fmt_pct(t_opm_d)}** | **{_fmt_pct(t_last.get('sbc_pct_rev'))}** | **{_fmt_num(for_sec.get('working_capital', {}).get('dso_latest') if for_sec.get('available') else None, 1)}** | **{_fmt_pct(for_sec.get('sloan_accruals_ratio') if for_sec.get('available') else None)}** | **{_fmt_num(for_sec.get('beneish', {}).get('m_score') if for_sec.get('available') else None)}** | **{_fmt_mult(t_ev_sales)}** | **{_fmt_mult(val.get('p_b'))}** | **{_fmt_mult(val.get('p_e'))}** | **{_fmt_pct(val.get('g_implied'))}** |"
        )
        for pr in peer["peers"]:
            if "error" in pr:
                lines.append(f"| {pr['ticker']} | Error: {pr['error']} | | | | | | | | | | |")
            else:
                lines.append(
                    f"| {pr['ticker']} | {_fmt_pct(pr['rnoa'])} | {_fmt_pct(pr['opm'])} | {_fmt_pct(pr['opm_delta'])} | {_fmt_pct(pr['sbc_pct_rev'])} | {_fmt_num(pr['dso'], 1)} | {_fmt_pct(pr['sloan_accruals'])} | {_fmt_num(pr['m_score'])} | {_fmt_mult(pr.get('ev_sales'))} | {_fmt_mult(pr['p_b'])} | {_fmt_mult(pr['p_e'])} | {_fmt_pct(pr['g_implied'])} |"
                )
        pm = peer["medians"]
        lines.append(
            f"| *Peer Median* | *{_fmt_pct(pm['rnoa'])}* | *{_fmt_pct(pm['opm'])}* | *{_fmt_pct(pm['opm_delta'])}* | *{_fmt_pct(pm['sbc_pct_rev'])}* | *{_fmt_num(pm['dso'], 1)}* | *{_fmt_pct(pm['sloan_accruals'])}* | *{_fmt_num(pm['m_score'])}* | *{_fmt_mult(pm.get('ev_sales'))}* | *{_fmt_mult(pm['p_b'])}* | *{_fmt_mult(pm['p_e'])}* | *{_fmt_pct(pm['g_implied'])}* |"
        )
        for out in peer["outliers"]:
            lines.append(f"- **Peer Divergence**: {out}")
    else:
        lines.append(f"- {peer.get('reason')}")

    # 9. Institutional Playbook, 5-Axis Evaluator, Tiered Catalysts & Zero-MNPI Playbook
    lines.append("\n## 9. Risk Controls, 5-Axis Pitch Evaluator, Catalysts & Zero-MNPI Playbook")
    lines.append(f"- **Crowd / Mob Guardrail**: **`{srp['crowd_mob_regime']}`**")
    sbm = srp.get("short_borrow_metrics") or {}
    if sbm.get("available"):
        si_s = f"{sbm['short_interest_pct']:.1f}%" if sbm.get("short_interest_pct") is not None else "N/A"
        dtc_s = _fmt_days(sbm.get("days_to_cover"), 1)
        bf_s = f"{sbm['borrow_fee_bps']:.0f} bps ({_fmt_pct(sbm.get('annual_carry_drag'))}/yr)" if sbm.get("borrow_fee_bps") is not None else "N/A"
        lines.append(
            f"- **Borrow & Short Crowding Inputs**: Short Interest `{si_s}` | Days to Cover `{dtc_s}` | Borrow Fee Carry `{bf_s}`"
        )
    fn = srp["four_necessities"]
    lines.append("### The 4-Pillar Scorecard")
    lines.append(f"- **1. Fundamentals / Multiple Mispricing**: {'; '.join(fn['1_fundamentals_or_multiple'])}")
    lines.append(f"- **2. Why Longs Will Sell**: {'; '.join(fn['2_reasons_longs_sell'])}")
    lines.append(f"- **3. Borrow / Squeeze / Mob Guardrails**: {'; '.join(fn['3_borrow_and_squeeze_guardrails'])}")
    lines.append(f"- **4. Catalysts (6-12M)**: {'; '.join(fn['4_catalysts_6_to_12m'])}")

    ct = srp.get("catalyst_tiers") or {}
    if ct:
        lines.append("### Tiered Catalyst Map")
        lines.append(f"- **Known / Dated**: {'; '.join(ct['known_dated'])}")
        lines.append(f"- **Expected / Reporting**: {'; '.join(ct['expected_reporting'])}")
        lines.append(f"- **Probabilistic**: {'; '.join(ct['probabilistic'])}")

    ev5 = srp.get("short_pitch_evaluator") or {}
    if ev5:
        lines.append(f"\n### 5-Axis Institutional Short Pitch Evaluator (Composite `{ev5['composite_average']:.2f} / 5.0`)")
        lines.append("| Axis | Score (1-5) | Basis |")
        lines.append("| :--- | ---: | :--- |")
        for ax_key, ax_label in [
            ("narrative_behavioral", "1. Narrative / Behavioral"),
            ("accounting", "2. Accounting & Filings"),
            ("diligence_readiness", "3. Diligence Verification"),
            ("variant_edge", "4. Variant Edge vs. Street"),
            ("risk_mitigation", "5. Squeeze & Liquidity Safety"),
        ]:
            ax = ev5[ax_key]
            lines.append(f"| {ax_label} | {ax['score']} | {ax['note']} |")

    vs = srp["volatility_sizing"]
    if vs.get("available"):
        lines.append(
            f"\n- **2-Sigma Volatility Short Sizer**: `6M Vol = {_fmt_pct(vs['six_month_realized_vol'])}` -> `2σ_6m Upside Bound = {_fmt_pct(vs['two_sigma_upside_move'])}` -> **Max Short Size for `{vs['max_loss_budget_bps']:.0f} bps` MTM Loss Budget = `{_fmt_pct(vs['max_position_size_nav'])}` NAV**"
        )
        lines.append(f"  - *Structure Guidance*: {vs['expression_guidance']}")

    lines.append("\n### Zero-MNPI Primary Research Action Items")
    for item in srp["zero_mnpi_var_playbook"]:
        lines.append(f"- {item}")

    lines.append(
        "\n> *Compliance & Research Notice: All quantitative figures and excerpts come verbatim from public SEC filings, public government APIs, and market quotes. Findings highlight accounting quality risks, valuation assumptions, and due-diligence checkpoints — never criminal fraud allegations or personalized investment advice.*"
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="EDGAR X-Ray Institutional US Equity Diligence & Portfolio Engine")
    parser.add_argument("ticker", nargs="?", default=None, help="US ticker symbol or CIK")
    parser.add_argument("--cik", default=None, help="Explicit SEC CIK (bypasses ticker lookup)")
    parser.add_argument("--watchlist", default=None, help="Comma-separated basket of tickers (up to 50) for anomaly + correlation screen")
    parser.add_argument("--watchlist-file", default=None, help="Path to newline/comma-separated watchlist tickers")
    parser.add_argument("--deep-watchlist", action="store_true", help="Include 10-K text & Form 4 XML scans in watchlist mode")
    parser.add_argument("--peers", default=None, help="Comma-separated peer tickers")
    parser.add_argument("--alt-data", action="store_true", help="Enable zero-key SIC-routed public Alt-Data APIs")
    parser.add_argument("--alt-data-all", action="store_true", help="Enable all public Alt-Data connectors regardless of SIC")
    parser.add_argument("--price", type=float, default=None, help="Override market price")
    parser.add_argument("--required-return", type=float, default=0.09)
    parser.add_argument("--enterprise-return", type=float, default=0.08)
    parser.add_argument("--gdp-growth", type=float, default=0.04)
    parser.add_argument("--risk-free-rate", type=float, default=0.043, help="Risk-free benchmark r_f (default 0.043)")
    parser.add_argument("--forward-ni", type=float, default=None)
    parser.add_argument("--consensus-eps", type=float, default=None, help="Optional Street consensus FY1 EPS ($) for expectation comparison")
    parser.add_argument("--short-interest-pct", type=float, default=None, help="Optional Short Interest %% of float/mktcap for days-to-cover & squeeze guardrails")
    parser.add_argument("--borrow-fee-bps", type=float, default=None, help="Optional annual Prime-Broker borrow fee rate in bps (e.g. 500 = 5%%)")
    parser.add_argument("--max-loss-bps", type=float, default=100.0)
    parser.add_argument("--use-ttm", action="store_true", help="Anchor E_1 on latest 10-Q TTM Net Income")
    parser.add_argument("--ads-ratio", type=float, default=1.0, help="Ordinary shares per ADS (e.g. 8 for BABA 20-F)")
    parser.add_argument("--no-quote", action="store_true", help="Skip live Yahoo Finance quote fetch (SEC EDGAR only)")
    parser.add_argument("--as-of", default=None, help="Point-in-time historical cutoff YYYY-MM-DD (zero lookahead across SEC & prices)")
    parser.add_argument("--skip-10k", action="store_true")
    parser.add_argument("--skip-form4", action="store_true")
    parser.add_argument("--diff-10k", action="store_true", help="Enable 2-year 10-K footnote diff, DEF 14A proxy audit, and 8-K 2.02 cross-check")
    parser.add_argument("--proxy-audit", action="store_true", help="Audit latest DEF 14A Proxy Statement for pledging, entrenchment, Non-GAAP bonuses, and Item 404 RPT")
    parser.add_argument("--transcript", default=None, help="Optional path to local earnings-call transcript (.txt/.md)")
    parser.add_argument("--option-pv-b", type=float, default=None, help="Real-option scenario PV ($B) for Black-Scholes / rNPV boundary pricer")
    parser.add_argument("--option-capex-b", type=float, default=None, help="Real-option exercise CapEx/R&D strike ($B; defaults to 25%% of PV)")
    parser.add_argument("--option-years", type=float, default=5.0, help="Real-option horizon T in years (default 5.0)")
    parser.add_argument("--option-vol", type=float, default=0.50, help="Real-option annualized volatility sigma (default 0.50)")
    parser.add_argument("--option-prob", type=float, default=1.0, help="Real-option rNPV success probability in [0,1] (default 1.0)")
    parser.add_argument("--dossier", action="store_true", help="Emit bounded Forensic Interrogation Dossier for frontier AI models (implies --diff-10k)")
    parser.add_argument("--blind-mode", action="store_true", help="Anonymize ticker, legal name, CIK, and insider names in Dossier to prevent memorization bias")
    parser.add_argument("--sort-by", choices=["priority", "implementable"], default="priority", help="Watchlist ranking metric: raw anomaly priority or transaction-cost-adjusted implementable score")
    parser.add_argument("--dossier-out", default=None, help="File path (single ticker) or directory (watchlist --interrogate-top) to save dossier(s)")
    parser.add_argument("--interrogate-top", type=int, default=0, help="In --watchlist mode, build deep 2Y 10-K Interrogation Dossiers for Top N flagged tickers")
    parser.add_argument("--llm-audit", action="store_true", help="Opt-in unattended interrogation via OpenAI-compatible API (requires OPENAI_API_KEY)")
    parser.add_argument("--llm-model", default=None, help="OpenAI-compatible model ID for --llm-audit (default env EDGAR_XRAY_LLM_MODEL or gpt-6.3-astra)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--json", action="store_true", help="Shorthand for --format json")
    parser.add_argument("--no-cache", action="store_true")
    args = parser.parse_args()
    if args.json:
        args.format = "json"

    wl_tickers: list[str] = []
    if args.watchlist:
        wl_tickers.extend(p.strip().upper() for p in args.watchlist.split(",") if p.strip())
    if args.watchlist_file:
        txt = Path(args.watchlist_file).read_text(encoding="utf-8")
        wl_tickers.extend(tok.strip().upper() for tok in re.split(r"[\s,;]+", txt) if tok.strip())

    if wl_tickers:
        wl_res = run_watchlist_screen(
            tickers=wl_tickers,
            required_return_eq=args.required_return,
            required_return_ent=args.enterprise_return,
            gdp_growth=args.gdp_growth,
            risk_free_rate=args.risk_free_rate,
            max_loss_bps=args.max_loss_bps,
            deep=args.deep_watchlist,
            skip_quote=args.no_quote,
            sort_by=args.sort_by,
            as_of_date=args.as_of,
            use_cache=not args.no_cache,
            cache_dir=DEFAULT_CACHE_DIR,
        )
        top_dossiers: list[dict] = []
        if args.interrogate_top > 0:
            ranked_valid = [r for r in wl_res["rows"] if "error" not in r][: args.interrogate_top]
            out_dir = Path(args.dossier_out).expanduser() if args.dossier_out else None
            if out_dir:
                out_dir.mkdir(parents=True, exist_ok=True)
            for r in ranked_valid:
                tk_top = r["ticker"]
                deep_payload = run_xray_analysis(
                    ticker=tk_top,
                    required_return_eq=args.required_return,
                    required_return_ent=args.enterprise_return,
                    gdp_growth=args.gdp_growth,
                    risk_free_rate=args.risk_free_rate,
                    max_loss_bps=args.max_loss_bps,
                    use_ttm=args.use_ttm,
                    skip_quote=args.no_quote,
                    skip_10k=args.skip_10k,
                    skip_form4=args.skip_form4,
                    skip_peers=True,
                    use_alt_data=args.alt_data or args.alt_data_all,
                    alt_data_all=args.alt_data_all,
                    diff_10k=True,
                    proxy_audit=True,
                    as_of_date=args.as_of,
                    use_cache=not args.no_cache,
                    cache_dir=DEFAULT_CACHE_DIR,
                )
                d_md, r_map = build_interrogation_dossier_with_map(
                    deep_payload,
                    deep_payload["pro"].get("filing_diff"),
                    deep_payload["pro"].get("management_commentary"),
                    blind_mode=args.blind_mode,
                )
                if out_dir:
                    (out_dir / f"{tk_top}_dossier.md").write_text(d_md, encoding="utf-8")
                entry = {"ticker": tk_top, "priority_score": r["priority_score"], "dossier_markdown": d_md}
                if args.llm_audit:
                    audit_entry = run_openai_compatible_audit(d_md, model=args.llm_model)
                    if args.blind_mode and audit_entry.get("analysis_markdown"):
                        audit_entry["analysis_markdown_blind"] = audit_entry["analysis_markdown"]
                        audit_entry["analysis_markdown"] = unmask_blind_text(audit_entry["analysis_markdown"], r_map)
                    entry["llm_audit"] = audit_entry
                top_dossiers.append(entry)
            wl_res["top_interrogations"] = top_dossiers

        if args.format == "json":
            print(json.dumps(wl_res, indent=2))
        else:
            print(format_watchlist_markdown(wl_res))
            for td in top_dossiers:
                print("\n---\n")
                print(td["dossier_markdown"])
                if td.get("llm_audit"):
                    print(f"\n### Frontier Model Audit (`{td['llm_audit']['model']}`)\n")
                    print(td["llm_audit"]["analysis_markdown"])
        return 0

    target = args.cik if args.cik else args.ticker
    if not target:
        parser.error("Provide a TICKER, --cik CIK, or --watchlist T1,T2,...")

    enable_diff = bool(args.diff_10k or args.dossier or args.llm_audit)
    payload = run_xray_analysis(
        ticker=target,
        peers_arg=args.peers,
        price_override=args.price,
        required_return_eq=args.required_return,
        required_return_ent=args.enterprise_return,
        gdp_growth=args.gdp_growth,
        risk_free_rate=args.risk_free_rate,
        forward_ni=args.forward_ni,
        consensus_eps=args.consensus_eps,
        short_interest_pct=args.short_interest_pct,
        borrow_fee_bps=args.borrow_fee_bps,
        max_loss_bps=args.max_loss_bps,
        use_ttm=args.use_ttm,
        ads_ratio=args.ads_ratio,
        skip_quote=args.no_quote,
        skip_10k=args.skip_10k,
        skip_form4=args.skip_form4,
        use_alt_data=args.alt_data or args.alt_data_all,
        alt_data_all=args.alt_data_all,
        diff_10k=enable_diff,
        proxy_audit=bool(args.proxy_audit or enable_diff),
        as_of_date=args.as_of,
        transcript_path=args.transcript,
        option_pv_b=args.option_pv_b,
        option_capex_b=args.option_capex_b,
        option_years=args.option_years,
        option_vol=args.option_vol,
        option_prob=args.option_prob,
        use_cache=not args.no_cache,
        cache_dir=DEFAULT_CACHE_DIR,
    )
    dossier_md = None
    redaction_map = None
    audit_res = None
    if args.dossier or args.llm_audit or args.dossier_out:
        dossier_md, redaction_map = build_interrogation_dossier_with_map(
            payload,
            payload["pro"].get("filing_diff"),
            payload["pro"].get("management_commentary"),
            blind_mode=args.blind_mode,
        )
        if args.dossier_out:
            out_p = Path(args.dossier_out).expanduser()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(dossier_md, encoding="utf-8")
        payload["interrogation_dossier"] = dossier_md
    if args.llm_audit and dossier_md is not None:
        audit_res = run_openai_compatible_audit(dossier_md, model=args.llm_model)
        if args.blind_mode and audit_res.get("analysis_markdown"):
            audit_res["analysis_markdown_blind"] = audit_res["analysis_markdown"]
            audit_res["analysis_markdown"] = unmask_blind_text(audit_res["analysis_markdown"], redaction_map)
        payload["llm_audit"] = audit_res

    if args.format == "json":
        sys.stdout.write(f"{json.dumps(payload, indent=2)}\n")
    elif args.llm_audit and audit_res is not None:
        sys.stdout.write(f"{dossier_md}\n")
        sys.stdout.write(f"\n---\n\n# Frontier Model Interrogation (`{audit_res['model']}`)\n\n")
        sys.stdout.write(f"{audit_res['analysis_markdown']}\n")
    elif args.dossier and dossier_md is not None:
        sys.stdout.write(f"{dossier_md}\n")
    else:
        sys.stdout.write(f"{format_xray_markdown(payload)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
