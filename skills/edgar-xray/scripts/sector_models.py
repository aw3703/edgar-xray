"""Vertical industry specialization diagnostics across 5 US equity sectors + general corporate fallback."""

from __future__ import annotations

import statistics


SAAS_CYBER_SICS = {7370, 7371, 7372, 7373, 7374, 7379}
SEMI_HARDWARE_SICS = {3570, 3571, 3572, 3575, 3576, 3577, 3670, 3672, 3674, 3679, 3825}
BIOTECH_PHARMA_SICS = {2833, 2834, 2835, 2836}


def _sdiv(num: float | None, den: float | None) -> float | None:
    if num is None or den is None or abs(den) <= 1e-12:
        return None
    return num / den


def _pct(v: float | None, digits: int = 1) -> str:
    return "N/A" if v is None else f"{v * 100:.{digits}f}%"


def _money(v: float | None) -> str:
    if v is None:
        return "N/A"
    s = "-" if v < 0 else ""
    av = abs(v)
    if av >= 1e9:
        return f"{s}${av / 1e9:.2f}B"
    if av >= 1e6:
        return f"{s}${av / 1e6:.2f}M"
    return f"{s}${av:,.0f}"


def classify_sector(
    sic_int: int | None,
    sic_description: str = "",
    ticker: str = "",
    latest_rec: dict | None = None,
) -> str:
    """Route a US issuer into its vertical specialization lens (checking REIT before Banks)."""
    desc = (sic_description or "").upper()
    tk = (ticker or "").strip().upper()
    if sic_int == 6798 or "REAL ESTATE INVESTMENT TRUST" in desc:
        return "REIT"
    if sic_int is not None and 6000 <= sic_int <= 6999:
        return "BANK_FINANCIAL"
    # Subscription cybersecurity/software firms filed under computer/peripheral SIC 3576/3577
    def_rev_ratio = 0.0
    if latest_rec and (latest_rec.get("revenue") or 0.0) > 0.0:
        def_rev_ratio = (latest_rec.get("deferred_revenue_total") or 0.0) / float(latest_rec["revenue"])
    if (
        sic_int in SAAS_CYBER_SICS
        or (sic_int is not None and 7370 <= sic_int <= 7379)
        or tk in {"PANW", "FTNT", "CHKP", "CYBR"}
        or (sic_int in {3576, 3577} and def_rev_ratio > 0.25)
    ):
        return "SAAS_CYBER"
    if sic_int in SEMI_HARDWARE_SICS:
        return "SEMI_AI_HARDWARE"
    if sic_int in BIOTECH_PHARMA_SICS:
        return "BIOTECH_PHARMA"
    return "GENERAL_CORPORATE"


