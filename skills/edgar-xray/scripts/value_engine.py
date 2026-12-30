#!/usr/bin/env python3
"""Deterministic Operating-vs-Financing valuation & public forensic engine (US equities)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, asdict
import json
import math
import statistics
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from edgar_client import (
    DEFAULT_CACHE_DIR,
    _parse_iso_date,
    extract_annual_series,
    extract_company_metadata,
    extract_sec_events,
    fetch_company_facts,
    fetch_cover_page_multiclass_shares,
    fetch_market_quote,
    fetch_submissions,
    filter_company_facts_as_of,
    filter_submissions_as_of,
    resolve_entity,
)


def _safe_div(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or abs(den) < 1e-9:
        return None
    return num / den


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _fmt_money(val: float | None) -> str:
    if val is None:
        return "N/A"
    sign = "-" if val < 0 else ""
    av = abs(val)
    if av >= 1e12:
        return f"{sign}${av / 1e12:.2f}T"
    if av >= 1e9:
        return f"{sign}${av / 1e9:.2f}B"
    if av >= 1e6:
        return f"{sign}${av / 1e6:.1f}M"
    if av >= 1e3:
        return f"{sign}${av / 1e3:.1f}K"
    return f"{sign}${av:,.0f}"


def _fmt_pct(val: float | None, decimals: int = 1) -> str:
    if val is None:
        return "N/A"
    return f"{val * 100:.{decimals}f}%"


def _fmt_num(val: float | None, decimals: int = 2) -> str:
    if val is None:
        return "N/A"
    return f"{val:.{decimals}f}"


def _fmt_ps(val: float | None) -> str:
    """Format per-share dollar amounts with sign before the dollar symbol."""
    if val is None:
        return "N/A"
    sign = "-" if val < 0 else ""
    return f"{sign}${abs(val):,.2f}"


def _fmt_mult(val: float | None, decimals: int = 2) -> str:
    """Format valuation or ratio multiples cleanly without 'N/Ax' glitches."""
    if val is None:
        return "N/A"
    return f"{val:.{decimals}f}x"


def _fmt_days(val: float | None, decimals: int = 1) -> str:
    """Format working-capital day metrics cleanly without 'N/Ad' glitches."""
    if val is None:
        return "N/A"
    return f"{val:.{decimals}f}d"


def _fmt_ps_sh(val: float | None) -> str:
    """Format per-share dollar figures with '/sh' suffix cleanly when present."""
    if val is None:
        return "N/A"
    return f"{_fmt_ps(val)}/sh"


@dataclass
class ReformulatedYear:
    fiscal_year: int
    period_end: str
    revenue: float | None
    gross_profit: float | None
    rd_expense: float | None
    sga_expense: float | None
    operating_income_gaap: float | None
    pretax_income: float | None
    tax_expense: float | None
    actual_etr: float | None
    abnormal_tax_flag: bool
    effective_tax_rate: float
    net_income: float
    core_normalized_ni: float | None
    interest_expense: float
    interest_income: float
    nfe: float
    oi: float
    core_nopat: float | None
    unusual_items_gap: float | None
    financial_assets: float
    financial_obligations: float
    nfo: float
    cse: float
    noa: float
    noa_regime: str
    roce: float | None
    rnoa: float | None
    opm: float | None
    ato: float | None
    flev: float | None
    nbc: float | None
    spread: float | None
    leverage_contribution: float | None
    ocf: float | None
    capex: float
    sbc: float
    fcf_operating_reinvest: float | None
    fcf_cash: float | None
    fcf_after_sbc: float | None
    sbc_pct_rev: float | None
    sbc_pct_ocf: float | None
    total_assets: float | None
    deferred_revenue_total: float
    operating_lease_liability: float
    operating_lease_basis: str
    identity_bs_error: float
    identity_is_error: float
    reoi: float | None = None
    operating_assets: float | None = None
    operating_liabilities: float | None = None
    ollev: float | None = None
    noa_float_class: str = "POSITIVE_NOA"
    float_value_created: float | None = None
    fcf_regime: str | None = None


def reformulate_statements(
    annual: list[dict],
    is_financial_sector: bool = False,
    required_return_ent: float = 0.08,
) -> list[ReformulatedYear]:
    """Perform Operating vs. Financing balance sheet and income statement reformulation."""
    rows: list[ReformulatedYear] = []
    prev_noa: float | None = None
    prev_cse: float | None = None
    prev_nfo: float | None = None

    for rec in annual:
        rev = rec.get("revenue")
        gp = rec.get("gross_profit")
        rd = rec.get("rd_expense")
        sga = rec.get("sga_expense")
        op_inc = rec.get("operating_income")
        pretax = rec.get("pretax_income")
        tax = rec.get("tax_expense")
        ni = rec.get("net_income") if rec.get("net_income") is not None else 0.0

        actual_etr = (tax / pretax) if (pretax is not None and abs(pretax) > 1e-6 and tax is not None) else None
        abnormal_tax_flag = bool(
            pretax is not None and pretax > 0 and actual_etr is not None and (actual_etr < 0.05 or actual_etr > 0.35)
        )
        etr = 0.21
        if pretax is not None and pretax > 0 and tax is not None:
            etr = _clamp(tax / pretax, 0.0, 0.35)

        int_exp = rec.get("interest_expense") or 0.0
        int_inc = rec.get("interest_income") or 0.0
        nfe = (int_exp - int_inc) * (1.0 - etr)
        oi = ni + nfe

        core_nopat = op_inc * (1.0 - etr) if op_inc is not None else None
        unusual_gap = (oi - core_nopat) if core_nopat is not None else None

        core_normalized_ni = None
        if op_inc is not None:
            pretax_core = op_inc - (int_exp - int_inc)
            norm_rate = 0.21 if (abnormal_tax_flag or actual_etr is None) else etr
            core_normalized_ni = pretax_core * (1.0 - norm_rate) if pretax_core > 0 else pretax_core

        fa = rec.get("financial_assets") or 0.0
        pref_tag = (rec.get("_provenance") or {}).get("preferred_stock", "")
        pref_val = rec.get("preferred_stock") or 0.0
        total_eq = rec.get("equity") if rec.get("equity") is not None else 0.0

        if "TemporaryEquity" in pref_tag:
            # Mezzanine/temporary equity sits outside StockholdersEquity
            cse = total_eq
        else:
            cse = total_eq - pref_val

        fo = (rec.get("total_debt") or 0.0) + pref_val
        nfo = fo - fa
        noa = cse + nfo

        avg_cse = 0.5 * (prev_cse + cse) if prev_cse is not None else cse
        avg_noa = 0.5 * (prev_noa + noa) if prev_noa is not None else noa
        avg_nfo = 0.5 * (prev_nfo + nfo) if prev_nfo is not None else nfo

        if is_financial_sector:
            noa_regime = "FINANCIAL_SECTOR_EXCLUDED"
            roce = _safe_div(ni, avg_cse) if avg_cse > 0 else None
            rnoa = None
            opm = None
            ato = None
            flev = None
            nbc = None
            spread = None
            lev_contrib = None
        else:
            noa_regime = "NEGATIVE_OR_DEMINIMIS" if avg_noa <= 0 else "POSITIVE"
            roce = _safe_div(ni, avg_cse) if avg_cse > 0 else None
            rnoa = _safe_div(oi, avg_noa) if avg_noa > 0 else None
            opm = _safe_div(oi, rev) if (rev is not None and rev > 0) else None
            ato = _safe_div(rev, avg_noa) if (rev is not None and avg_noa > 0) else None
            flev = _safe_div(avg_nfo, avg_cse) if avg_cse > 0 else None
            if avg_cse > 0 and abs(avg_nfo) >= 0.05 * abs(avg_cse):
                nbc = _safe_div(nfe, avg_nfo)
            else:
                nbc = None
            spread = (rnoa - nbc) if (rnoa is not None and nbc is not None) else None
            lev_contrib = (flev * spread) if (flev is not None and spread is not None) else None

        ocf = rec.get("ocf")
        capex = abs(rec.get("capex") or 0.0)
        sbc = rec.get("sbc") or 0.0
        fcf_operating_reinvest = (oi - (noa - prev_noa)) if prev_noa is not None else None
        reoi_val = (oi - required_return_ent * prev_noa) if (not is_financial_sector and prev_noa is not None) else None

        ta_val = rec.get("total_assets")
        op_assets = (ta_val - fa) if ta_val is not None else None
        op_liab = (op_assets - noa) if op_assets is not None else None
        if is_financial_sector:
            ollev_val = None
            float_class = "FINANCIAL_SECTOR_EXCLUDED"
            float_val_created = None
        else:
            if op_liab is not None and noa > 0:
                ollev_val = _safe_div(op_liab, noa)
            elif op_liab is not None and op_assets is not None and op_assets > 0:
                ollev_val = _safe_div(op_liab, op_assets)
            else:
                ollev_val = None
            if noa < 0:
                float_class = "NEGATIVE_NOA_QUALITY_FLOAT" if oi > 0 else "NEGATIVE_NOA_DISTRESSED"
            else:
                float_class = "POSITIVE_NOA"
            float_val_created = (-required_return_ent * prev_noa) if (prev_noa is not None and prev_noa < 0) else None

        fcf_regime_val = None
        if not is_financial_sector and fcf_operating_reinvest is not None:
            if fcf_operating_reinvest < 0:
                if oi > 0 and rnoa is not None and rnoa > required_return_ent:
                    fcf_regime_val = "HIGH_RNOA_REINVESTMENT_BURN"
                else:
                    fcf_regime_val = "LOW_RETURN_OR_OPERATING_CASH_BURN"
            elif oi > 0 and prev_noa is not None and (noa - prev_noa) < -0.05 * max(1.0, abs(prev_noa)):
                fcf_regime_val = "LIQUIDATION_BOOSTED_FCF"
            else:
                fcf_regime_val = "ORGANIC_POSITIVE_FCF"

        fcf_cash = (ocf - capex) if ocf is not None else None
        fcf_after_sbc = (fcf_cash - sbc) if fcf_cash is not None else None
        sbc_pct_rev = _safe_div(sbc, rev) if (rev is not None and rev > 0) else None
        sbc_pct_ocf = _safe_div(sbc, ocf) if (ocf is not None and ocf > 0) else None

        rows.append(
            ReformulatedYear(
                fiscal_year=int(rec["fiscal_year"]),
                period_end=str(rec["period_end"]),
                revenue=rev,
                gross_profit=gp,
                rd_expense=rd,
                sga_expense=sga,
                operating_income_gaap=op_inc,
                pretax_income=pretax,
                tax_expense=tax,
                actual_etr=actual_etr,
                abnormal_tax_flag=abnormal_tax_flag,
                effective_tax_rate=etr,
                net_income=ni,
                core_normalized_ni=core_normalized_ni,
                interest_expense=int_exp,
                interest_income=int_inc,
                nfe=nfe,
                oi=oi,
                core_nopat=core_nopat,
                unusual_items_gap=unusual_gap,
                financial_assets=fa,
                financial_obligations=fo,
                nfo=nfo,
                cse=cse,
                noa=noa,
                noa_regime=noa_regime,
                roce=roce,
                rnoa=rnoa,
                opm=opm,
                ato=ato,
                flev=flev,
                nbc=nbc,
                spread=spread,
                leverage_contribution=lev_contrib,
                ocf=ocf,
                capex=capex,
                sbc=sbc,
                fcf_operating_reinvest=fcf_operating_reinvest,
                fcf_cash=fcf_cash,
                fcf_after_sbc=fcf_after_sbc,
                sbc_pct_rev=sbc_pct_rev,
                sbc_pct_ocf=sbc_pct_ocf,
                total_assets=rec.get("total_assets"),
                deferred_revenue_total=rec.get("deferred_revenue_total") or 0.0,
                operating_lease_liability=rec.get("operating_lease_liability") or 0.0,
                operating_lease_basis=rec.get("operating_lease_basis") or "none",
                identity_bs_error=noa - (cse + nfo),
                identity_is_error=oi - nfe - ni,
                reoi=reoi_val,
                operating_assets=op_assets,
                operating_liabilities=op_liab,
                ollev=ollev_val,
                noa_float_class=float_class,
                float_value_created=float_val_created,
                fcf_regime=fcf_regime_val,
            )
        )
        prev_noa, prev_cse, prev_nfo = noa, cse, nfo

    return rows


def _solve_fade_weight(
    b0: float,
    re1: float,
    market_cap: float,
    r_e: float,
    g_gdp: float,
    g_init: float | None,
    hist_rev_cagr: float | None = None,
) -> dict | None:
    """Solve for market-implied competitive advantage fade weight w (g_{t+1} = w*g_t + (1-w)*g_gdp)."""
    if b0 <= 0 or re1 <= 0 or r_e <= g_gdp or g_init is None or g_init <= g_gdp + 0.002:
        return None
    target_pv = market_cap - b0
    if target_pv <= 0:
        return None

    lo_start = min(0.35, g_init + 0.03)
    if hist_rev_cagr is not None and hist_rev_cagr > g_init + 0.01:
        g_start = _clamp(hist_rev_cagr, lo_start, 0.35)
    else:
        g_start = _clamp(max(0.15, g_init + 0.06), 0.15, 0.35)

    def _pv_for_w(w: float) -> float:
        re = re1
        g_curr = g_start
        pv = re / (1.0 + r_e)
        for t in range(2, 41):
            g_curr = w * g_curr + (1.0 - w) * g_gdp
            re = re * (1.0 + g_curr)
            pv += re / ((1.0 + r_e) ** t)
        tv = (re * (1.0 + g_gdp)) / (r_e - g_gdp)
        return pv + tv / ((1.0 + r_e) ** 40)

    if _pv_for_w(0.0) >= target_pv:
        return {
            "w": 0.0,
            "g_start": g_start,
            "half_life_years": 0.0,
            "capped": False,
            "note": "Market price sits at or below immediate-fade GDP benchmark.",
        }
    if _pv_for_w(0.995) < target_pv:
        return {
            "w": 0.995,
            "g_start": g_start,
            "half_life_years": None,
            "capped": True,
            "note": "Market price implies near-permanent excess growth (>40Y) above starting growth rate.",
        }

    lo, hi = 0.0, 0.995
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if _pv_for_w(mid) < target_pv:
            lo = mid
        else:
            hi = mid
    w_sol = 0.5 * (lo + hi)
    half_life = math.log(0.5) / math.log(w_sol) if 0.0 < w_sol < 1.0 else 0.0
    return {
        "w": w_sol,
        "g_start": g_start,
        "half_life_years": half_life,
        "capped": False,
        "note": None,
    }


def compute_valuation_anchor(
    latest_rec: dict,
    latest_ref: ReformulatedYear,
    latest_shares: dict | None,
    price: float | None,
    required_return_eq: float = 0.09,
    required_return_ent: float = 0.08,
    gdp_growth: float = 0.04,
    forward_ni: float | None = None,
    ttm_snapshot: dict | None = None,
    use_ttm: bool = False,
    ads_ratio: float = 1.0,
    risk_free_rate: float = 0.043,
    hist_rev_cagr: float | None = None,
    prior_rec: dict | None = None,
    prior_ref: ReformulatedYear | None = None,
    quote_splits: list[dict] | None = None,
    consensus_eps: float | None = None,
) -> dict:
    """Compute No-Growth Anchor, Implied Residual Earnings Growth, and CAPM-free r(g) curve."""
    if latest_shares and latest_shares.get("stale_shares_rejected"):
        return {
            "available": False,
            "reason": latest_shares.get("shares_warning") or "Stale/dimensional XBRL share count rejected.",
        }

    shares_out = latest_shares["val"] if latest_shares else None
    shares_src = latest_shares["source"] if latest_shares else None
    if shares_out is None:
        shares_out = latest_rec.get("shares_diluted") or latest_rec.get("shares_basic")
        shares_src = "annual_xbrl_fallback"

    diluted_shares = latest_rec.get("shares_diluted")
    basic_shares = latest_rec.get("shares_basic")

    if quote_splits and latest_shares and latest_shares.get("filed") and shares_out is not None:
        sh_filed_dt = _parse_iso_date(latest_shares["filed"])
        if sh_filed_dt is not None:
            post_filing_factor = 1.0
            for sp in quote_splits:
                sp_dt = _parse_iso_date(str(sp.get("date") or ""))
                if sp_dt is not None and sp_dt > sh_filed_dt:
                    post_filing_factor *= float(sp.get("ratio") or 1.0)
            if abs(post_filing_factor - 1.0) > 1e-6:
                raw_sh_before = shares_out
                shares_out *= post_filing_factor
                if diluted_shares and 0.3 * raw_sh_before <= diluted_shares <= 3.0 * raw_sh_before:
                    diluted_shares *= post_filing_factor
                if basic_shares and 0.3 * raw_sh_before <= basic_shares <= 3.0 * raw_sh_before:
                    basic_shares *= post_filing_factor
                if shares_src:
                    shares_src = f"{shares_src} (split-adjusted {post_filing_factor:g}x)"

    if ads_ratio and ads_ratio > 0 and ads_ratio != 1.0:
        if shares_out is not None:
            shares_out = shares_out / ads_ratio
        if diluted_shares is not None:
            diluted_shares = diluted_shares / ads_ratio
        if basic_shares is not None:
            basic_shares = basic_shares / ads_ratio
        if shares_src:
            shares_src = f"{shares_src} (ADS-adjusted {ads_ratio:g}:1)"

    if price is None or shares_out is None or shares_out <= 0:
        return {
            "available": False,
            "reason": "Missing live market price or common shares outstanding.",
        }

    market_cap = price * shares_out
    valid_diluted = bool(diluted_shares and 0.5 * shares_out <= diluted_shares <= 3.0 * shares_out)
    diluted_mkt_cap = (
        price * diluted_shares if (valid_diluted and diluted_shares > shares_out) else None
    )
    b0 = latest_ref.cse
    if b0 > 1_000_000_000.0 and market_cap < 0.01 * b0 and latest_ref.net_income > 0 and (market_cap / latest_ref.net_income) < 0.25:
        return {
            "available": False,
            "reason": (
                f"Dual-class or share-class mismatch guardrail triggered: implied Market Cap ({_fmt_money(market_cap)}) "
                f"is <1% of Book Equity ({_fmt_money(b0)}) and <0.25x Net Income; verify multi-class share count."
            ),
        }
    noa0 = latest_ref.noa
    nfo0 = latest_ref.nfo
    p_noa = market_cap + nfo0

    if forward_ni is not None:
        e1 = forward_ni
        e1_source = "user_supplied_forward_ni"
    elif use_ttm and ttm_snapshot and ttm_snapshot.get("available") and ttm_snapshot.get("ttm_net_income") is not None:
        e1 = float(ttm_snapshot["ttm_net_income"])
        e1_source = f"TTM_ending_{ttm_snapshot['latest_q_end']}"
    else:
        e1 = latest_ref.net_income
        e1_source = f"FY{latest_ref.fiscal_year}_GAAP_net_income"
    oi1 = e1 + latest_ref.nfe

    re1 = e1 - required_return_eq * b0
    reoi1 = oi1 - required_return_ent * noa0

    b_p = _safe_div(b0, market_cap)
    p_b = _safe_div(market_cap, b0) if b0 > 0 else None
    e_p = _safe_div(e1, market_cap)
    p_e = _safe_div(market_cap, e1) if e1 > 0 else None

    enterprise_p_b = _safe_div(p_noa, noa0) if (noa0 > 0 and p_noa > 0) else None
    enterprise_p_e = _safe_div(p_noa, oi1) if (oi1 > 0 and p_noa > 0) else None
    earnings_leverage_nfe_ni = _safe_div(latest_ref.nfe, abs(latest_ref.net_income)) if abs(latest_ref.net_income) > 1e-6 else None
    inv_nbc = _safe_div(1.0, latest_ref.nbc) if (latest_ref.nbc is not None and latest_ref.nbc > 1e-4) else None
    inv_nbc_str = f" (exact threshold 1/NBC = {inv_nbc:.1f}x)" if inv_nbc is not None else ""
    leverage_pe_note = None
    if p_e is not None and enterprise_p_e is not None:
        if p_e < enterprise_p_e * 0.85 and nfo0 > 0:
            leverage_pe_note = f"Positive net debt lowers Levered P/E vs. Enterprise P/E{inv_nbc_str} — verify leverage is not masking a higher business multiple."
        elif p_e > enterprise_p_e * 1.15 and nfo0 < 0:
            leverage_pe_note = f"Net cash cushion elevates Levered P/E above Enterprise P/E{inv_nbc_str} — operating business trades cheaper ex-cash."
        elif inv_nbc is not None and nfo0 > 0:
            if enterprise_p_e < inv_nbc:
                leverage_pe_note = f"Enterprise P/E ({enterprise_p_e:.1f}x) < 1/NBC ({inv_nbc:.1f}x): favorable leverage lowers Levered P/E to {p_e:.1f}x."
            else:
                leverage_pe_note = f"Enterprise P/E ({enterprise_p_e:.1f}x) > 1/NBC ({inv_nbc:.1f}x): leverage raises Levered P/E to {p_e:.1f}x."

    leverage_growth_decomp = {"available": False}
    if prior_ref is not None and prior_ref.net_income > 0 and prior_ref.oi > 0:
        ni_yoy = (latest_ref.net_income - prior_ref.net_income) / prior_ref.net_income
        oi_yoy = (latest_ref.oi - prior_ref.oi) / prior_ref.oi
        leverage_growth_decomp = {
            "available": True,
            "net_income_yoy": ni_yoy,
            "operating_income_yoy": oi_yoy,
            "leverage_growth_boost": ni_yoy - oi_yoy,
        }

    # Unlevered Enterprise No-Growth Equity Anchor (values net cash/debt 1:1 & holds when B_0 <= 0 or NOA_0 <= 0)
    v_ops_no_growth = _safe_div(oi1, required_return_ent)
    v_no_growth_unlevered = (v_ops_no_growth - nfo0) if v_ops_no_growth is not None else None
    v_no_growth_unlevered_ps = _safe_div(v_no_growth_unlevered, shares_out)
    speculation_weight_unlevered_pct = _safe_div(market_cap - v_no_growth_unlevered, market_cap) if v_no_growth_unlevered is not None else None

    normal_pe = _safe_div(1.0, required_return_eq)
    aeg_analysis: dict = {"available": False, "normal_pe": normal_pe}
    if prior_rec is not None and prior_ref is not None and prior_ref.net_income > 0:
        prior_div = abs(prior_rec.get("dividends_paid") or 0.0)
        cum_div_e = latest_ref.net_income + required_return_eq * prior_div
        cum_div_growth = (cum_div_e / prior_ref.net_income) - 1.0
        aeg_latest = cum_div_e - (1.0 + required_return_eq) * prior_ref.net_income
        aeg_below_hurdle_trap = bool(latest_ref.net_income > prior_ref.net_income and aeg_latest < 0.0)
        aeg_analysis = {
            "available": True,
            "normal_pe": normal_pe,
            "prior_dividend_used": prior_div,
            "cum_div_earnings_growth": cum_div_growth,
            "aeg_latest": aeg_latest,
            "aeg_below_hurdle_trap": aeg_below_hurdle_trap,
        }

    no_growth_ent_return = _safe_div(oi1, p_noa) if p_noa > 0 else None
    bond_floor_rate = max(risk_free_rate, latest_ref.nbc or 0.0)
    below_bond_floor_flag = bool(no_growth_ent_return is not None and no_growth_ent_return < bond_floor_rate)

    dilution_overhang_pct = (
        _safe_div(diluted_shares - basic_shares, basic_shares)
        if (diluted_shares and basic_shares and basic_shares > 0 and diluted_shares > basic_shares)
        else 0.0
    )
    convertible_debt = latest_rec.get("convertible_debt")
    convertible_pct_mktcap = _safe_div(convertible_debt, market_cap) if (convertible_debt and market_cap > 0) else None

    v_no_growth = b0 + (re1 / required_return_eq)  # equals e1 / required_return_eq
    v_no_growth_ps = _safe_div(v_no_growth, shares_out)
    speculation_pct = _safe_div(market_cap - v_no_growth, market_cap)
    price_blocks = {
        "book_value_ps": _safe_div(b0, shares_out),
        "short_term_earnings_anchor_ps": _safe_div(v_no_growth - b0, shares_out),
        "speculative_growth_ps": _safe_div(market_cap - v_no_growth, shares_out),
    }

    v_gdp = None
    v_gdp_ps = None
    if b0 > 0 and re1 > 0 and required_return_eq > gdp_growth:
        v_gdp = b0 + re1 / (required_return_eq - gdp_growth)
        v_gdp_ps = _safe_div(v_gdp, shares_out)
    elif e1 > 0 and b0 > 0 and re1 <= 0:
        # Negative current residual earnings at r_E: no positive perpetuity premium over book at constant ROCE<r
        v_gdp = v_no_growth
        v_gdp_ps = v_no_growth_ps

    v_risky_growth = None
    v_risky_growth_ps = None
    if b0 > 0 and re1 > 0 and risk_free_rate > 0:
        v_risky_growth = b0 + (re1 / risk_free_rate)
        v_risky_growth_ps = _safe_div(v_risky_growth, shares_out)

    g_noa_implied = None
    if noa0 > 0 and p_noa > noa0 and reoi1 > 0:
        g_noa_implied = required_return_ent - (reoi1 / (p_noa - noa0))

    # Reverse-engineer implied residual earnings growth (guarded cleanly when B_0 <= 0)
    g_implied = None
    g_implied_note = None
    if b0 <= 0:
        g_implied_note = (
            f"Negative/zero book equity B_0 ({_fmt_money(b0)}) from buybacks or accumulated deficits; "
            f"equity g_implied is undefined — anchor on Enterprise g_NOA_implied ({_fmt_pct(g_noa_implied, 2)}) and r_F(g)."
        )
    elif market_cap <= b0:
        g_implied_note = "Market price is at or below book value (MarketCap <= B_0); negative growth or distressed discount priced in."
    elif re1 <= 0:
        g_implied_note = (
            f"Year-1 Residual Earnings RE_1 ({_fmt_money(re1)}) <= 0 at r_E={required_return_eq:.1%}; "
            "equity valuation rides on improving future profitability/margin expansion rather than steady RE growth."
        )
    else:
        g_implied = required_return_eq - (re1 / (market_cap - b0))

    competitive_fade = _solve_fade_weight(
        b0=b0,
        re1=re1,
        market_cap=market_cap,
        r_e=required_return_eq,
        g_gdp=gdp_growth,
        g_init=g_implied,
        hist_rev_cagr=hist_rev_cagr,
    )

    # Core-Normalized side-by-side anchor when tax windfall or big unusual gap distorts GAAP NI
    core_norm_val = None
    unusual_share = (
        abs(latest_ref.unusual_items_gap) / abs(latest_ref.oi)
        if (latest_ref.unusual_items_gap is not None and abs(latest_ref.oi) > 1e-6)
        else 0.0
    )
    if (
        forward_ni is None
        and not use_ttm
        and latest_ref.core_normalized_ni is not None
        and (latest_ref.abnormal_tax_flag or unusual_share > 0.20)
    ):
        e_norm = latest_ref.core_normalized_ni
        re_norm = e_norm - required_return_eq * b0
        v_ng_norm = e_norm / required_return_eq
        g_norm = (
            required_return_eq - (re_norm / (market_cap - b0))
            if (b0 > 0 and market_cap > b0 and re_norm > 0)
            else None
        )
        core_norm_val = {
            "core_normalized_ni": e_norm,
            "p_e_normalized": _safe_div(market_cap, e_norm) if e_norm > 0 else None,
            "e_p_normalized": _safe_div(e_norm, market_cap),
            "v_no_growth_normalized": v_ng_norm,
            "v_no_growth_per_share_normalized": _safe_div(v_ng_norm, shares_out),
            "speculation_weight_normalized": _safe_div(market_cap - v_ng_norm, market_cap),
            "g_implied_normalized": g_norm,
            "reason": (
                f"Abnormal ETR ({latest_ref.actual_etr:.1%})"
                if latest_ref.abnormal_tax_flag
                else f"Non-operating gap ({unusual_share:.0%} of |OI|)"
            ),
        }

    # Implied 5-year Earnings & EPS growth path
    implied_eps_path: list[dict] = []
    if g_implied is not None and -0.50 < g_implied < required_return_eq:
        div_paid = abs(latest_rec.get("dividends_paid") or 0.0)
        payout = _clamp(div_paid / e1, 0.0, 0.90) if e1 > 0 else 0.0
        b_curr = b0
        re_curr = re1
        e_prev = e1
        for yr_idx in range(1, 6):
            if yr_idx == 1:
                implied_eps_path.append(
                    {
                        "year_offset": 1,
                        "book_start": b_curr,
                        "residual_earnings": re_curr,
                        "implied_earnings": e_prev,
                        "implied_eps": e_prev / shares_out,
                        "yoy_growth": None,
                    }
                )
                b_next = b_curr + e_prev * (1.0 - payout)
                b_curr = b_next
            else:
                re_curr = re_curr * (1.0 + g_implied)
                e_curr = required_return_eq * b_curr + re_curr
                yoy = _safe_div(e_curr - e_prev, abs(e_prev))
                implied_eps_path.append(
                    {
                        "year_offset": yr_idx,
                        "book_start": b_curr,
                        "residual_earnings": re_curr,
                        "implied_earnings": e_curr,
                        "implied_eps": e_curr / shares_out,
                        "yoy_growth": yoy,
                    }
                )
                b_curr = b_curr + e_curr * (1.0 - payout)
                e_prev = e_curr

    # CAPM-Free Expected Return Curve r_E(g) & r_F(g)
    r_curve: list[dict] = []
    slope_eq = 1.0 - (b_p or 0.0)
    slope_ent = (1.0 - (noa0 / p_noa)) if (p_noa > 0) else None
    for g_bp in range(-300, 800, 100):
        g_rate = g_bp / 10000.0
        r_eq = (e_p or 0.0) + slope_eq * g_rate
        r_ent = (_safe_div(oi1, p_noa) + slope_ent * g_rate) if (p_noa > 0 and slope_ent is not None) else None
        r_curve.append({"g": g_rate, "r_E": r_eq, "r_F": r_ent})

    # E/P x B/P Quadrant classification (Levered + Unlevered Enterprise)
    if e_p is None or b_p is None:
        quadrant = "Unclassified / Negative Book Value"
    elif e_p >= 0.06 and b_p >= 0.45:
        quadrant = "Deep Value / High Fundamental Anchor (High E/P, High B/P)"
    elif e_p >= 0.06 and b_p < 0.45:
        quadrant = "Conservative-Accounting Value or Cyclical Peak (High E/P, Low B/P)"
    elif e_p < 0.06 and b_p >= 0.45:
        quadrant = "Depressed-Earnings / Risky Turnaround Growth (Low E/P, High B/P)"
    else:
        quadrant = "High-Speculation Priced Growth (Low E/P, Low B/P)"

    ent_e_p = no_growth_ent_return
    ent_b_p = _safe_div(noa0, p_noa) if (noa0 > 0 and p_noa > 0) else None
    if ent_e_p is None or ent_b_p is None:
        enterprise_quadrant = "Unclassified / Negative or Non-Positive NOA"
    elif ent_e_p >= 0.06 and ent_b_p >= 0.45:
        enterprise_quadrant = "Unlevered Deep Value (High Ent E/P, High NOA/P_NOA)"
    elif ent_e_p >= 0.06 and ent_b_p < 0.45:
        enterprise_quadrant = "Unlevered High-ROA Franchise (High Ent E/P, Low NOA/P_NOA)"
    elif ent_e_p < 0.06 and ent_b_p >= 0.45:
        enterprise_quadrant = "Unlevered Low-Return / Asset-Heavy Growth Risk (Low Ent E/P, High NOA/P_NOA)"
    else:
        enterprise_quadrant = "Unlevered High-Speculation Enterprise Growth (Low Ent E/P, Low NOA/P_NOA)"

    street_consensus: dict = {"available": False}
    if consensus_eps is not None and consensus_eps > 0 and shares_out > 0:
        cons_fwd_ni = float(consensus_eps) * shares_out
        cons_pe = _safe_div(price, float(consensus_eps))
        cons_vs_aud = (
            _safe_div(cons_fwd_ni - e1, abs(e1))
            if abs(e1) > 1e-6
            else None
        )
        cons_re1 = cons_fwd_ni - required_return_eq * b0
        cons_g_imp = (
            required_return_eq - (cons_re1 / (market_cap - b0))
            if (b0 > 0 and market_cap > b0 and cons_re1 > 0)
            else None
        )
        street_consensus = {
            "available": True,
            "consensus_eps": float(consensus_eps),
            "consensus_forward_ni": cons_fwd_ni,
            "consensus_pe": cons_pe,
            "consensus_vs_audited_ni_pct": cons_vs_aud,
            "consensus_g_implied": cons_g_imp,
        }

    return {
        "available": True,
        "price": price,
        "shares_outstanding": shares_out,
        "shares_source": shares_src,
        "diluted_shares": diluted_shares,
        "market_cap": market_cap,
        "diluted_market_cap": diluted_mkt_cap,
        "enterprise_p_noa": p_noa,
        "b0": b0,
        "noa0": noa0,
        "nfo0": nfo0,
        "e1": e1,
        "e1_source": e1_source,
        "oi1": oi1,
        "re1": re1,
        "reoi1": reoi1,
        "required_return_eq": required_return_eq,
        "required_return_ent": required_return_ent,
        "gdp_growth_anchor": gdp_growth,
        "b_p": b_p,
        "p_b": p_b,
        "e_p": e_p,
        "p_e": p_e,
        "enterprise_p_b": enterprise_p_b,
        "enterprise_p_e": enterprise_p_e,
        "earnings_leverage_nfe_ni": earnings_leverage_nfe_ni,
        "leverage_pe_note": leverage_pe_note,
        "dilution_overhang_pct": dilution_overhang_pct,
        "convertible_debt": convertible_debt,
        "convertible_pct_mktcap": convertible_pct_mktcap,
        "v_no_growth": v_no_growth,
        "v_no_growth_per_share": v_no_growth_ps,
        "speculation_weight_pct": speculation_pct,
        "v_no_growth_unlevered": v_no_growth_unlevered,
        "v_no_growth_unlevered_per_share": v_no_growth_unlevered_ps,
        "speculation_weight_unlevered_pct": speculation_weight_unlevered_pct,
        "price_blocks": price_blocks,
        "aeg_analysis": aeg_analysis,
        "leverage_growth_decomp": leverage_growth_decomp,
        "no_growth_enterprise_return": no_growth_ent_return,
        "bond_floor_rate": bond_floor_rate,
        "below_bond_floor_flag": below_bond_floor_flag,
        "enterprise_quadrant": enterprise_quadrant,
        "v_gdp": v_gdp,
        "v_gdp_per_share": v_gdp_ps,
        "risk_free_rate": risk_free_rate,
        "v_risky_growth": v_risky_growth,
        "v_risky_growth_per_share": v_risky_growth_ps,
        "g_implied": g_implied,
        "g_implied_note": g_implied_note,
        "g_noa_implied": g_noa_implied,
        "competitive_fade": competitive_fade,
        "implied_eps_path": implied_eps_path,
        "no_growth_return_r0": e_p,
        "slope_equity_1_minus_bp": slope_eq,
        "slope_enterprise_1_minus_noap": slope_ent,
        "r_curve": r_curve,
        "quadrant": quadrant,
        "core_normalized": core_norm_val,
        "street_consensus": street_consensus,
    }


def compute_forensic_screen(
    annual: list[dict],
    ref_rows: list[ReformulatedYear],
    valuation: dict,
    is_financial_sector: bool = False,
    sic_int: int | None = None,
) -> dict:
    """Run Beneish M-Score, Montier C-Score, Altman Z/Z'', Sloan/Operating Accruals, and WC diagnostics."""
    if is_financial_sector:
        return {
            "available": False,
            "reason": "Excluded for Financial Sector (SIC 6000-6999): Beneish M, Montier C, and Altman Z do not apply to banks/insurers.",
            "altman": {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."},
        }
    if len(annual) < 2:
        return {"available": False, "reason": "Need at least 2 annual periods for forensic comparisons."}

    t = annual[-1]
    t1 = annual[-2]
    rt = ref_rows[-1]
    rt1 = ref_rows[-2]

    # 1. Beneish M-Score
    defaults_used: list[str] = []

    def _ratio_pair(num_t, den_t, num_t1, den_t1, name: str, default: float = 1.0) -> float:
        r_t = _safe_div(num_t, den_t)
        r_t1 = _safe_div(num_t1, den_t1)
        if r_t is None or r_t1 is None or abs(r_t1) < 1e-9:
            defaults_used.append(name)
            return default
        return r_t / r_t1

    dsri = _ratio_pair(t.get("receivables"), t.get("revenue"), t1.get("receivables"), t1.get("revenue"), "DSRI")
    gm_pct_t = _safe_div(t.get("gross_profit"), t.get("revenue"))
    gm_pct_t1 = _safe_div(t1.get("gross_profit"), t1.get("revenue"))
    if gm_pct_t is None or gm_pct_t1 is None or gm_pct_t <= 0:
        gmi = 1.0
        defaults_used.append("GMI")
    else:
        gmi = gm_pct_t1 / gm_pct_t

    def _non_current_soft_share(r: dict) -> float | None:
        ta = r.get("total_assets")
        ca = r.get("current_assets")
        ppe = r.get("ppe_net") or 0.0
        if ta is None or ca is None or ta <= 0:
            return None
        return max(0.0, 1.0 - (ca + ppe) / ta)

    aq_t = _non_current_soft_share(t)
    aq_t1 = _non_current_soft_share(t1)
    if aq_t is None or aq_t1 is None or aq_t1 <= 0:
        aqi = 1.0
        defaults_used.append("AQI")
    else:
        aqi = aq_t / aq_t1

    sgi_raw = _safe_div(t.get("revenue"), t1.get("revenue"))
    if sgi_raw is None:
        sgi = 1.0
        defaults_used.append("SGI")
    else:
        sgi = sgi_raw

    def _dep_rate(r: dict) -> float | None:
        da = r.get("da")
        ppe = r.get("ppe_net")
        if da is None or ppe is None or (da + ppe) <= 0:
            return None
        return da / (da + ppe)

    dr_t = _dep_rate(t)
    dr_t1 = _dep_rate(t1)
    if dr_t is None or dr_t1 is None or dr_t <= 0:
        depi = 1.0
        defaults_used.append("DEPI")
    else:
        depi = dr_t1 / dr_t

    sgai = _ratio_pair(t.get("sga_expense"), t.get("revenue"), t1.get("sga_expense"), t1.get("revenue"), "SGAI")

    def _lev_ratio(r: dict) -> float | None:
        ta = r.get("total_assets")
        cl = r.get("current_liabilities") or 0.0
        ltd = r.get("lt_debt_clean") or 0.0
        if ta is None or ta <= 0:
            return None
        return (cl + ltd) / ta

    lv_t = _lev_ratio(t)
    lv_t1 = _lev_ratio(t1)
    if lv_t is None or lv_t1 is None or lv_t1 <= 0:
        lvgi = 1.0
        defaults_used.append("LVGI")
    else:
        lvgi = lv_t / lv_t1

    tata = _safe_div((rt.net_income - (t.get("ocf") or 0.0)), t.get("total_assets"))
    if tata is None or t.get("ocf") is None:
        tata = 0.0
        defaults_used.append("TATA")

    m_score = (
        -4.84
        + 0.920 * dsri
        + 0.528 * gmi
        + 0.404 * aqi
        + 0.892 * sgi
        + 0.115 * depi
        - 0.172 * sgai
        + 4.679 * tata
        - 0.327 * lvgi
    )

    # 2. Montier C-Score (0 to 6)
    c_flags: dict[str, bool] = {}
    c_flags["c1_ni_exceeds_ocf"] = bool(t.get("ocf") is not None and rt.net_income > t["ocf"])

    dso_t = _safe_div((t.get("receivables") or 0.0) * 365.0, t.get("revenue")) if t.get("receivables") is not None else None
    dso_t1 = _safe_div((t1.get("receivables") or 0.0) * 365.0, t1.get("revenue")) if t1.get("receivables") is not None else None
    c_flags["c2_dso_increasing"] = bool(dso_t is not None and dso_t1 is not None and dso_t > dso_t1 + 0.5)

    dsi_t = (
        _safe_div((t.get("inventory") or 0.0) * 365.0, t.get("cogs"))
        if (t.get("inventory") is not None and (t.get("cogs") or 0) > 0)
        else None
    )
    dsi_t1 = (
        _safe_div((t1.get("inventory") or 0.0) * 365.0, t1.get("cogs"))
        if (t1.get("inventory") is not None and (t1.get("cogs") or 0) > 0)
        else None
    )
    c_flags["c3_dsi_increasing"] = bool(dsi_t is not None and dsi_t1 is not None and dsi_t > dsi_t1 + 0.5)

    def _other_ca_ratio(r: dict) -> float | None:
        ca, ta = r.get("current_assets"), r.get("total_assets")
        if ta is None or ta <= 0:
            return None
        if r.get("prepaid_other_ca") is not None:
            return max(0.0, r["prepaid_other_ca"]) / ta
        if ca is None:
            return None
        other_ca = max(0.0, ca - (r.get("financial_assets") or 0.0) - (r.get("receivables") or 0.0) - (r.get("inventory") or 0.0))
        return other_ca / ta

    oca_t = _other_ca_ratio(t)
    oca_t1 = _other_ca_ratio(t1)
    c_flags["c4_other_ca_rising"] = bool(oca_t is not None and oca_t1 is not None and oca_t > oca_t1 + 0.005)
    c_flags["c5_depreciation_rate_falling"] = bool(dr_t is not None and dr_t1 is not None and dr_t < dr_t1)
    asset_growth = _safe_div((t.get("total_assets") or 0) - (t1.get("total_assets") or 0), t1.get("total_assets"))
    c_flags["c6_high_asset_growth_gt_10pct"] = bool(asset_growth is not None and asset_growth > 0.10)
    montier_score = sum(1 for v in c_flags.values() if v)

    # 3. Altman Z / Z'' Score
    altman: dict = {"available": False}
    ta = t.get("total_assets")
    if is_financial_sector:
        altman = {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."}
    elif ta and ta > 0 and t.get("current_assets") is not None and t.get("current_liabilities") is not None:
        wc = t["current_assets"] - t["current_liabilities"]
        re_acc = t.get("retained_earnings") or 0.0
        ebit = t.get("operating_income") or rt.pretax_income or rt.oi
        tl = t.get("total_liabilities") or max(1.0, ta - (t.get("equity") or 0.0))
        mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
        x1 = wc / ta
        x2 = re_acc / ta
        x3 = ebit / ta
        is_sub_heavy = bool(rt.revenue and rt.revenue > 0 and (rt.deferred_revenue_total or 0.0) > 0.25 * rt.revenue)
        is_mfg = sic_int is not None and 2000 <= sic_int <= 3999 and not is_sub_heavy
        if is_mfg and mkt_cap is not None and tl > 0 and t.get("revenue") is not None:
            x4 = mkt_cap / tl
            x5 = t["revenue"] / ta
            z = 1.2 * x1 + 1.4 * x2 + 3.3 * x3 + 0.6 * x4 + 1.0 * x5
            zone = "Safe (>2.99)" if z > 2.99 else ("Grey (1.81-2.99)" if z >= 1.81 else "Distress (<1.81)")
            altman = {"available": True, "model": "Altman Z (Manufacturing)", "score": z, "zone": zone}
        elif tl > 0:
            eq_val = t.get("equity") or 0.0
            x4_bv = eq_val / tl
            z_pp = 6.56 * x1 + 3.26 * x2 + 6.72 * x3 + 1.05 * x4_bv
            zone = "Safe (>2.60)" if z_pp > 2.60 else ("Grey (1.10-2.60)" if z_pp >= 1.10 else "Distress (<1.10)")
            altman = {"available": True, "model": "Altman Z'' (Non-Manufacturing)", "score": z_pp, "zone": zone}

    # 4. Sloan & Operating Accruals
    avg_assets = (
        0.5 * ((t.get("total_assets") or 0.0) + (t1.get("total_assets") or 0.0))
        if (t.get("total_assets") and t1.get("total_assets"))
        else t.get("total_assets")
    )
    sloan_accruals = _safe_div(rt.net_income - (t.get("ocf") or 0.0), avg_assets) if t.get("ocf") is not None else None
    avg_noa = 0.5 * (rt.noa + rt1.noa)
    operating_accruals = (
        _safe_div(rt.oi - rt.fcf_cash, avg_noa)
        if (rt.fcf_cash is not None and avg_noa > 0)
        else None
    )

    # 5. Working Capital, Margin-Revenue Divergences & Leverage Stress
    rev_growth = _safe_div((t.get("revenue") or 0.0) - (t1.get("revenue") or 0.0), t1.get("revenue"))
    opm_delta = (rt.opm - rt1.opm) if (rt.opm is not None and rt1.opm is not None) else None
    def_rev_growth = _safe_div(rt.deferred_revenue_total - rt1.deferred_revenue_total, rt1.deferred_revenue_total) if rt1.deferred_revenue_total > 0 else None
    ebitda = (
        (t["operating_income"] + (t.get("da") or 0.0))
        if t.get("operating_income") is not None
        else None
    )
    debt_ebitda = _safe_div(t.get("total_debt"), ebitda) if (ebitda and ebitda > 0) else None
    lease_val = t.get("operating_lease_liability") or 0.0
    lease_adj_debt = (t.get("total_debt") or 0.0) + lease_val
    lease_adj_debt_ebitda = _safe_div(lease_adj_debt, ebitda) if (ebitda and ebitda > 0 and lease_val > 0) else None
    ta_curr = t.get("total_assets") or 0.0
    lease_material = lease_val > 0 and (
        (ta_curr > 0 and lease_val / ta_curr > 0.08)
        or ((t.get("total_debt") or 0.0) > 0 and lease_val / t["total_debt"] > 0.25)
    )
    interest_ebitda = _safe_div(t.get("interest_expense"), ebitda) if (ebitda and ebitda > 0 and t.get("interest_expense")) else None

    divergences: list[str] = []
    if rt.abnormal_tax_flag and rt.actual_etr is not None:
        divergences.append(
            f"Tax-Rate Distortion Alert: Actual FY{rt.fiscal_year} ETR was {rt.actual_etr:.1%} (Pretax {_fmt_money(rt.pretax_income)}, Tax {_fmt_money(rt.tax_expense)}); headline NI is distorted by tax timing/releases."
        )
    # Serial restructuring (>0.5% of revenue in >=3 years)
    serial_restruct_years = [
        r["fiscal_year"]
        for r in annual
        if r.get("revenue") and r["revenue"] > 0 and (abs(r.get("restructuring") or 0.0) + abs(r.get("impairment") or 0.0)) / r["revenue"] > 0.005
    ]
    if len(serial_restruct_years) >= 3:
        divergences.append(
            f"Serial 'One-Time' Charges: Restructuring/impairment >0.5% of revenue in {len(serial_restruct_years)} fiscal years ({', '.join(map(str, serial_restruct_years))})."
        )
    if rev_growth is not None and opm_delta is not None:
        if rev_growth < -0.02 and opm_delta > 0.01:
            divergences.append(
                f"Declining revenue ({rev_growth:+.1%}) paired with expanding OPM ({opm_delta:+.1%}) — inspect cost-cutting / reserve release."
            )
        elif rev_growth > 0.05 and opm_delta < -0.01:
            divergences.append(
                f"Rising revenue ({rev_growth:+.1%}) paired with compressing OPM ({opm_delta:+.1%}) — inspect discounting / customer acquisition economics."
            )
    if dso_t is not None and dso_t1 is not None and (dso_t - dso_t1) > 7.0:
        divergences.append(f"DSO expanded by {dso_t - dso_t1:+.1f} days ({dso_t1:.1f} -> {dso_t:.1f}).")
    if dsi_t is not None and dsi_t1 is not None and (dsi_t - dsi_t1) > 10.0:
        divergences.append(f"DSI expanded by {dsi_t - dsi_t1:+.1f} days ({dsi_t1:.1f} -> {dsi_t:.1f}).")
    if def_rev_growth is not None and rev_growth is not None and def_rev_growth < -0.02 and rev_growth > 0.02:
        divergences.append(
            f"Deferred revenue declined ({def_rev_growth:+.1%}) while revenue grew ({rev_growth:+.1%}) — potential backlog drawdown."
        )
    if t.get("related_party_ar"):
        divergences.append(f"Related-party receivables reported: {_fmt_money(t['related_party_ar'])}.")
    if t.get("unbilled_ar") and t.get("revenue"):
        unbilled_pct = t["unbilled_ar"] / t["revenue"]
        if unbilled_pct > 0.05:
            divergences.append(f"Significant unbilled receivables: {_fmt_money(t['unbilled_ar'])} ({unbilled_pct:.1%} of revenue).")
    if debt_ebitda is not None and debt_ebitda > 7.0:
        divergences.append(f"High leverage stress: Total Debt / EBITDA = {debt_ebitda:.1f}x (>7.0x threshold).")
    elif lease_material and lease_adj_debt_ebitda is not None:
        divergences.append(
            f"Material Operating Leases ({_fmt_money(lease_val)}, basis={rt.operating_lease_basis}): Lease-Adjusted Debt/EBITDA = {lease_adj_debt_ebitda:.1f}x vs. headline {debt_ebitda or 0.0:.1f}x."
        )
    if interest_ebitda is not None and interest_ebitda > 0.75:
        divergences.append(f"Severe interest burden: Interest / EBITDA = {interest_ebitda:.2f}x (>0.75x threshold).")
    if rt.unusual_items_gap is not None and abs(rt.oi) > 1e-6:
        gap_share = rt.unusual_items_gap / abs(rt.oi)
        if abs(gap_share) > 0.15:
            divergences.append(
                f"Material non-operating gap between OI ({_fmt_money(rt.oi)}) and Core NOPAT ({_fmt_money(rt.core_nopat)}): {_fmt_money(rt.unusual_items_gap)} ({gap_share:+.1%} of |OI|)."
            )

    # 6. Hard Balance Sheet & Earnings Engineering Checks
    buybacks = abs(t.get("buybacks") or 0.0)
    nfo_delta = rt.nfo - rt1.nfo
    fcf_basis = rt.fcf_after_sbc if rt.fcf_after_sbc is not None else rt.fcf_cash
    buyback_leverage_flag = bool(
        buybacks > 0.01 * max(1.0, rt.revenue or 0.0)
        and fcf_basis is not None
        and buybacks > max(0.0, fcf_basis) * 1.15
        and nfo_delta > 0.25 * buybacks
    )
    if buyback_leverage_flag:
        divergences.append(
            f"Debt-Funded Buyback / EPS Engineering Alert: Repurchases ({_fmt_money(buybacks)}) exceeded organic FCF-after-SBC ({_fmt_money(fcf_basis)}) while NFO rose {_fmt_money(nfo_delta)}; check leverage-driven EPS/ROCE inflation."
        )

    shares_d_t = t.get("shares_diluted")
    shares_d_t1 = t1.get("shares_diluted")
    buyback_offset_only_flag = bool(
        buybacks > 0.01 * max(1.0, rt.revenue or 0.0)
        and rt.sbc >= 0.50 * buybacks
        and shares_d_t is not None
        and shares_d_t1 is not None
        and shares_d_t1 > 0
        and shares_d_t >= shares_d_t1 * 0.995
    )
    if buyback_offset_only_flag:
        divergences.append(
            f"SBC Dilution Absorption Alert: GAAP SBC ({_fmt_money(rt.sbc)}) absorbed >=50% of buybacks ({_fmt_money(buybacks)}) while diluted share count failed to shrink ({shares_d_t1:,.1f} -> {shares_d_t:,.1f})."
        )

    if rt.fcf_regime == "LIQUIDATION_BOOSTED_FCF":
        divergences.append(
            f"Asset-Liquidation Boosted FCF: Positive operating reinvest FCF ({_fmt_money(rt.fcf_operating_reinvest)}) was flattered by >5% NOA contraction rather than organic reinvestment growth."
        )

    noise_ratios = [
        abs(r.unusual_items_gap) / abs(r.oi)
        for r in ref_rows
        if r.unusual_items_gap is not None and abs(r.oi) > 1e-6
    ]
    multi_year_nonop_noise_avg = (sum(noise_ratios) / len(noise_ratios)) if noise_ratios else None
    if len(noise_ratios) >= 3 and multi_year_nonop_noise_avg is not None and multi_year_nonop_noise_avg > 0.25:
        divergences.append(
            f"Persistent Fair-Value / Non-Operating Earnings Noise: Mean |OI - Core NOPAT| / |OI| across {len(noise_ratios)} years is {multi_year_nonop_noise_avg:.1%} (>25% threshold)."
        )

    match_pairs = [
        (r.revenue, r.revenue - r.operating_income_gaap)
        for r in ref_rows
        if r.revenue is not None and r.operating_income_gaap is not None
    ]
    rev_exp_matching_corr = None
    if len(match_pairs) >= 4:
        xs = [p[0] for p in match_pairs]
        ys = [p[1] for p in match_pairs]
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        vx = sum((x - mx) ** 2 for x in xs)
        vy = sum((y - my) ** 2 for y in ys)
        if vx > 1e-9 and vy > 1e-9:
            rev_exp_matching_corr = max(-1.0, min(1.0, sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(vx * vy)))
            if rev_exp_matching_corr < 0.85:
                divergences.append(
                    f"Low Revenue-Expense Matching Correlation ({rev_exp_matching_corr:.2f} over {len(match_pairs)} FYs): volatile cost recognition reduces earnings persistence."
                )

    dta_va_t = t.get("dta_val_allowance")
    dta_va_t1 = t1.get("dta_val_allowance")
    dta_va_chg = t.get("dta_val_allowance_change")
    pretax_curr = rt.pretax_income
    dta_release = None
    if dta_va_t is not None and dta_va_t1 is not None and dta_va_t1 > dta_va_t:
        dta_release = dta_va_t1 - dta_va_t
    elif dta_va_chg is not None and dta_va_chg < 0:
        dta_release = abs(dta_va_chg)
    if dta_release and pretax_curr and abs(pretax_curr) > 1e-6 and (dta_release / abs(pretax_curr)) > 0.10:
        divergences.append(
            f"Deferred Tax Valuation Allowance Release: DTA valuation allowance decreased by {_fmt_money(dta_release)} ({dta_release / abs(pretax_curr):.1%} of |Pretax|), inflating GAAP net income via non-recurring tax release."
        )

    reoi_pts = [(r.fiscal_year, r.reoi, r.net_income, r.noa) for r in ref_rows if r.reoi is not None]
    if len(reoi_pts) >= 2:
        fy_first, reoi_first, ni_first, noa_first = reoi_pts[0]
        fy_last, reoi_last, ni_last, noa_last = reoi_pts[-1]
        if (
            ni_first > 0
            and ni_last > ni_first * 1.15
            and reoi_last < reoi_first * 0.90
            and noa_first > 0
            and (noa_last / noa_first) > 1.50
        ):
            divergences.append(
                f"Serial-Acquirer / Empire-Building Trap (FY{fy_first}->FY{fy_last}): GAAP NI rose ({_fmt_money(ni_first)} -> {_fmt_money(ni_last)}) while Residual Operating Income fell ({_fmt_money(reoi_first)} -> {_fmt_money(reoi_last)}) across >1.5x NOA expansion."
            )

    if valuation.get("available"):
        dil_pct = valuation.get("dilution_overhang_pct") or 0.0
        conv_pct = valuation.get("convertible_pct_mktcap") or 0.0
        if dil_pct > 0.06:
            divergences.append(
                f"Contingent Dilution Overhang: Diluted shares exceed Basic shares by {dil_pct:.1%} (>6% threshold)."
            )
        if conv_pct > 0.05:
            divergences.append(
                f"Convertible Debt Overhang: Convertible notes ({_fmt_money(t.get('convertible_debt'))}) represent {conv_pct:.1%} of Market Cap."
            )

    opm_vals = [r.opm for r in ref_rows[-5:] if r.opm is not None]
    roce_vals = [r.roce for r in ref_rows[-5:] if r.roce is not None]
    opm_std_5y = statistics.stdev(opm_vals) if len(opm_vals) >= 3 else None
    roce_std_5y = statistics.stdev(roce_vals) if len(roce_vals) >= 3 else None

    return {
        "available": True,
        "beneish": {
            "m_score": m_score,
            "flag": m_score > -1.78,
            "threshold": -1.78,
            "components": {
                "DSRI": dsri,
                "GMI": gmi,
                "AQI": aqi,
                "SGI": sgi,
                "DEPI": depi,
                "SGAI": sgai,
                "LVGI": lvgi,
                "TATA": tata,
            },
            "defaults_used": defaults_used,
        },
        "montier": {"c_score": montier_score, "max_score": 6, "flags": c_flags},
        "altman": altman,
        "sloan_accruals_ratio": sloan_accruals,
        "operating_accruals_ratio": operating_accruals,
        "working_capital": {
            "dso_latest": dso_t,
            "dso_prior": dso_t1,
            "dso_delta": (dso_t - dso_t1) if (dso_t is not None and dso_t1 is not None) else None,
            "dsi_latest": dsi_t,
            "dsi_prior": dsi_t1,
            "dsi_delta": (dsi_t - dsi_t1) if (dsi_t is not None and dsi_t1 is not None) else None,
            "deferred_revenue_yoy": def_rev_growth,
        },
        "leverage": {
            "debt_ebitda": debt_ebitda,
            "lease_adjusted_debt_ebitda": lease_adj_debt_ebitda,
            "operating_lease_liability": lease_val,
            "operating_lease_basis": rt.operating_lease_basis,
            "interest_ebitda": interest_ebitda,
        },
        "hard_balance_sheet": {
            "buybacks": buybacks,
            "buyback_leverage_flag": buyback_leverage_flag,
            "buyback_offset_only_flag": buyback_offset_only_flag,
            "multi_year_nonop_noise_avg": multi_year_nonop_noise_avg,
            "rev_exp_matching_corr": rev_exp_matching_corr,
            "fcf_regime": rt.fcf_regime,
            "dta_val_allowance_latest": dta_va_t,
            "dta_val_allowance_release": dta_release,
            "convertible_debt": t.get("convertible_debt"),
            "dilution_overhang_pct": valuation.get("dilution_overhang_pct") if valuation.get("available") else None,
            "opm_std_5y": opm_std_5y,
            "roce_std_5y": roce_std_5y,
            "reoi_trend": [{"fy": r.fiscal_year, "reoi": r.reoi} for r in ref_rows if r.reoi is not None],
        },
        "divergences": divergences,
    }


def compute_quant_diagnostics(
    annual: list[dict],
    ref_rows: list[ReformulatedYear],
    valuation: dict,
    quote: dict,
    is_financial_sector: bool = False,
) -> dict:
    """Compute institutional quantitative diagnostics: 5-factor DuPont, CCC/DPO, dual accruals, SGR, OCI bleed, ASC 350, and ADTV liquidity."""
    if not annual or not ref_rows:
        return {"available": False, "reason": "Insufficient financial periods."}

    t = annual[-1]
    t1 = annual[-2] if len(annual) >= 2 else None
    rt = ref_rows[-1]
    rt1 = ref_rows[-2] if len(ref_rows) >= 2 else None
    diagnostic_flags: list[str] = []

    # --- Extended 5-Factor DuPont ---
    ta_t = t.get("total_assets")
    ta_t1 = t1.get("total_assets") if t1 else None
    avg_ta = 0.5 * (ta_t + ta_t1) if (ta_t and ta_t1) else ta_t
    eq_t = t.get("equity")
    eq_t1 = t1.get("equity") if t1 else None
    avg_eq = 0.5 * (eq_t + eq_t1) if (eq_t is not None and eq_t1 is not None) else eq_t
    ebit = t.get("operating_income")
    ebt = t.get("pretax_income")
    ni = rt.net_income
    rev = t.get("revenue")

    dupont_5f: dict = {"available": False}
    if ebt and ebt > 0 and ebit and ebit > 0 and rev and rev > 0 and avg_ta and avg_ta > 0 and avg_eq and avg_eq > 0:
        tax_burden = ni / ebt
        int_burden = ebt / ebit
        ebit_margin = ebit / rev
        ato_total = rev / avg_ta
        fin_lev = avg_ta / avg_eq
        roe_prod = tax_burden * int_burden * ebit_margin * ato_total * fin_lev
        tax_windfall = tax_burden > 1.05
        dupont_5f = {
            "available": True,
            "tax_burden": tax_burden,
            "interest_burden": int_burden,
            "ebit_margin": ebit_margin,
            "asset_turnover": ato_total,
            "financial_leverage": fin_lev,
            "roe_product": roe_prod,
            "tax_windfall_flag": tax_windfall,
        }
        if tax_windfall:
            diagnostic_flags.append(
                f"5-Factor DuPont Tax Windfall: Tax Burden = {tax_burden:.2f}x (>1.05x) inflates ROE without operating margin expansion."
            )
    else:
        dupont_5f = {"available": False, "reason": "Requires positive EBT, EBIT, Revenue, Avg Assets, and Avg Equity."}

    # --- Full Cash Conversion Cycle (DSO + DSI - DPO) & Coverage ---
    dso_t = _safe_div((t.get("receivables") or 0.0) * 365.0, rev) if (t.get("receivables") is not None and rev and rev > 0) else None
    dsi_t = _safe_div((t.get("inventory") or 0.0) * 365.0, t.get("cogs")) if (t.get("inventory") is not None and (t.get("cogs") or 0) > 0) else None
    dpo_t = _safe_div((t.get("accounts_payable") or 0.0) * 365.0, t.get("cogs")) if (t.get("accounts_payable") is not None and (t.get("cogs") or 0) > 0) else None

    dso_t1 = _safe_div((t1.get("receivables") or 0.0) * 365.0, t1.get("revenue")) if (t1 and t1.get("receivables") is not None and (t1.get("revenue") or 0) > 0) else None
    dsi_t1 = _safe_div((t1.get("inventory") or 0.0) * 365.0, t1.get("cogs")) if (t1 and t1.get("inventory") is not None and (t1.get("cogs") or 0) > 0) else None
    dpo_t1 = _safe_div((t1.get("accounts_payable") or 0.0) * 365.0, t1.get("cogs")) if (t1 and t1.get("accounts_payable") is not None and (t1.get("cogs") or 0) > 0) else None

    ccc_t = (dso_t or 0.0) + (dsi_t or 0.0) - dpo_t if (dso_t is not None and dpo_t is not None and not is_financial_sector) else None
    ccc_t1 = (dso_t1 or 0.0) + (dsi_t1 or 0.0) - dpo_t1 if (dso_t1 is not None and dpo_t1 is not None and not is_financial_sector) else None
    ccc_delta = (ccc_t - ccc_t1) if (ccc_t is not None and ccc_t1 is not None) else None
    dpo_delta = (dpo_t - dpo_t1) if (dpo_t is not None and dpo_t1 is not None and not is_financial_sector) else None
    supplier_stretch_flag = bool(dpo_delta is not None and dpo_delta > 15.0)
    if supplier_stretch_flag:
        diagnostic_flags.append(
            f"Supplier-Stretching Alert: DPO jumped {dpo_delta:+.1f}d ({dpo_t1:.1f}d -> {dpo_t:.1f}d) — verify OCF is not boosted by delaying vendor payables."
        )

    interest_coverage = _safe_div(ebit, t.get("interest_expense")) if (ebit is not None and (t.get("interest_expense") or 0) > 0) else None
    ocf_to_ni = _safe_div(t.get("ocf"), ni) if (t.get("ocf") is not None and ni > 0) else None

    # --- Dual Accruals Cross-Check (BS vs CF Accruals) ---
    bs_acc = None
    cf_acc = None
    dual_accruals_flag = False
    if not is_financial_sector and rt1 is not None:
        avg_noa = 0.5 * (rt.noa + rt1.noa)
        if avg_noa > 0:
            bs_acc = (rt.noa - rt1.noa) / avg_noa
            if t.get("ocf") is not None and t.get("cfi") is not None:
                cf_acc = (rt.net_income - t["ocf"] - t["cfi"]) / avg_noa
            dual_accruals_flag = bool(bs_acc > 0.10 and cf_acc is not None and cf_acc > 0.10)
            if dual_accruals_flag:
                diagnostic_flags.append(
                    f"Dual Accruals Warning: Both Balance-Sheet Accruals ({bs_acc:+.1%}) and Cash-Flow Accruals ({cf_acc:+.1%}) exceed +10%."
                )

    # --- Sustainable Growth Rate (SGR) ---
    payout = _clamp(abs(t.get("dividends_paid") or 0.0) / ni, 0.0, 1.0) if ni > 0 else None
    sgr = rt.roce * (1.0 - payout) if (rt.roce is not None and payout is not None and rt.roce > 0) else None
    rev_growth = _safe_div((rev or 0.0) - (t1.get("revenue") or 0.0), t1.get("revenue")) if (t1 and rev is not None and (t1.get("revenue") or 0) > 0) else None
    sgr_deficit_flag = bool(sgr is not None and rev_growth is not None and rev_growth > sgr + 0.10)
    if sgr_deficit_flag:
        diagnostic_flags.append(
            f"Sustainable Growth Deficit: Sales growth ({rev_growth:+.1%}) outpaces internal SGR ({sgr:.1%}) by >10%, implying external financing or dilution reliance."
        )

    # --- Dirty-Surplus / AOCI Bleed ---
    comp_inc = t.get("comprehensive_income")
    dirty_gap = (comp_inc - rt.net_income) if comp_inc is not None else None
    aoci_val = t.get("aoci")
    dirty_flag = bool(dirty_gap is not None and abs(rt.cse) > 1e-6 and abs(dirty_gap) / abs(rt.cse) > 0.05)
    if dirty_flag:
        diagnostic_flags.append(
            f"Dirty-Surplus / OCI Bleed: Comprehensive Income ({_fmt_money(comp_inc)}) diverges from GAAP NI ({_fmt_money(rt.net_income)}) by {_fmt_money(dirty_gap)} (>5% of CSE)."
        )

    # --- Goodwill/Intangibles Concentration & ASC 350 Impairment Risk ---
    gw = t.get("goodwill") or 0.0
    intang = t.get("intangibles") or 0.0
    gw_intang_to_eq = _safe_div(gw + intang, rt.cse) if rt.cse > 0 else None
    gw_to_ta = _safe_div(gw, ta_t)
    asc350_risk = bool(
        valuation.get("available")
        and valuation.get("p_b") is not None
        and valuation["p_b"] < 1.05
        and gw_intang_to_eq is not None
        and gw_intang_to_eq > 0.30
    )
    if asc350_risk:
        diagnostic_flags.append(
            f"ASC 350 Goodwill Impairment Risk: Stock trades at P/B={valuation['p_b']:.2f}x (<1.05x) while Goodwill+Intangibles = {gw_intang_to_eq:.1%} of CSE."
        )
    pension_status = t.get("pension_funded_status")

    # --- Trading Liquidity (ADTV) & Implied Equity Risk Premium ---
    adtv_20d_usd = quote.get("adtv_20d_usd")
    days_to_liq = quote.get("days_to_liquidate_10m")
    liq_tier = quote.get("liquidity_tier")
    if adtv_20d_usd is not None and adtv_20d_usd < 20_000_000.0:
        diagnostic_flags.append(
            f"Liquidity Guardrail: 20d ADTV = {_fmt_money(adtv_20d_usd)} ({days_to_liq:.1f} days to exit $10M at 10% volume) — elevated market-impact & squeeze hazard."
        )
    implied_erp = (
        valuation["e_p"] - valuation["risk_free_rate"]
        if (valuation.get("available") and valuation.get("e_p") is not None and valuation.get("risk_free_rate") is not None)
        else None
    )

    # --- Short-Term Liquidity Ratios ---
    ca_t = t.get("current_assets")
    cl_t = t.get("current_liabilities")
    ca_t1 = t1.get("current_assets") if t1 else None
    cl_t1 = t1.get("current_liabilities") if t1 else None
    fa_t = t.get("financial_assets") or 0.0
    ar_t = t.get("receivables") or 0.0
    current_ratio = _safe_div(ca_t, cl_t) if (ca_t is not None and cl_t and cl_t > 0) else None
    prior_current_ratio = _safe_div(ca_t1, cl_t1) if (ca_t1 is not None and cl_t1 and cl_t1 > 0) else None
    quick_ratio = _safe_div(fa_t + ar_t, cl_t) if (ca_t is not None and cl_t and cl_t > 0 and not is_financial_sector) else None
    cash_ratio = _safe_div(fa_t, cl_t) if (cl_t and cl_t > 0 and not is_financial_sector) else None
    liquidity_crunch_flag = bool(
        not is_financial_sector and quick_ratio is not None and quick_ratio < 0.80 and (t.get("ocf") or 0.0) < 0.0
    )
    if liquidity_crunch_flag:
        diagnostic_flags.append(
            f"Liquidity Crunch Risk: Quick Ratio = {quick_ratio:.2f}x (<0.80x) paired with negative Operating Cash Flow ({_fmt_money(t.get('ocf'))})."
        )

    # --- Operating & Financial Leverage (DOL, DFL, DTL) ---
    dol = None
    ebit_t1 = t1.get("operating_income") if t1 else None
    if not is_financial_sector and ebit is not None and ebit_t1 and ebit_t1 > 0 and rev_growth is not None and abs(rev_growth) >= 0.02:
        ebit_chg = (ebit - ebit_t1) / ebit_t1
        dol = _safe_div(ebit_chg, rev_growth)
    int_exp_t = t.get("interest_expense") or 0.0
    dfl = _safe_div(ebit, ebit - int_exp_t) if (ebit and ebit > 0 and int_exp_t > 0 and (ebit - int_exp_t) > 0) else None
    dtl = (dol * dfl) if (dol is not None and dfl is not None) else None

    # --- Piotroski F-Score (0-9 Fundamental Value Quality) ---
    piotroski_f: dict = {"available": False}
    if is_financial_sector:
        piotroski_f = {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."}
    elif t1 is not None and ta_t and ta_t > 0 and ta_t1 and ta_t1 > 0 and avg_ta and avg_ta > 0:
        avg_ta_t1 = ta_t1
        roa_curr = ni / avg_ta
        roa_prev = (t1.get("net_income") or 0.0) / avg_ta_t1
        ocf_curr = t.get("ocf")
        ltd_curr = t.get("lt_debt_clean") or 0.0
        ltd_prev = t1.get("lt_debt_clean") or 0.0
        sh_curr = t.get("shares_diluted")
        sh_prev = t1.get("shares_diluted")
        gm_curr = _safe_div(t.get("gross_profit"), rev) if (t.get("gross_profit") is not None and rev and rev > 0) else None
        gm_prev = _safe_div(t1.get("gross_profit"), t1.get("revenue")) if (t1.get("gross_profit") is not None and (t1.get("revenue") or 0) > 0) else None
        ato_curr = _safe_div(rev, ta_t) if rev and rev > 0 else None
        ato_prev = _safe_div(t1.get("revenue"), ta_t1) if (t1.get("revenue") or 0) > 0 else None

        p_sigs = {
            "f1_roa_pos": roa_curr > 0.0,
            "f2_ocf_pos": bool(ocf_curr is not None and ocf_curr > 0.0),
            "f3_delta_roa_pos": roa_curr > roa_prev,
            "f4_ocf_gt_ni": bool(ocf_curr is not None and ocf_curr > ni),
            "f5_lt_debt_down": (ltd_curr / ta_t) <= (ltd_prev / ta_t1),
            "f6_current_ratio_up": bool(current_ratio is not None and prior_current_ratio is not None and current_ratio > prior_current_ratio),
            "f7_no_share_dilution": bool(sh_curr is not None and sh_prev is not None and sh_prev > 0 and sh_curr <= sh_prev * 1.005),
            "f8_gross_margin_up": bool(gm_curr is not None and gm_prev is not None and gm_curr > gm_prev),
            "f9_asset_turnover_up": bool(ato_curr is not None and ato_prev is not None and ato_curr > ato_prev),
        }
        p_score = sum(1 for v in p_sigs.values() if v)
        p_tier = (
            "Strong Value Quality (7-9)"
            if p_score >= 7
            else ("Moderate / Neutral (4-6)" if p_score >= 4 else "Weak / Value Trap Risk (0-3)")
        )
        piotroski_f = {"available": True, "score": p_score, "max_score": 9, "tier": p_tier, "signals": p_sigs}
    else:
        piotroski_f = {"available": False, "reason": "Requires >= 2 fiscal years with positive assets."}

    # --- CapEx/D&A, OCF/Debt & Debt Refinancing Cliff ---
    da_t = t.get("da")
    capex_abs = abs(t.get("capex") or 0.0)
    capex_to_da = _safe_div(capex_abs, da_t) if (da_t and da_t > 0) else None
    underinvestment_flag = bool(not is_financial_sector and capex_to_da is not None and capex_to_da < 0.70 and capex_abs > 0.0)
    capex_surge_flag = bool(not is_financial_sector and capex_to_da is not None and capex_to_da > 2.50)
    if underinvestment_flag:
        diagnostic_flags.append(
            f"CapEx Underinvestment Alert: CapEx/D&A = {capex_to_da:.2f}x (<0.70x) — FCF may be temporarily elevated by deferring maintenance CapEx."
        )

    debt_t = t.get("total_debt") or 0.0
    debt_t1 = (t1.get("total_debt") or 0.0) if t1 else debt_t
    avg_debt = 0.5 * (debt_t + debt_t1) if debt_t1 > 0 else debt_t
    ocf_to_debt = _safe_div(t.get("ocf"), debt_t) if (debt_t > 0 and t.get("ocf") is not None) else None

    implied_debt_rate = None
    refi_benchmark = None
    refi_spread_bps = None
    refi_hit_usd = None
    refi_cliff_flag = False
    if not is_financial_sector and debt_t > 0 and avg_debt > 0 and int_exp_t > 0:
        implied_debt_rate = int_exp_t / avg_debt
        rf_base = valuation.get("risk_free_rate") if valuation.get("available") else 0.043
        refi_benchmark = (rf_base or 0.043) + 0.015
        refi_spread_bps = (refi_benchmark - implied_debt_rate) * 10000.0
        refi_hit_usd = debt_t * max(0.0, refi_benchmark - implied_debt_rate)
        pretax_base = max(1.0, abs(rt.pretax_income or rt.oi or 1.0))
        refi_cliff_flag = bool(refi_spread_bps > 150.0 and (refi_hit_usd / pretax_base) > 0.10)
        if refi_cliff_flag:
            diagnostic_flags.append(
                f"Debt Refinancing Cliff: Embedded debt cost ({implied_debt_rate:.2%}) sits {refi_spread_bps:.0f} bps below market refi benchmark ({refi_benchmark:.2%}), implying ~{_fmt_money(refi_hit_usd)} annual pretax headwind on rollover."
            )

    # --- Net Shareholder Yield & Justified P/B ---
    sh_yield_res: dict = {"available": False}
    if valuation.get("available") and valuation.get("market_cap", 0) > 0:
        mc = valuation["market_cap"]
        div_abs = abs(t.get("dividends_paid") or 0.0)
        buy_abs = abs(t.get("buybacks") or 0.0)
        eq_iss = max(0.0, t.get("equity_issuance") or 0.0)
        gross_py = (div_abs + buy_abs) / mc
        net_sy = (div_abs + buy_abs - eq_iss) / mc
        r_e = valuation.get("required_return_eq") or 0.09
        g_gdp = valuation.get("gdp_growth_anchor") or 0.04
        just_pb = ((rt.roce - g_gdp) / (r_e - g_gdp)) if (rt.roce is not None and r_e > g_gdp) else None
        sh_yield_res = {
            "available": True,
            "dividend_yield": div_abs / mc,
            "gross_payout_yield": gross_py,
            "net_shareholder_yield": net_sy,
            "justified_pb_gdp": just_pb,
        }

    return {
        "available": True,
        "dupont_5_factor": dupont_5f,
        "liquidity_ratios": {
            "current_ratio": current_ratio,
            "quick_ratio": quick_ratio,
            "cash_ratio": cash_ratio,
            "liquidity_crunch_flag": liquidity_crunch_flag,
        },
        "operating_financial_leverage": {
            "dol": dol,
            "dfl": dfl,
            "dtl": dtl,
        },
        "piotroski_f_score": piotroski_f,
        "credit_and_refinancing": {
            "capex_to_da": capex_to_da,
            "underinvestment_flag": underinvestment_flag,
            "capex_surge_flag": capex_surge_flag,
            "ocf_to_debt": ocf_to_debt,
            "implied_pretax_debt_rate": implied_debt_rate,
            "refi_benchmark_rate": refi_benchmark,
            "refi_spread_bps": refi_spread_bps,
            "refi_annual_pretax_hit_usd": refi_hit_usd,
            "refi_cliff_flag": refi_cliff_flag,
        },
        "shareholder_yield_and_justified": sh_yield_res,
        "cash_conversion_cycle": {
            "dso_days": dso_t,
            "dsi_days": dsi_t,
            "dpo_days": dpo_t,
            "dpo_delta_days": dpo_delta,
            "ccc_days": ccc_t,
            "ccc_delta_days": ccc_delta,
            "supplier_stretch_flag": supplier_stretch_flag,
            "interest_coverage": interest_coverage,
            "ocf_to_ni": ocf_to_ni,
        },
        "dual_accruals": {
            "bs_accruals_ratio": bs_acc,
            "cf_accruals_ratio": cf_acc,
            "dual_accruals_flag": dual_accruals_flag,
        },
        "sustainable_growth": {
            "payout_ratio": payout,
            "sgr": sgr,
            "latest_rev_growth": rev_growth,
            "sgr_deficit_flag": sgr_deficit_flag,
        },
        "dirty_surplus": {
            "comprehensive_income": comp_inc,
            "dirty_surplus_gap": dirty_gap,
            "aoci": aoci_val,
            "dirty_surplus_flag": dirty_flag,
        },
        "intangibles_and_pension": {
            "goodwill": gw if gw > 0 else None,
            "intangibles": intang if intang > 0 else None,
            "gw_intang_to_eq": gw_intang_to_eq,
            "gw_to_ta": gw_to_ta,
            "asc350_impairment_risk": asc350_risk,
            "pension_funded_status": pension_status,
        },
        "liquidity_and_erp": {
            "adtv_20d_usd": adtv_20d_usd,
            "days_to_liquidate_10m": days_to_liq,
            "liquidity_tier": liq_tier,
            "implied_erp_spread": implied_erp,
            "max_drawdown_6m": quote.get("max_drawdown_6m"),
            "downside_vol_ann": quote.get("downside_vol_ann"),
            "daily_skewness": quote.get("daily_skewness"),
            "hist_cvar_95_daily": quote.get("hist_cvar_95_daily"),
        },
        "diagnostic_flags": diagnostic_flags,
    }


def compute_intangible_capital_adjustment(
    annual: list[dict],
    ref_rows: list[ReformulatedYear],
    valuation: dict,
    is_financial_sector: bool = False,
) -> dict:
    """Estimate off-balance-sheet Knowledge Capital (R&D) and Organization Capital (30% SG&A) via Perpetual Inventory."""
    if is_financial_sector:
        return {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."}
    if not annual or not ref_rows:
        return {"available": False, "reason": "Insufficient annual records."}

    delta_rd = 0.20
    delta_org = 0.20
    g_init = 0.08
    gamma_sga = 0.30

    k_know: float | None = None
    k_org: float | None = None
    k_know_prev = 0.0
    k_org_prev = 0.0

    for r in annual:
        rd = max(0.0, float(r.get("rd_expense") or 0.0))
        sga = max(0.0, float(r.get("sga_expense") or 0.0))
        if k_know is None:
            if rd > 0.0:
                k_know = rd / (delta_rd + g_init)
                k_know_prev = k_know
        else:
            k_know_prev = k_know
            k_know = (1.0 - delta_rd) * k_know + rd
        if k_org is None:
            if sga > 0.0:
                k_org = (gamma_sga * sga) / (delta_org + g_init)
                k_org_prev = k_org
        else:
            k_org_prev = k_org
            k_org = (1.0 - delta_org) * k_org + gamma_sga * sga

    if k_know is None and k_org is None:
        return {"available": False, "reason": "Missing both R&D and SG&A expenses for intangible capitalization."}

    k_know_val = k_know or 0.0
    k_org_val = k_org or 0.0
    k_int_curr = k_know_val + k_org_val
    k_int_prev = k_know_prev + k_org_prev
    delta_k_int = k_int_curr - k_int_prev

    rt = ref_rows[-1]
    rt1 = ref_rows[-2] if len(ref_rows) >= 2 else None
    b_int = rt.cse + k_int_curr

    shares = (
        valuation.get("shares_outstanding")
        if valuation.get("available")
        else (annual[-1].get("shares_diluted") or annual[-1].get("shares_outstanding_bs"))
    )
    mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
    p_b = valuation.get("p_b") if valuation.get("available") else None

    b_int_ps = _safe_div(b_int, shares) if (shares and shares > 0) else None
    p_b_int = _safe_div(mkt_cap, b_int) if (mkt_cap and b_int > 0) else None
    int_share = _safe_div(k_int_curr, b_int) if b_int > 0 else None

    noa_int_curr = rt.noa + k_int_curr
    noa_int_prev = (rt1.noa + k_int_prev) if rt1 is not None else noa_int_curr
    avg_noa_int = 0.5 * (noa_int_curr + noa_int_prev)
    oi_int = rt.oi + (1.0 - rt.effective_tax_rate) * delta_k_int
    rnoa_int = _safe_div(oi_int, avg_noa_int) if avg_noa_int > 0 else None

    distortion_flag = bool(
        p_b is not None
        and p_b_int is not None
        and p_b > 2.0 * p_b_int
        and int_share is not None
        and int_share > 0.35
    )

    return {
        "available": True,
        "knowledge_capital": k_know_val,
        "organization_capital": k_org_val,
        "total_intangible_capital": k_int_curr,
        "delta_intangible_capital": delta_k_int,
        "b_int": b_int,
        "b_int_per_share": b_int_ps,
        "p_b_int": p_b_int,
        "intangible_share_of_adj_book": int_share,
        "noa_int": noa_int_curr,
        "oi_int": oi_int,
        "rnoa_int": rnoa_int,
        "gaap_book_distortion_flag": distortion_flag,
    }


def maybe_enrich_multiclass_shares(
    extracted: dict,
    submissions: dict,
    metadata: dict,
    as_of_date: str | None = None,
    always_check_r1: bool = False,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> tuple[dict | None, str | None]:
    """Recover dimensional multi-class share counts from SEC R1.htm when companyfacts omits or splits classes."""
    latest_sh = extracted.get("latest_shares")
    currency_warning = extracted.get("currency_warning")
    stale_or_missing = bool(latest_sh is None or latest_sh.get("stale_shares_rejected"))
    if metadata.get("is_foreign_20f"):
        return latest_sh, currency_warning
    if not (stale_or_missing or always_check_r1):
        return latest_sh, currency_warning

    try:
        r1_sh = fetch_cover_page_multiclass_shares(
            submissions,
            metadata["cik_int"],
            metadata["ticker"],
            cik10=metadata.get("cik10", ""),
            as_of_date=as_of_date,
            use_cache=use_cache,
            cache_dir=cache_dir,
        )
    except Exception:
        r1_sh = None
    if not r1_sh or not r1_sh.get("val"):
        return latest_sh, currency_warning

    cur_val = float(latest_sh["val"]) if (latest_sh and latest_sh.get("val")) else None
    cur_filed = str((latest_sh or {}).get("filed") or "")[:10]
    r1_filed = str(r1_sh.get("filed") or "")[:10]
    should_use = bool(
        stale_or_missing
        or (
            r1_sh.get("multiclass_recovered")
            and cur_val
            and float(r1_sh["val"]) > 1.15 * cur_val
            and (not cur_filed or r1_filed >= cur_filed)
        )
    )
    if not should_use:
        return latest_sh, currency_warning

    if stale_or_missing and currency_warning and "Stale/dimensional share count rejected" in currency_warning:
        currency_warning = None
    if r1_sh.get("multiclass_recovered") and r1_sh.get("parity_note"):
        cls_desc = ", ".join(f"{k}={v/1e6:,.2f}M" if v >= 1e6 else f"{k}={v:,.0f}" for k, v in (r1_sh.get("classes") or {}).items())
        note = f"Multi-class shares recovered from SEC R1.htm ({cls_desc}; {r1_sh['parity_note']})."
        currency_warning = f"{currency_warning} {note}".strip() if currency_warning else note
    return r1_sh, currency_warning


def analyze_ticker(
    ticker: str,
    price_override: float | None = None,
    required_return_eq: float = 0.09,
    required_return_ent: float = 0.08,
    gdp_growth: float = 0.04,
    risk_free_rate: float = 0.043,
    forward_ni: float | None = None,
    consensus_eps: float | None = None,
    years: int = 6,
    use_ttm: bool = False,
    ads_ratio: float = 1.0,
    skip_quote: bool = False,
    as_of_date: str | None = None,
    use_cache: bool = True,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
) -> dict:
    """Run full open-source Accounting Value & SEC EDGAR Forensic analysis (point-in-time bounded if as_of_date set)."""
    cik_info = resolve_entity(ticker, use_cache=use_cache, cache_dir=cache_dir)
    submissions = fetch_submissions(cik_info["cik10"], use_cache=use_cache, cache_dir=cache_dir, as_of_date=as_of_date)
    company_facts = fetch_company_facts(cik_info["cik10"], use_cache=use_cache, cache_dir=cache_dir)
    if as_of_date:
        submissions = filter_submissions_as_of(submissions, as_of_date)
        company_facts = filter_company_facts_as_of(company_facts, as_of_date)
    metadata = extract_company_metadata(submissions, cik_info)

    quote_err = None
    if price_override is not None:
        quote = {
            "symbol": metadata["ticker"],
            "currency": "USD",
            "exchange": "",
            "price": float(price_override),
            "fifty_two_week_high": None,
            "fifty_two_week_low": None,
            "pct_from_52w_high": None,
            "six_month_return": None,
            "annualized_vol": None,
            "six_month_vol": None,
            "trading_days_sampled": 0,
        }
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

    extracted = extract_annual_series(company_facts, max_years=years)
    annual = extracted["annual"]
    if not annual:
        raise ValueError(f"No annual 10-K/20-F XBRL records found for {metadata['ticker']} (CIK {metadata['cik10']}).")

    resolved_shares, resolved_cur_warn = maybe_enrich_multiclass_shares(
        extracted,
        submissions,
        metadata,
        as_of_date=as_of_date,
        always_check_r1=True,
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

    ref_rows = reformulate_statements(
        annual,
        is_financial_sector=metadata["is_financial_sector"],
        required_return_ent=required_return_ent,
    )
    valuation = compute_valuation_anchor(
        annual[-1],
        ref_rows[-1],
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
        prior_ref=ref_rows[-2] if len(ref_rows) >= 2 else None,
        quote_splits=quote.get("splits_up_to_cutoff"),
        consensus_eps=consensus_eps,
    )
    forensic = compute_forensic_screen(
        annual,
        ref_rows,
        valuation,
        is_financial_sector=metadata["is_financial_sector"],
        sic_int=metadata.get("sic_int"),
    )
    sec_events = extract_sec_events(submissions, lookback_days=1095, as_of_date=as_of_date)
    quant = compute_quant_diagnostics(
        annual,
        ref_rows,
        valuation,
        quote,
        is_financial_sector=metadata["is_financial_sector"],
    )
    intangible_cap = compute_intangible_capital_adjustment(
        annual,
        ref_rows,
        valuation,
        is_financial_sector=metadata["is_financial_sector"],
    )
    debt_wall = (
        {"available": False, "reason": "Excluded for Financial Sector (SIC 6000-6999)."}
        if metadata["is_financial_sector"]
        else (extracted.get("debt_maturity_wall") or {"available": False})
    )

    return {
        "as_of_date": as_of_date,
        "metadata": metadata,
        "quote": quote,
        "quote_error": quote_err,
        "currencies": extracted["currencies"],
        "is_foreign_20f": extracted.get("is_foreign_20f", False),
        "currency_warning": extracted["currency_warning"],
        "ttm": extracted.get("ttm"),
        "q4_seasonality": extracted.get("q4_seasonality"),
        "quarterly_trajectory": extracted.get("quarterly_trajectory"),
        "debt_maturity_wall": debt_wall,
        "reformulated": [asdict(r) for r in ref_rows],
        "valuation": valuation,
        "intangible_capital": intangible_cap,
        "forensic": forensic,
        "quant_diagnostics": quant,
        "sec_events": sec_events,
        "restatement_diffs": extracted["restatement_diffs"][:12],
        "raw_annual": [
            {k: v for k, v in rec.items() if k != "_provenance"} for rec in annual
        ],
    }


def format_markdown_report(res: dict) -> str:
    """Render concise, evidence-grounded Accounting Value & Forensic Markdown report."""
    m = res["metadata"]
    q = res["quote"]
    val = res["valuation"]
    for_sec = res["forensic"]
    sec_ev = res["sec_events"]
    refs = res["reformulated"]
    ttm = res.get("ttm") or {}
    q4s = res.get("q4_seasonality") or {}
    lines: list[str] = []

    lines.append(f"# Accounting Value & Forensic Screen: {m['name']} ({m['ticker']})")
    as_of_s = f" | **As-Of (Point-in-Time)**: `{res['as_of_date']}`" if res.get("as_of_date") else ""
    lines.append(
        f"- **CIK**: `{m['cik10']}` | **SIC**: `{m['sic'] or 'N/A'}` ({m['sic_description'] or 'Unknown'}) | **FY End**: `{m['fiscal_year_end'] or 'N/A'}`{as_of_s}"
    )
    if m["is_financial_sector"]:
        lines.append(
            "> **GUARDRAIL (Financial Sector SIC 6000-6999)**: Operating vs. financing balance sheet separation and standard Altman Z-Score do not apply to banks/insurers/financials."
        )
    if res.get("currency_warning"):
        lines.append(f"> **CURRENCY / ADR WARNING**: {res['currency_warning']}")
    if res.get("quote_error"):
        lines.append(f"> **QUOTE WARNING**: {res['quote_error']}")

    if val.get("available"):
        pct_hi = _fmt_pct(q.get("pct_from_52w_high")) if q.get("pct_from_52w_high") is not None else "N/A"
        vol_6m = _fmt_pct(q.get("six_month_vol")) if q.get("six_month_vol") is not None else "N/A"
        vol_ann = _fmt_pct(q.get("annualized_vol")) if q.get("annualized_vol") is not None else "N/A"
        lines.append(
            f"- **Market Snapshot**: Price `${val['price']:,.2f}` | 52w Range `${q.get('fifty_two_week_low') or 0:,.2f}`–`${q.get('fifty_two_week_high') or 0:,.2f}` ({pct_hi} from 52w high) | 6M Realized Vol `{vol_6m}` (Ann. `{vol_ann}`)"
        )
        dil_note = (
            f" (Diluted MktCap: {_fmt_money(val['diluted_market_cap'])} on {val['diluted_shares']/1e6:,.1f}M shares)"
            if val.get("diluted_market_cap")
            else ""
        )
        lines.append(
            f"- **Scale**: Market Cap `{_fmt_money(val['market_cap'])}` on `{val['shares_outstanding']/1e6:,.1f}M` shares (`{val['shares_source']}`){dil_note} | Enterprise Value (`P_NOA`): `{_fmt_money(val['enterprise_p_noa'])}`"
        )

        lines.append("\n## 1. Accounting Value Anchor & Market-Implied Speculation")
        lines.append(f"- **Quadrant**: **{val['quadrant']}**")
        ent_mult_str = (
            f" | **Enterprise (Unlevered)**: `Ent P/B` = `{_fmt_mult(val.get('enterprise_p_b'))}`, `Ent P/E` = `{_fmt_mult(val.get('enterprise_p_e'))}`"
            if (val.get("enterprise_p_b") is not None or val.get("enterprise_p_e") is not None)
            else ""
        )
        lines.append(
            f"- **Multiples & Anchors**: `P/B` = `{_fmt_mult(val['p_b'])}` (`B/P` = `{_fmt_pct(val['b_p'])}`) | `P/E` = `{_fmt_mult(val['p_e'])}` (`E/P` = `{_fmt_pct(val['e_p'], 2)}`) on `{val['e1_source']}` (`E_1 = {_fmt_money(val['e1'])}`){ent_mult_str}"
        )
        if val.get("leverage_pe_note"):
            lines.append(f"  - *Leverage Effect on P/E*: {val['leverage_pe_note']}")
        vng_note = " (trailing E_1 <= 0; >100% of market cap rides on future turnaround)" if val["v_no_growth"] <= 0 else ""
        unlev_str = (
            f" | **Unlevered No-Growth Anchor**: `{_fmt_ps_sh(val['v_no_growth_unlevered_per_share'])}` (`Spec Wt = {_fmt_pct(val['speculation_weight_unlevered_pct'])}`)"
            if val.get("v_no_growth_unlevered_per_share") is not None
            else ""
        )
        lines.append(
            f"- **No-Growth Anchor Value (`V_no_growth = E_1 / r_E`, r_E={val['required_return_eq']:.1%})**: `{_fmt_money(val['v_no_growth'])}` (`{_fmt_ps_sh(val['v_no_growth_per_share'])}`){vng_note} -> **Market Speculation Weight = `{_fmt_pct(val['speculation_weight_pct'])}`**{unlev_str}"
        )
        aeg = val.get("aeg_analysis") or {}
        if aeg.get("available"):
            trap_str = " **[LOW-HURDLE EARNINGS GROWTH TRAP: AEG < 0]**" if aeg.get("aeg_below_hurdle_trap") else ""
            lines.append(
                f"- **Abnormal Earnings Growth (`AEG`)**: `Normal P/E = {_fmt_mult(aeg.get('normal_pe'), 1)}` | `Cum-Div Earnings Growth = {_fmt_pct(aeg.get('cum_div_earnings_growth'))}` | `AEG = {_fmt_money(aeg.get('aeg_latest'))}`{trap_str}"
            )
        if val.get("below_bond_floor_flag"):
            lines.append(
                f"- **Bond-Floor Alert**: No-growth enterprise yield `{_fmt_pct(val.get('no_growth_enterprise_return'), 2)}` sits below benchmark credit floor `{_fmt_pct(val.get('bond_floor_rate'), 2)}` — price demands risky growth above debt cost."
            )
        if val.get("core_normalized"):
            cn = val["core_normalized"]
            lines.append(
                f"- **Core-Normalized Valuation ({cn['reason']})**: `Core Norm. NI = {_fmt_money(cn['core_normalized_ni'])}` -> **`P/E_norm = {_fmt_mult(cn['p_e_normalized'])}`**, `V_no_growth_norm = {_fmt_ps_sh(cn['v_no_growth_per_share_normalized'])}`, `g_implied_norm = {_fmt_pct(cn['g_implied_normalized'], 2)}`"
            )
        cons = val.get("street_consensus") or {}
        if cons.get("available"):
            lines.append(
                f"- **User-Supplied Street Consensus (`${cons['consensus_eps']:,.2f}/sh`)**: `Consensus Fwd NI = {_fmt_money(cons['consensus_forward_ni'])}` (`{_fmt_pct(cons.get('consensus_vs_audited_ni_pct'))}` vs E_1) | `Consensus P/E = {_fmt_mult(cons.get('consensus_pe'))}` | `Consensus g_implied = {_fmt_pct(cons.get('consensus_g_implied'), 2)}`"
            )
        bench_parts: list[str] = []
        if val.get("v_gdp") is not None:
            bench_parts.append(
                f"**{val['gdp_growth_anchor']:.1%} GDP Anchor (`V_gdp`)**: `{_fmt_money(val['v_gdp'])}` (`{_fmt_ps_sh(val['v_gdp_per_share'])}`)"
            )
        if val.get("v_risky_growth") is not None:
            rf_pct = val.get("risk_free_rate", 0.043) * 100.0
            bench_parts.append(
                f"**Risky-Growth Cancel Benchmark (`V_risky`, r_f={rf_pct:.2f}%)**: `{_fmt_money(val['v_risky_growth'])}` (`{_fmt_ps_sh(val['v_risky_growth_per_share'])}`)"
            )
        if bench_parts:
            lines.append(f"- {' | '.join(bench_parts)}")
        if val.get("g_implied") is not None:
            lines.append(
                f"- **Reverse-Engineered Implied Residual Earnings Growth (`g_implied`)**: **`{_fmt_pct(val['g_implied'], 2)}`** (Enterprise `g_NOA`: `{_fmt_pct(val['g_noa_implied'], 2)}`) vs. {val['gdp_growth_anchor']:.1%} nominal GDP benchmark"
            )
            fade = val.get("competitive_fade")
            if fade:
                if fade.get("capped"):
                    lines.append(
                        f"- **Implied Competitive Advantage Fade (`w`)**: `w >= {fade['w']:.3f}` from `g_start={fade['g_start']:.1%}` — {fade['note']}"
                    )
                else:
                    lines.append(
                        f"- **Implied Competitive Advantage Fade (`w`)**: **`w = {fade['w']:.3f}`** (Half-Life ~`{fade['half_life_years']:.1f}` yrs fading from `{fade['g_start']:.1%}` toward `{val['gdp_growth_anchor']:.1%}` GDP)"
                    )
        elif val.get("g_implied_note"):
            lines.append(f"- **Implied Growth Note**: {val['g_implied_note']}")
        hbs_v = for_sec.get("hard_balance_sheet", {}) if for_sec.get("available") else {}
        dil_parts: list[str] = []
        if (val.get("dilution_overhang_pct") or 0.0) > 0.01:
            dil_parts.append(f"Diluted-vs-Basic Overhang `{_fmt_pct(val['dilution_overhang_pct'])}`")
        if val.get("convertible_debt"):
            dil_parts.append(
                f"Convertible Debt `{_fmt_money(val['convertible_debt'])}` (`{_fmt_pct(val.get('convertible_pct_mktcap'))}` MktCap)"
            )
        if hbs_v.get("opm_std_5y") is not None or hbs_v.get("roce_std_5y") is not None:
            dil_parts.append(
                f"5Y Volatility `σ(OPM)={_fmt_pct(hbs_v.get('opm_std_5y'))}`, `σ(ROCE)={_fmt_pct(hbs_v.get('roce_std_5y'))}`"
            )
        if dil_parts:
            lines.append(f"- **Capital & Earnings Risk Profile**: {' | '.join(dil_parts)}")

        if ttm.get("available"):
            lines.append(
                f"- **Live 10-Q TTM Freshness (`thru {ttm['latest_q_end']}`)**: TTM Rev = `{_fmt_money(ttm['ttm_revenue'])}` (Latest-Q YoY `{_fmt_pct(ttm.get('latest_q_yoy_rev_growth'))}`) | TTM OI = `{_fmt_money(ttm.get('ttm_operating_income'))}` | TTM NI = `{_fmt_money(ttm.get('ttm_net_income'))}` | TTM FCF-after-SBC = `{_fmt_money(ttm.get('ttm_fcf_after_sbc'))}` | Latest-Q DSO = `{_fmt_days(ttm.get('latest_q_dso'), 1)}`"
            )

        if val.get("implied_eps_path"):
            lines.append("\n### Market-Implied 5-Year Earnings Path")
            lines.append("| Horizon | Start Book Value | Residual Earnings | Implied Net Income | Implied EPS | Implied YoY EPS Growth |")
            lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
            for row in val["implied_eps_path"]:
                lines.append(
                    f"| Year +{row['year_offset']} | {_fmt_money(row['book_start'])} | {_fmt_money(row['residual_earnings'])} | {_fmt_money(row['implied_earnings'])} | {_fmt_ps(row['implied_eps'])} | {_fmt_pct(row['yoy_growth'])} |"
                )

        lines.append("\n### CAPM-Free Expected Return Sensitivity `r(g)`")
        lines.append(
            f"- **No-Growth Return `r_E(0%)`**: `{_fmt_pct(val['no_growth_return_r0'], 2)}` (vs. ~5.50% IG Corp Bond Yield) | **Growth Sensitivity Slope `(1 - B/P)`**: `{_fmt_num(val['slope_equity_1_minus_bp'], 3)}`"
        )
        lines.append("| Long-Term RE Growth `g` | `-2.0%` | `0.0% (No-Growth)` | `2.0%` | `4.0% (GDP)` | `6.0%` |")
        curve_map = {round(pt["g"], 4): pt for pt in val["r_curve"]}
        r_eq_cells = [
            _fmt_pct(curve_map[g]["r_E"], 2) if g in curve_map else "N/A"
            for g in (-0.02, 0.0, 0.02, 0.04, 0.06)
        ]
        r_ent_cells = [
            _fmt_pct(curve_map[g]["r_F"], 2) if (g in curve_map and curve_map[g]["r_F"] is not None) else "N/A"
            for g in (-0.02, 0.0, 0.02, 0.04, 0.06)
        ]
        lines.append("| :--- | ---: | ---: | ---: | ---: | ---: |")
        lines.append(f"| Implied Equity Return `r_E(g)` | {' | '.join(r_eq_cells)} |")
        lines.append(f"| Implied Enterprise Return `r_F(g)` | {' | '.join(r_ent_cells)} |")

    lines.append("\n## 2. Operating vs. Financing Reformulation")
    lines.append("| FY | Revenue | OI (After-Tax) | GAAP NI | Unus. Gap (OI-NOPAT) | CSE | NFO (+Debt/-Cash) | NOA | ReOI | RNOA | ROCE | OPM | ATO | FCF - CapEx | FCF After SBC |")
    lines.append("| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for r in refs:
        lines.append(
            f"| FY{r['fiscal_year']} | {_fmt_money(r['revenue'])} | {_fmt_money(r['oi'])} | {_fmt_money(r['net_income'])} | {_fmt_money(r['unusual_items_gap'])} | {_fmt_money(r['cse'])} | {_fmt_money(r['nfo'])} | {_fmt_money(r['noa'])} | {_fmt_money(r.get('reoi'))} | {_fmt_pct(r['rnoa'])} | {_fmt_pct(r['roce'])} | {_fmt_pct(r['opm'])} | {_fmt_mult(r['ato'])} | {_fmt_money(r['fcf_cash'])} | {_fmt_money(r['fcf_after_sbc'])} |"
        )

    latest = refs[-1]
    float_str = (
        f" | Float Value (`-r_F*NOA_prev`): `{_fmt_money(latest['float_value_created'])}` (`{latest['noa_float_class']}`)"
        if latest.get("float_value_created")
        else (f" | NOA Class: `{latest['noa_float_class']}`" if latest.get("noa_float_class") != "POSITIVE_NOA" else "")
    )
    ollev_str = f" | `OLLEV = {_fmt_mult(latest.get('ollev'))}`" if latest.get("ollev") is not None else ""
    fcf_reg_str = f" | FCF Regime: `{latest['fcf_regime']}`" if latest.get("fcf_regime") else ""
    lines.append(
        f"- **Identity Audit (Latest FY{latest['fiscal_year']})**: Balance Sheet `NOA - (CSE + NFO) = ${latest['identity_bs_error']:.2f}`; Income Statement `OI - NFE - NI = ${latest['identity_is_error']:.2f}`; SBC = `{_fmt_money(latest['sbc'])}` (`{_fmt_pct(latest['sbc_pct_rev'])}` of Rev, `{_fmt_pct(latest['sbc_pct_ocf'])}` of OCF){ollev_str}{float_str}{fcf_reg_str}."
    )
    ic = res.get("intangible_capital") or {}
    if ic.get("available"):
        ps_part = f" (`{_fmt_ps_sh(ic['b_int_per_share'])}`)" if ic.get("b_int_per_share") is not None else ""
        pb_part = f" | `P/B_int = {_fmt_mult(ic.get('p_b_int'))}`" if ic.get("p_b_int") is not None else ""
        dist_tag = " **[GAAP BOOK DISTORTION]**" if ic.get("gaap_book_distortion_flag") else ""
        lines.append(
            f"- **Off-Balance Intangible Capital (`K_know + K_org`)**: Total `{_fmt_money(ic['total_intangible_capital'])}` (`Knowledge = {_fmt_money(ic['knowledge_capital'])}`, `Org = {_fmt_money(ic['organization_capital'])}`) | **`B_int = {_fmt_money(ic.get('b_int'))}`**{ps_part}{pb_part} | `Intang% = {_fmt_pct(ic.get('intangible_share_of_adj_book'))}` | `RNOA_int = {_fmt_pct(ic.get('rnoa_int'))}`{dist_tag}"
        )
    if latest["noa_regime"] == "NEGATIVE_OR_DEMINIMIS":
        lines.append(
            "> **Note**: Average Net Operating Assets `avg(NOA) <= 0` (float/deferred-revenue or cash-rich model); `RNOA` and `ATO` are omitted rather than inverted."
        )

    lines.append("\n## 3. Public Forensic & Accounting Quality Diagnostics")
    if for_sec.get("available"):
        ben = for_sec["beneish"]
        mon = for_sec["montier"]
        alt = for_sec["altman"]
        wc = for_sec["working_capital"]
        lev = for_sec["leverage"]
        def_note = f" (defaulted: {', '.join(ben['defaults_used'])})" if ben["defaults_used"] else ""
        lines.append(
            f"- **Beneish M-Score**: **`{ben['m_score']:.2f}`** ({'FLAG (> -1.78)' if ben['flag'] else 'Normal (<= -1.78)'}){def_note} — DSRI={ben['components']['DSRI']:.2f}, GMI={ben['components']['GMI']:.2f}, AQI={ben['components']['AQI']:.2f}, SGI={ben['components']['SGI']:.2f}, TATA={ben['components']['TATA']:.3f}"
        )
        triggered_c = [k for k, v in mon["flags"].items() if v]
        lines.append(
            f"- **Montier C-Score**: **`{mon['c_score']} / {mon['max_score']}`** — Triggered: `{', '.join(triggered_c) if triggered_c else 'None'}`"
        )
        if alt.get("available"):
            lines.append(f"- **{alt['model']}**: `{alt['score']:.2f}` -> **{alt['zone']}**")
        elif alt.get("reason"):
            lines.append(f"- **Altman Score**: {alt['reason']}")
        lines.append(
            f"- **Accruals Quality**: Sloan Accruals = `{_fmt_pct(for_sec['sloan_accruals_ratio'])}` | Operating Accruals = `{_fmt_pct(for_sec['operating_accruals_ratio'])}`"
        )
        lease_str = (
            f" | Lease-Adj Debt/EBITDA = `{_fmt_mult(lev['lease_adjusted_debt_ebitda'])}`"
            if lev.get("lease_adjusted_debt_ebitda") is not None
            else ""
        )
        lines.append(
            f"- **Working Capital & Leverage**: DSO = `{_fmt_days(wc['dso_latest'], 1)}` (`Δ {_fmt_days(wc['dso_delta'], 1)}`) | DSI = `{_fmt_days(wc['dsi_latest'], 1)}` (`Δ {_fmt_days(wc['dsi_delta'], 1)}`) | DefRev YoY = `{_fmt_pct(wc['deferred_revenue_yoy'])}` | Debt/EBITDA = `{_fmt_mult(lev['debt_ebitda'])}`{lease_str}"
        )
        hbs = for_sec.get("hard_balance_sheet", {})
        if hbs:
            lines.append(
                f"- **Hard Balance Sheet Audit**: Buybacks = `{_fmt_money(hbs.get('buybacks'))}` (`Debt-Funded Flag: {'YES' if hbs.get('buyback_leverage_flag') else 'No'}`) | DTA Val. Allowance = `{_fmt_money(hbs.get('dta_val_allowance_latest'))}` (Release `{_fmt_money(hbs.get('dta_val_allowance_release'))}`) | Convertible Debt = `{_fmt_money(hbs.get('convertible_debt'))}`"
            )
        if q4s.get("available"):
            lines.append(
                f"- **Q4 Seasonality Check**: FY{q4s['latest_fy']['fiscal_year']} Q4 Rev Share = `{_fmt_pct(q4s['latest_fy']['q4_share'])}` vs FY{q4s['prior_fy']['fiscal_year']} `{_fmt_pct(q4s['prior_fy']['q4_share'])}` (`Δ {q4s['q4_share_delta']:+.1%}`{' **[Q4 HOCKEY-STICK FLAG]**' if q4s['hockey_stick_flag'] else ''})"
            )
        if for_sec["divergences"]:
            for d in for_sec["divergences"]:
                lines.append(f"  - **Signal**: {d}")
    else:
        lines.append(f"- {for_sec.get('reason', 'Forensic diagnostics unavailable.')}")

    lines.append("\n## 4. SEC Filing Governance & Event Alerts (36M Lookback)")
    if sec_ev["high_risk_events"]:
        for ev in sec_ev["high_risk_events"][:10]:
            lines.append(f"- **[{ev['date']}] {ev['code']}**: {ev['description']} (`{ev['accession']}`)")
    else:
        lines.append("- No `8-K 4.01` (auditor change), `4.02` (non-reliance), `5.02` (exec departure), or `NT 10-K/Q` late-filing alerts detected in recent 36M submissions.")
    lines.append(
        f"- **Capital Raising / SEC Correspondence**: Shelf/ATM offerings (`S-3`/`424B5`): `{sec_ev['shelf_offerings_count_3y']}` | SEC Comment Letters (`CORRESP`/`UPLOAD`): `{len(sec_ev['comment_letters_3y'])}`"
    )
    ipo_info = sec_ev.get("ipo_lockup") or {}
    if ipo_info.get("detected"):
        lock_flag = " **[ACTIVE LOCKUP WINDOW ALERT]**" if ipo_info.get("lockup_window_alert") else ""
        lines.append(
            f"- **Recent IPO / Lockup Tracker**: Est. IPO Date `{ipo_info['ipo_date']}` (`{ipo_info['days_since_ipo']}` days ago) | Est. 180-Day Lockup Expiry `{ipo_info['est_lockup_expiry']}`{lock_flag}"
        )

    if res.get("restatement_diffs"):
        lines.append("- **XBRL Prior-Period Value Revisions (`>1%` change across subsequent filings)**:")
        for rd in res["restatement_diffs"][:6]:
            lines.append(
                f"  - `{rd['concept_tag']}` (`{rd['period_end']}`): `{_fmt_money(rd['prior_val'])}` ({rd['prior_filed']}) -> `{_fmt_money(rd['latest_val'])}` ({rd['latest_filed']}, `{rd['pct_change']:+.1%}`)"
            )

    quant = res.get("quant_diagnostics") or {}
    if quant.get("available"):
        lines.append("\n## 5. Institutional Quantitative Diagnostics")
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
            f"- **OCI Bleed & Intangibles**: `Dirty-Surplus Gap (CI - NI) = {_fmt_money(ds.get('dirty_surplus_gap'))}` | `AOCI = {_fmt_money(ds.get('aoci'))}` | `GW+Intang / Eq = {_fmt_pct(ip.get('gw_intang_to_eq'))}` (ASC 350 Risk: `{'YES' if ip.get('asc350_impairment_risk') else 'No'}`)"
        )
        if lq.get("adtv_20d_usd") is not None or lq.get("implied_erp_spread") is not None or lq.get("max_drawdown_6m") is not None:
            adtv_str = _fmt_money(lq.get("adtv_20d_usd"))
            days_str = f"{lq['days_to_liquidate_10m']:.1f}d" if lq.get("days_to_liquidate_10m") is not None else "N/A"
            tail_str = (
                f" | `6M MaxDD = {_fmt_pct(lq.get('max_drawdown_6m'))}`, `Downside Vol = {_fmt_pct(lq.get('downside_vol_ann'))}`, `Skew = {_fmt_num(lq.get('daily_skewness'))}`, `95% Daily CVaR = {_fmt_pct(lq.get('hist_cvar_95_daily'), 2)}`"
                if lq.get("max_drawdown_6m") is not None
                else ""
            )
            lines.append(
                f"- **Liquidity, Tail Risk & ERP**: `20d ADTV = {adtv_str}` (`{lq.get('liquidity_tier') or 'N/A'}`, `10% Vol Exit $10M = {days_str}`) | `Implied ERP (E/P - r_f) = {_fmt_pct(lq.get('implied_erp_spread'), 2)}`{tail_str}"
            )
        for df in quant.get("diagnostic_flags", []):
            lines.append(f"  - **Diagnostic Alert**: {df}")

    dmw = res.get("debt_maturity_wall") or {}
    if dmw.get("available"):
        wall_tag = " **[NEAR-TERM REFINANCING WALL]**" if dmw.get("maturity_wall_flag") else ""
        cov_s = f"{dmw['near_term_cash_coverage']:.2f}x" if dmw.get("near_term_cash_coverage") is not None else "N/A"
        lines.append(
            f"- **5Y Debt Maturity Wall (`{dmw.get('as_of_period_end')}`)**: Due <=12M `{_fmt_money(dmw.get('due_12m'))}` | Due <=24M `{_fmt_money(dmw.get('due_24m'))}` (`{_fmt_pct(dmw.get('pct_due_24m'))}` of `{_fmt_money(dmw.get('total_scheduled'))}` sched.) | Liquid Cash Coverage = `{cov_s}`{wall_tag}"
        )

    qtraj = res.get("quarterly_trajectory") or {}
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

    lines.append(
        "\n> *Analytical Notice: Figures are derived deterministically from SEC EDGAR XBRL filings and market quotes. They indicate accounting quality and market-implied growth expectations — not an assertion of securities fraud or personalized investment advice.*"
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Accounting Value & Public SEC EDGAR Forensic Screener (US Equities)"
    )
    parser.add_argument("ticker", help="US ticker symbol or CIK (e.g. NVDA, PLTR, CIK0001577552)")
    parser.add_argument("--cik", default=None, help="Explicit SEC CIK (bypasses ticker lookup for delisted firms)")
    parser.add_argument("--price", type=float, default=None, help="Override live share price")
    parser.add_argument("--required-return", type=float, default=0.09, help="Equity hurdle r_E (default 0.09)")
    parser.add_argument("--enterprise-return", type=float, default=0.08, help="Enterprise hurdle r_F (default 0.08)")
    parser.add_argument("--gdp-growth", type=float, default=0.04, help="Long-run GDP benchmark (default 0.04)")
    parser.add_argument("--risk-free-rate", type=float, default=0.043, help="Risk-free benchmark r_f for V_risky (default 0.043)")
    parser.add_argument("--forward-ni", type=float, default=None, help="Override Year-1 expected Net Income (USD)")
    parser.add_argument("--consensus-eps", type=float, default=None, help="Optional Street consensus FY1 EPS ($) for expectation comparison")
    parser.add_argument("--use-ttm", action="store_true", help="Anchor valuation E_1 on latest 10-Q TTM Net Income")
    parser.add_argument("--ads-ratio", type=float, default=1.0, help="Ordinary shares per ADS (e.g. 8 for BABA 20-F)")
    parser.add_argument("--years", type=int, default=6, help="Historical fiscal years to extract (default 6)")
    parser.add_argument("--no-quote", action="store_true", help="Skip live Yahoo Finance quote fetch (SEC EDGAR only)")
    parser.add_argument("--as-of", default=None, help="Point-in-time historical cutoff YYYY-MM-DD (zero lookahead across SEC & prices)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--json", action="store_true", help="Shorthand for --format json")
    parser.add_argument("--no-cache", action="store_true", help="Disable local HTTP cache")
    args = parser.parse_args()
    if args.json:
        args.format = "json"

    target = args.cik if args.cik else args.ticker
    res = analyze_ticker(
        ticker=target,
        price_override=args.price,
        required_return_eq=args.required_return,
        required_return_ent=args.enterprise_return,
        gdp_growth=args.gdp_growth,
        risk_free_rate=args.risk_free_rate,
        forward_ni=args.forward_ni,
        consensus_eps=args.consensus_eps,
        years=args.years,
        use_ttm=args.use_ttm,
        ads_ratio=args.ads_ratio,
        skip_quote=args.no_quote,
        as_of_date=args.as_of,
        use_cache=not args.no_cache,
        cache_dir=DEFAULT_CACHE_DIR,
    )
    if args.format == "json":
        print(json.dumps(res, indent=2))
    else:
        print(format_markdown_report(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
