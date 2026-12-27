"""Unrecorded Real-Options decomposition, break-even hurdle matrix, and Black-Scholes / rNPV boundary pricer."""

from __future__ import annotations

import math


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes_real_option(
    s_pv: float,
    k_capex: float,
    t_years: float,
    r_f: float,
    sigma: float,
    prob_success: float = 1.0,
) -> dict:
    """Price an unrecorded expansion / platform real option as a European Call scaled by rNPV success probability."""
    prob = max(0.0, min(1.0, float(prob_success)))
    s = max(0.0, float(s_pv))
    k = max(0.0, float(k_capex))
    t = float(t_years)
    sig = float(sigma)
    r = float(r_f)
    intrinsic = max(0.0, s - k)

    if s <= 0.0:
        return {
            "gross_bs_value": 0.0,
            "risk_adjusted_value": 0.0,
            "d1": None,
            "d2": None,
            "n_d1": 0.0,
            "n_d2": 0.0,
            "intrinsic_now": 0.0,
        }
    if k <= 0.0:
        gross = s
        return {
            "gross_bs_value": gross,
            "risk_adjusted_value": gross * prob,
            "d1": None,
            "d2": None,
            "n_d1": 1.0,
            "n_d2": 1.0,
            "intrinsic_now": s,
        }
    if t <= 0.0 or sig <= 0.0:
        pv_k = k * math.exp(-r * max(0.0, t))
        gross = max(0.0, s - pv_k)
        exercised = 1.0 if s > pv_k else 0.0
        return {
            "gross_bs_value": gross,
            "risk_adjusted_value": gross * prob,
            "d1": None,
            "d2": None,
            "n_d1": exercised,
            "n_d2": exercised,
            "intrinsic_now": intrinsic,
        }

    vol_sqrt_t = sig * math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * sig * sig) * t) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    n_d1 = _norm_cdf(d1)
    n_d2 = _norm_cdf(d2)
    gross = max(0.0, s * n_d1 - k * math.exp(-r * t) * n_d2)
    return {
        "gross_bs_value": gross,
        "risk_adjusted_value": gross * prob,
        "d1": d1,
        "d2": d2,
        "n_d1": n_d1,
        "n_d2": n_d2,
        "intrinsic_now": intrinsic,
    }


def _select_core_floor_per_share(valuation: dict, scenario_lattice: dict | None, shares: float) -> tuple[float, str]:
    candidates: list[tuple[float, str]] = []
    v_gdp = valuation.get("v_gdp_per_share")
    if v_gdp is not None and v_gdp > 0:
        candidates.append((float(v_gdp), "4% GDP Accounting Anchor"))
    if scenario_lattice and scenario_lattice.get("available"):
        scs = scenario_lattice.get("scenarios") or []
        if len(scs) >= 2 and (scs[1].get("intrinsic_per_share") or 0) > 0:
            candidates.append((float(scs[1]["intrinsic_per_share"]), "5Y Base Accounting Lattice"))
    if candidates:
        best_v, best_lbl = max(candidates, key=lambda x: x[0])
        return best_v, best_lbl

    v_unlev = valuation.get("v_no_growth_unlevered_per_share")
    if v_unlev is not None and v_unlev > 0:
        return float(v_unlev), "Unlevered No-Growth Anchor"
    b0_ps = max(0.0, float(valuation.get("b0") or 0.0) / shares)
    return b0_ps, "Common Equity Book Floor"