def _analyze_saas_cyber(
    annual: list[dict],
    ref_rows: list[dict],
    valuation: dict,
    ttm: dict | None,
) -> dict:
    t = annual[-1]
    t1 = annual[-2] if len(annual) >= 2 else None
    rt = ref_rows[-1]
    use_ttm_flow = bool(ttm and ttm.get("available") and (ttm.get("ttm_revenue") or 0) > 0)

    rev = ttm["ttm_revenue"] if use_ttm_flow else (t.get("revenue") or 0.0)
    ni = ttm["ttm_net_income"] if (use_ttm_flow and ttm.get("ttm_net_income") is not None) else rt.net_income
    fcf_cash = ttm["ttm_fcf_cash"] if (use_ttm_flow and ttm.get("ttm_fcf_cash") is not None) else rt.fcf_cash
    fcf_after_sbc = (
        ttm["ttm_fcf_after_sbc"]
        if (use_ttm_flow and ttm.get("ttm_fcf_after_sbc") is not None)
        else rt.fcf_after_sbc
    )
    sbc = ttm["ttm_sbc"] if (use_ttm_flow and ttm.get("ttm_sbc") is not None) else (t.get("sbc") or 0.0)

    fy_rev_g = _sdiv((t.get("revenue") or 0.0) - (t1.get("revenue") or 0.0), t1.get("revenue")) if (t1 and (t1.get("revenue") or 0) > 0) else None
    rev_g = ttm.get("latest_q_yoy_rev_growth") if (use_ttm_flow and ttm.get("latest_q_yoy_rev_growth") is not None) else fy_rev_g

    fcf_margin = _sdiv(fcf_cash, rev)
    fcf_post_sbc_margin = _sdiv(fcf_after_sbc, rev)
    rule_of_40 = (rev_g + fcf_margin) * 100.0 if (rev_g is not None and fcf_margin is not None) else None
    true_rule_of_40 = (
        (rev_g + fcf_post_sbc_margin) * 100.0
        if (rev_g is not None and fcf_post_sbc_margin is not None)
        else None
    )
    sbc_pct_rev = _sdiv(sbc, rev)

    mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
    ev = valuation.get("enterprise_p_noa") if valuation.get("available") else None
    ev_sales = _sdiv(ev, rev)
    p_fcf = _sdiv(mkt_cap, fcf_cash) if (fcf_cash and fcf_cash > 0) else None
    p_fcf_post_sbc = _sdiv(mkt_cap, fcf_after_sbc) if (fcf_after_sbc and fcf_after_sbc > 0) else None

    magic_number = None
    if t1 and t1.get("sm_expense") and t1["sm_expense"] > 0 and t.get("revenue") is not None and t1.get("revenue") is not None:
        magic_number = (t["revenue"] - t1["revenue"]) / t1["sm_expense"]

    def_rev_g = None
    if t1 and (t1.get("deferred_revenue_total") or 0) > 0 and t.get("deferred_revenue_total") is not None:
        def_rev_g = (t["deferred_revenue_total"] - t1["deferred_revenue_total"]) / t1["deferred_revenue_total"]

    rpo = (ttm.get("latest_q_rpo") if (ttm and ttm.get("available")) else None) or t.get("rpo")
    gw_pct_ta = _sdiv(t.get("goodwill"), t.get("total_assets"))
    gaap_vs_fcf_gap = (fcf_cash - ni) if (fcf_cash is not None and ni is not None) else None

    flags: list[str] = []
    if rule_of_40 is not None and true_rule_of_40 is not None and rule_of_40 >= 40.0 and true_rule_of_40 < 25.0:
        flags.append(
            f"SBC Rule-of-40 Illusion: Headline Rule-of-40 is {rule_of_40:.1f} vs True Post-SBC Rule-of-40 = {true_rule_of_40:.1f} (SBC = {_pct(sbc_pct_rev)} of Rev)."
        )
    if fcf_cash and fcf_cash > 0 and ni is not None and ni < 0.30 * fcf_cash:
        flags.append(
            f"Severe GAAP-vs-FCF Divergence: GAAP NI ({_money(ni)}) is <30% of Cash FCF ({_money(fcf_cash)}) — inspect M&A amortization and SBC drag."
        )
    if mkt_cap and fcf_after_sbc is not None and (fcf_after_sbc <= 0 or (p_fcf_post_sbc is not None and p_fcf_post_sbc > 50.0)):
        mult_str = f"{p_fcf_post_sbc:.1f}x" if p_fcf_post_sbc is not None else "Negative"
        flags.append(
            f"Rich Post-SBC FCF Multiple: P/(FCF - SBC) = {mult_str} (P/FCF = {f'{p_fcf:.1f}x' if p_fcf else 'N/A'})."
        )
    if fy_rev_g is not None and def_rev_g is not None and (fy_rev_g - def_rev_g) > 0.10:
        flags.append(
            f"Backlog Deceleration Alert: Deferred Revenue growth ({_pct(def_rev_g)}) lagged GAAP Revenue growth ({_pct(fy_rev_g)}) by >10pp."
        )

    return {
        "sector_code": "SAAS_CYBER",
        "sector_label": "SaaS / Cybersecurity / Enterprise Software",
        "valuation_lens": "True Post-SBC FCF, Rule-of-40, Magic Number & Backlog Integrity",
        "metrics": {
            "basis": "TTM" if use_ttm_flow else f"FY{t['fiscal_year']}",
            "rev_growth": rev_g,
            "fcf_margin": fcf_margin,
            "fcf_after_sbc_margin": fcf_post_sbc_margin,
            "rule_of_40_fcf": rule_of_40,
            "true_rule_of_40_post_sbc": true_rule_of_40,
            "sbc_pct_rev": sbc_pct_rev,
            "ev_sales": ev_sales,
            "p_fcf": p_fcf,
            "p_fcf_after_sbc": p_fcf_post_sbc,
            "magic_number": magic_number,
            "gaap_vs_fcf_gap": gaap_vs_fcf_gap,
            "def_rev_growth": def_rev_g,
            "rpo": rpo,
            "goodwill_pct_assets": gw_pct_ta,
        },
        "sector_flags": flags,
    }


def _analyze_semi_ai_hardware(
    annual: list[dict],
    modern_em: dict | None,
) -> dict:
    t = annual[-1]
    t1 = annual[-2] if len(annual) >= 2 else None
    rev = t.get("revenue") or 0.0

    gms = [
        r["gross_profit"] / r["revenue"]
        for r in annual[-5:]
        if r.get("gross_profit") is not None and (r.get("revenue") or 0) > 0
    ]
    gm_latest = _sdiv(t.get("gross_profit"), rev) if rev > 0 else None
    gm_med = statistics.median(gms) if gms else None
    gm_vs_med_bps = (gm_latest - gm_med) * 10000.0 if (gm_latest is not None and gm_med is not None) else None

    inv_pct_rev = _sdiv(t.get("inventory"), rev) if rev > 0 else None
    dsi = _sdiv((t.get("inventory") or 0.0) * 365.0, t.get("cogs")) if (t.get("inventory") is not None and (t.get("cogs") or 0) > 0) else None
    capex_pct_rev = _sdiv(abs(t.get("capex") or 0.0), rev) if rev > 0 else None
    rd_pct_rev = _sdiv(t.get("rd_expense"), rev) if rev > 0 else None
    po_pct_rev = _sdiv(t.get("purchase_obligations"), rev) if rev > 0 else None
    nme_pct_ta = _sdiv(t.get("nonmarketable_equity"), t.get("total_assets"))

    inv_mod = (modern_em or {}).get("inventory_mix_skew") or {}
    fg_yoy = inv_mod.get("finished_goods_yoy")
    raw_yoy = inv_mod.get("raw_materials_yoy")
    fg_minus_raw = inv_mod.get("fg_minus_raw_yoy")
    if fg_yoy is None and t1 and (t1.get("inv_finished") or 0) > 0 and t.get("inv_finished") is not None:
        fg_yoy = (t["inv_finished"] - t1["inv_finished"]) / t1["inv_finished"]
    if raw_yoy is None and t1 and (t1.get("inv_raw") or 0) > 0 and t.get("inv_raw") is not None:
        raw_yoy = (t["inv_raw"] - t1["inv_raw"]) / t1["inv_raw"]
    if fg_minus_raw is None and fg_yoy is not None and raw_yoy is not None:
        fg_minus_raw = fg_yoy - raw_yoy

    flags: list[str] = []
    if fg_minus_raw is not None and fg_minus_raw > 0.40:
        flags.append(
            f"Cycle Finished-Goods Surge: Finished goods grew {fg_yoy:+.1%} YoY vs Raw Materials {raw_yoy:+.1%} (+{fg_minus_raw * 100:.1f}pp skew)."
        )
    if gm_vs_med_bps is not None and gm_vs_med_bps > 500.0:
        flags.append(
            f"Peak-Cycle Gross Margin Alert: Latest GM ({_pct(gm_latest)}) sits +{gm_vs_med_bps:.0f} bps above 5Y median ({_pct(gm_med)})."
        )
    if po_pct_rev is not None and po_pct_rev > 0.25:
        flags.append(
            f"Foundry / Take-or-Pay Commitment Overhang: Unrecorded purchase obligations = {_money(t.get('purchase_obligations'))} ({_pct(po_pct_rev)} of Rev)."
        )
    if nme_pct_ta is not None and nme_pct_ta > 0.05:
        flags.append(
            f"Ecosystem / Vendor-Financing Equity Stake Exposure: Non-marketable equity = {_money(t.get('nonmarketable_equity'))} ({_pct(nme_pct_ta)} of Assets)."
        )

    return {
        "sector_code": "SEMI_AI_HARDWARE",
        "sector_label": "Semiconductors / AI Hardware / Compute Systems",
        "valuation_lens": "Cycle Gross-Margin Mean Reversion, Inventory Mix & Supply Commitments",
        "metrics": {
            "gross_margin_latest": gm_latest,
            "gross_margin_5y_median": gm_med,
            "gross_margin_vs_median_bps": gm_vs_med_bps,
            "inv_pct_rev": inv_pct_rev,
            "dsi_latest": dsi,
            "finished_goods_yoy": fg_yoy,
            "raw_materials_yoy": raw_yoy,
            "fg_minus_raw_skew": fg_minus_raw,
            "capex_pct_rev": capex_pct_rev,
            "rd_pct_rev": rd_pct_rev,
            "purchase_obligations_pct_rev": po_pct_rev,
            "nonmarketable_equity_pct_assets": nme_pct_ta,
        },
        "sector_flags": flags,
    }