def compute_real_options_analysis(
    valuation: dict,
    annual: list[dict],
    scenario_lattice: dict | None = None,
    option_pv_b: float | None = None,
    option_capex_b: float | None = None,
    option_years: float = 5.0,
    option_vol: float = 0.50,
    option_prob: float = 1.0,
) -> dict:
    """Decompose price into Core Accounting Floor + Embedded Option, compute break-even hurdles, and run optional BS/rNPV."""
    if not valuation.get("available") or not valuation.get("shares_outstanding"):
        return {"available": False, "reason": "Requires live share price and positive share count."}

    shares = float(valuation["shares_outstanding"])
    price = float(valuation["price"])
    mkt_cap = float(valuation["market_cap"])
    r_e = float(valuation.get("required_return_eq") or 0.09)
    r_f = float(valuation.get("risk_free_rate") or 0.043)
    latest_rev = float((annual[-1].get("revenue") or 0.0)) if annual else 0.0

    core_floor_ps, core_basis = _select_core_floor_per_share(valuation, scenario_lattice, shares)
    embedded_ps = max(0.0, price - core_floor_ps)
    embedded_total = embedded_ps * shares
    embedded_pct = embedded_total / mkt_cap if mkt_cap > 0 else 0.0

    if embedded_pct >= 0.65:
        regime = "OPTION_DOMINATED (>=65% of MktCap)"
    elif embedded_pct >= 0.30:
        regime = "HYBRID_GROWTH_OPTION (30%-65%)"
    else:
        regime = "CORE_ANCHORED (<30%)"

    hurdle_matrix: list[dict] = []
    if embedded_total > 0 and (embedded_pct >= 0.25 or option_pv_b is not None):
        specs = [
            (5, "Conservative (15x P/E, 15% NM)", 15.0, 0.15),
            (5, "Base Hurdle (20x P/E, 20% NM)", 20.0, 0.20),
            (7, "Base Hurdle (20x P/E, 20% NM)", 20.0, 0.20),
            (10, "Base Hurdle (20x P/E, 20% NM)", 20.0, 0.20),
            (7, "Optimistic (25x P/E, 25% NM)", 25.0, 0.25),
            (10, "Optimistic (25x P/E, 25% NM)", 25.0, 0.25),
        ]
        for yrs, label, exit_pe, nm in specs:
            req_fv = embedded_total * ((1.0 + r_e) ** yrs)
            req_ni = req_fv / exit_pe
            req_rev = req_ni / nm
            rev_mult = (req_rev / latest_rev) if latest_rev > 0 else None
            hurdle_matrix.append(
                {
                    "horizon_years": yrs,
                    "assumption": label,
                    "exit_pe": exit_pe,
                    "net_margin": nm,
                    "required_future_equity_usd": req_fv,
                    "required_incremental_ni_usd": req_ni,
                    "required_incremental_rev_usd": req_rev,
                    "incremental_rev_vs_current": rev_mult,
                }
            )

    bs_res: dict = {"provided": False}
    if option_pv_b is not None:
        s_usd = max(0.0, float(option_pv_b)) * 1e9
        k_b = float(option_capex_b) if option_capex_b is not None else 0.25 * float(option_pv_b)
        k_usd = max(0.0, k_b) * 1e9
        core_calc = black_scholes_real_option(
            s_pv=s_usd,
            k_capex=k_usd,
            t_years=option_years,
            r_f=r_f,
            sigma=option_vol,
            prob_success=option_prob,
        )
        opt_ps = core_calc["risk_adjusted_value"] / shares
        sotp_ps = core_floor_ps + opt_ps
        sotp_vs_price = (sotp_ps - price) / price if price > 0 else None

        probs = sorted({round(max(0.10, min(1.0, option_prob + d)), 2) for d in (-0.15, 0.0, 0.15)})
        vols = sorted({round(max(0.15, option_vol + d), 2) for d in (-0.15, 0.0, 0.15)})
        sensitivity: list[dict] = []
        for p_val in probs:
            row_cells: dict[str, float] = {}
            for v_val in vols:
                c_tmp = black_scholes_real_option(s_usd, k_usd, option_years, r_f, v_val, p_val)
                row_cells[f"sigma_{v_val:.0%}"] = core_floor_ps + (c_tmp["risk_adjusted_value"] / shares)
            sensitivity.append({"prob_success": p_val, "sotp_per_share_by_vol": row_cells})

        bs_res = {
            "provided": True,
            "inputs": {
                "option_pv_usd": s_usd,
                "option_capex_usd": k_usd,
                "horizon_years": option_years,
                "volatility": option_vol,
                "prob_success": option_prob,
                "risk_free_rate": r_f,
            },
            **core_calc,
            "option_value_per_share": opt_ps,
            "sotp_value_per_share": sotp_ps,
            "sotp_vs_price_pct": sotp_vs_price,
            "sensitivity_grid": sensitivity,
        }

    return {
        "available": True,
        "core_floor_per_share": core_floor_ps,
        "core_floor_basis": core_basis,
        "embedded_option_per_share": embedded_ps,
        "embedded_option_total_usd": embedded_total,
        "embedded_option_pct_mktcap": embedded_pct,
        "option_regime": regime,
        "hurdle_matrix": hurdle_matrix,
        "bs_rnpv_pricer": bs_res,
    }