def _analyze_bank_financial(annual: list[dict], valuation: dict) -> dict:
    t = annual[-1]
    t1 = annual[-2] if len(annual) >= 2 else None
    cse = t.get("equity") or 0.0
    gw = t.get("goodwill") or 0.0
    intang = t.get("intangibles") or 0.0
    tce = cse - gw - intang

    tce_prev = None
    if t1 and t1.get("equity") is not None:
        tce_prev = t1["equity"] - (t1.get("goodwill") or 0.0) - (t1.get("intangibles") or 0.0)
    avg_tce = 0.5 * (tce + tce_prev) if (tce_prev is not None and tce_prev > 0 and tce > 0) else tce
    avg_eq = 0.5 * (cse + (t1.get("equity") or cse)) if t1 else cse
    ta = t.get("total_assets")
    avg_ta = 0.5 * (ta + t1.get("total_assets")) if (ta and t1 and t1.get("total_assets")) else ta

    ni = t.get("net_income")
    mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
    p_tbv = _sdiv(mkt_cap, tce) if tce > 0 else None
    p_b = valuation.get("p_b") if valuation.get("available") else _sdiv(mkt_cap, cse)
    roe = _sdiv(ni, avg_eq) if (avg_eq and avg_eq > 0) else None
    rotce = _sdiv(ni, avg_tce) if (avg_tce and avg_tce > 0) else None

    aoci = t.get("aoci")
    aoci_pct_tce = _sdiv(aoci, tce) if (aoci is not None and tce > 0) else None
    eq_to_assets = _sdiv(cse, ta)
    nii = t.get("net_interest_income")
    nim_proxy = _sdiv(nii, avg_ta)
    prov = t.get("credit_loss_provision")
    prov_pct_nii = _sdiv(prov, nii) if (prov is not None and nii and nii > 0) else None
    loans = t.get("loans_net")
    deps = t.get("deposits")
    ldr = _sdiv(loans, deps) if (loans is not None and deps and deps > 0) else None

    flags: list[str] = []
    if aoci_pct_tce is not None and aoci_pct_tce < -0.15:
        flags.append(
            f"HTM / AFS Rate-Shock Overhang: Unrealized AOCI loss ({_money(aoci)}) equals {_pct(aoci_pct_tce)} of Tangible Common Equity."
        )
    if eq_to_assets is not None and eq_to_assets < 0.07:
        flags.append(
            f"Thin Equity Cushion: Common Equity / Total Assets = {_pct(eq_to_assets)} (<7.0%)."
        )
    if ldr is not None and ldr > 0.95:
        flags.append(
            f"Tight Funding Ratio: Net Loans / Deposits = {_pct(ldr)} (>95%)."
        )
    if prov_pct_nii is not None and prov_pct_nii > 0.25:
        flags.append(
            f"Credit Deterioration Stress: Credit-loss provision absorbed {_pct(prov_pct_nii)} of Net Interest Income."
        )

    return {
        "sector_code": "BANK_FINANCIAL",
        "sector_label": "Banks, Insurers & Regulated Financials",
        "valuation_lens": "P/TBV vs ROTCE, NIM Proxy, Credit Loss Buffer & AOCI Capital Stress",
        "metrics": {
            "tangible_common_equity": tce,
            "p_tbv": p_tbv,
            "p_b": p_b,
            "roe": roe,
            "rotce": rotce,
            "aoci_pct_tce": aoci_pct_tce,
            "equity_to_assets": eq_to_assets,
            "nim_proxy": nim_proxy,
            "credit_provision_pct_nii": prov_pct_nii,
            "loans_to_deposits": ldr,
        },
        "sector_flags": flags,
    }


def _analyze_reit(
    annual: list[dict],
    ref_rows: list[dict],
    valuation: dict,
) -> dict:
    t = annual[-1]
    rt = ref_rows[-1]
    ni = t.get("net_income") or 0.0
    re_da = t.get("real_estate_da") or t.get("da") or 0.0
    gain_sale = t.get("gain_on_real_estate_sale") or 0.0
    ffo = ni + re_da - gain_sale
    capex_abs = abs(t.get("capex") or 0.0)
    maint_capex_proxy = min(capex_abs, 0.15 * re_da) if (capex_abs > 0 and re_da > 0) else (0.10 * max(0.0, ffo))
    affo_proxy = ffo - maint_capex_proxy

    shares = valuation.get("shares_outstanding") if valuation.get("available") else (t.get("shares_diluted") or t.get("shares_outstanding_bs"))
    mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
    ffo_ps = _sdiv(ffo, shares) if shares and shares > 0 else None
    affo_ps = _sdiv(affo_proxy, shares) if shares and shares > 0 else None
    p_ffo = _sdiv(mkt_cap, ffo) if (mkt_cap and ffo > 0) else None
    p_affo = _sdiv(mkt_cap, affo_proxy) if (mkt_cap and affo_proxy > 0) else None

    div_paid = abs(t.get("dividends_paid") or 0.0)
    div_yield = _sdiv(div_paid, mkt_cap) if mkt_cap else None
    payout_ffo = _sdiv(div_paid, ffo) if (ffo > 0 and div_paid > 0) else None
    payout_affo = _sdiv(div_paid, affo_proxy) if (affo_proxy > 0 and div_paid > 0) else None

    reit_extra_debt = sum(
        float(t.get(k) or 0.0) for k in ("reit_notes_payable", "reit_loans_payable", "reit_secured_debt")
    )
    if reit_extra_debt > 0.0 and (t.get("lt_debt_clean") or 0.0) == 0.0:
        reit_gross_debt = (t.get("st_debt_clean") or 0.0) + reit_extra_debt
        net_debt = reit_gross_debt - (t.get("financial_assets") or t.get("cash") or 0.0)
    else:
        net_debt = rt.nfo

    ebit_base = t.get("operating_income")
    if ebit_base is None and t.get("pretax_income") is not None:
        ebit_base = float(t["pretax_income"]) + float(t.get("interest_expense") or 0.0)
    ebitda_proxy = (ebit_base or 0.0) + re_da
    net_debt_ebitda = _sdiv(net_debt, ebitda_proxy) if ebitda_proxy > 0 else None

    flags: list[str] = []
    if payout_ffo is not None and payout_ffo > 0.90:
        flags.append(
            f"Tight REIT Dividend Coverage: Common dividends consume {_pct(payout_ffo)} of FFO (>90%)."
        )
    if payout_affo is not None and payout_affo > 1.00:
        flags.append(
            f"AFFO Dividend Deficit Risk: Common dividends ({_money(div_paid)}) exceed AFFO proxy ({_money(affo_proxy)})."
        )
    if p_ffo is not None and p_ffo > 25.0:
        flags.append(f"Elevated REIT Multiple: P/FFO = {p_ffo:.1f}x (>25x).")
    if net_debt_ebitda is not None and net_debt_ebitda > 7.5:
        flags.append(f"High REIT Leverage: Net Debt / EBITDA = {net_debt_ebitda:.1f}x (>7.5x).")

    return {
        "sector_code": "REIT",
        "sector_label": "Real Estate Investment Trust (REIT)",
        "valuation_lens": "FFO / AFFO Payout Coverage, Implied Cap-Rate Proxy & Net Debt / EBITDA",
        "metrics": {
            "ffo": ffo,
            "affo_proxy": affo_proxy,
            "ffo_per_share": ffo_ps,
            "affo_per_share": affo_ps,
            "p_ffo": p_ffo,
            "p_affo": p_affo,
            "dividend_yield": div_yield,
            "dividend_payout_ffo": payout_ffo,
            "dividend_payout_affo": payout_affo,
            "net_debt_to_ebitda_proxy": net_debt_ebitda,
        },
        "sector_flags": flags,
    }


def _analyze_biotech_pharma(
    annual: list[dict],
    valuation: dict,
    ttm: dict | None,
    sec_events: dict | None,
    alt_data: dict | None,
) -> dict:
    t = annual[-1]
    t1 = annual[-2] if len(annual) >= 2 else None
    cash_st = t.get("financial_assets") or t.get("cash") or 0.0
    ocf = (
        ttm["ttm_ocf"]
        if (ttm and ttm.get("available") and ttm.get("ttm_ocf") is not None)
        else t.get("ocf")
    )
    q_burn = max(0.0, -ocf / 4.0) if ocf is not None else None
    runway_q = (cash_st / q_burn) if (q_burn is not None and q_burn > 1e-3) else None
    runway_status = (
        "Cash-Flow Positive"
        if (ocf is not None and ocf >= 0)
        else (f"{runway_q:.1f} quarters" if runway_q is not None else "N/A")
    )

    rev = (ttm.get("ttm_revenue") if (ttm and ttm.get("available")) else None) or t.get("revenue") or 0.0
    rd = t.get("rd_expense") or 0.0
    opex = rd + (t.get("sga_expense") or 0.0)
    rd_pct_rev = _sdiv(rd, rev) if rev > 0 else None
    rd_pct_opex = _sdiv(rd, opex) if opex > 0 else None

    sh_t = t.get("shares_diluted") or t.get("shares_outstanding_bs")
    sh_t1 = (t1.get("shares_diluted") or t1.get("shares_outstanding_bs")) if t1 else None
    dil_1y = _sdiv((sh_t or 0.0) - (sh_t1 or 0.0), sh_t1) if (sh_t is not None and sh_t1 and sh_t1 > 0) else None
    shelves_3y = int((sec_events or {}).get("shelf_offerings_count_3y") or 0)

    fda_sig = ((alt_data or {}).get("signals") or {}).get("fda_and_trials") or {}
    active_trials = fda_sig.get("recruiting_trials_count")
    fda_recalls = fda_sig.get("recalls_count")

    flags: list[str] = []
    if runway_q is not None and runway_q < 6.0:
        flags.append(
            f"Imminent Equity Dilution Cliff: Cash & ST Investments ({_money(cash_st)}) imply only {runway_q:.1f} quarters of OCF burn runway (<6q)."
        )
    if dil_1y is not None and dil_1y > 0.10:
        flags.append(f"Heavy 1Y Share Dilution: Diluted share count expanded {dil_1y:+.1%} YoY.")
    if shelves_3y >= 2 and ocf is not None and ocf < 0:
        flags.append(
            f"Active Shelf / ATM Overhang: {shelves_3y} shelf/prospectus filings in 36M paired with negative Operating Cash Flow."
        )

    return {
        "sector_code": "BIOTECH_PHARMA",
        "sector_label": "Biotech / Pharmaceuticals",
        "valuation_lens": "Cash Burn Runway, R&D Intensity, Dilution Velocity & Pipeline Readout Gates",
        "metrics": {
            "cash_and_st": cash_st,
            "quarterly_ocf_burn": q_burn,
            "cash_runway_quarters": runway_q,
            "cash_runway_status": runway_status,
            "rd_pct_rev": rd_pct_rev,
            "rd_pct_opex": rd_pct_opex,
            "dilution_1y_pct": dil_1y,
            "shelf_offerings_3y": shelves_3y,
            "active_clinical_trials": active_trials,
            "fda_recalls": fda_recalls,
        },
        "sector_flags": flags,
    }


def _analyze_general_corporate(
    annual: list[dict],
    ref_rows: list[dict],
    valuation: dict,
) -> dict:
    t = annual[-1]
    rt = ref_rows[-1]
    rev = t.get("revenue") or 0.0
    ev = valuation.get("enterprise_p_noa") if valuation.get("available") else None
    mkt_cap = valuation.get("market_cap") if valuation.get("available") else None
    gms = [
        r["gross_profit"] / r["revenue"]
        for r in annual[-5:]
        if r.get("gross_profit") is not None and (r.get("revenue") or 0) > 0
    ]
    r_f = valuation.get("required_return_ent") or 0.08
    rnoa_spread = (rt.rnoa - r_f) if rt.rnoa is not None else None

    return {
        "sector_code": "GENERAL_CORPORATE",
        "sector_label": "General Operating Corporate",
        "valuation_lens": "Operating Accounting Core (ReOI / AEG & FCF After SBC)",
        "metrics": {
            "ev_sales": _sdiv(ev, rev) if rev > 0 else None,
            "p_fcf": _sdiv(mkt_cap, rt.fcf_cash) if (rt.fcf_cash and rt.fcf_cash > 0) else None,
            "p_fcf_after_sbc": _sdiv(mkt_cap, rt.fcf_after_sbc) if (rt.fcf_after_sbc and rt.fcf_after_sbc > 0) else None,
            "gross_margin_5y_min": min(gms) if gms else None,
            "gross_margin_5y_max": max(gms) if gms else None,
            "rnoa_spread_vs_rf": rnoa_spread,
        },
        "sector_flags": [],
    }


def compute_sector_diagnostics(
    metadata: dict,
    annual: list[dict],
    ref_rows: list[dict],
    valuation: dict,
    ttm: dict | None = None,
    sec_events: dict | None = None,
    alt_data: dict | None = None,
    modern_em: dict | None = None,
) -> dict:
    """Compute vertical sector specialization metrics and risk flags based on issuer SIC classification."""
    if not annual or not ref_rows:
        return {"available": False, "reason": "Insufficient annual records for sector diagnostics."}

    sector = classify_sector(
        metadata.get("sic_int"),
        metadata.get("sic_description") or "",
        metadata.get("ticker") or "",
        latest_rec=annual[-1],
    )
    if sector == "SAAS_CYBER":
        res = _analyze_saas_cyber(annual, ref_rows, valuation, ttm)
    elif sector == "SEMI_AI_HARDWARE":
        res = _analyze_semi_ai_hardware(annual, modern_em)
    elif sector == "BANK_FINANCIAL":
        res = _analyze_bank_financial(annual, valuation)
    elif sector == "REIT":
        res = _analyze_reit(annual, ref_rows, valuation)
    elif sector == "BIOTECH_PHARMA":
        res = _analyze_biotech_pharma(annual, valuation, ttm, sec_events, alt_data)
    else:
        res = _analyze_general_corporate(annual, ref_rows, valuation)

    return {"available": True, **res}
