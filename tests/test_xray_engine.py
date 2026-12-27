"""Offline unit tests for unified EDGAR X-Ray institutional modules (Q/S-Score, Lattice, Dechow, Benford, 10-K/5.02, Correlation, Risk Parity)."""

from __future__ import annotations

import math
import sys
import unittest
from dataclasses import asdict
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import value_engine  # noqa: E402
import xray_engine as pro_engine  # noqa: E402


def _yr(
    fy: int,
    rev: float,
    ni: float,
    rd: float,
    sga: float,
    opinc: float,
    ar: float,
    inv: float,
    cash: float,
    ppe: float,
    ta: float,
    eq: float,
    debt: float = 0.0,
    def_rev: float = 50.0,
    restruct: float = 0.0,
) -> dict:
    return {
        "fiscal_year": fy,
        "period_end": f"{fy}-12-31",
        "revenue": rev,
        "cogs": rev * 0.4,
        "gross_profit": rev * 0.6,
        "rd_expense": rd,
        "sga_expense": sga,
        "operating_income": opinc,
        "interest_expense": debt * 0.05,
        "interest_income": cash * 0.04,
        "pretax_income": opinc,
        "tax_expense": opinc * 0.2,
        "net_income": ni,
        "da": 30.0,
        "sbc": 10.0,
        "ocf": ni + 20.0,
        "capex": 25.0,
        "dividends_paid": 0.0,
        "equity_issuance": 0.0,
        "restructuring": restruct,
        "impairment": 0.0,
        "receivables": ar,
        "inventory": inv,
        "cash": cash,
        "financial_assets": cash,
        "lt_investments": 0.0,
        "current_assets": cash + ar + inv + 20.0,
        "ppe_net": ppe,
        "total_assets": ta,
        "current_liabilities": 100.0,
        "total_liabilities": ta - eq,
        "st_debt_clean": 0.0,
        "lt_debt_clean": debt,
        "total_debt": debt,
        "preferred_stock": 0.0,
        "equity": eq,
        "retained_earnings": eq * 0.5,
        "deferred_revenue_total": def_rev,
        "operating_lease_liability": 10.0,
        "shares_diluted": 100.0,
        "_provenance": {},
    }


class TestProEngine(unittest.TestCase):
    def test_q_score_reserve_release_and_s_score(self) -> None:
        # Company builds R&D then slashes R&D sharply in FY5 to pump margins -> negative Q-Score reserve release
        annual = [
            _yr(2022, 1000, 100, rd=200, sga=200, opinc=120, ar=100, inv=50, cash=100, ppe=300, ta=800, eq=500, debt=100),
            _yr(2023, 1100, 120, rd=220, sga=210, opinc=140, ar=110, inv=55, cash=120, ppe=310, ta=850, eq=620, debt=100),
            _yr(2024, 1200, 140, rd=240, sga=220, opinc=160, ar=120, inv=60, cash=140, ppe=320, ta=900, eq=760, debt=100),
            _yr(2025, 1300, 260, rd=60, sga=160, opinc=320, ar=180, inv=90, cash=150, ppe=450, ta=1300, eq=1020, debt=250),
        ]
        ref_dicts = [asdict(r) for r in value_engine.reformulate_statements(annual)]
        qs = pro_engine.compute_reserve_and_sustainability(annual, ref_dicts)
        self.assertTrue(qs["available"])
        # RD/NOA plummeted from ~77% range to ~35% -> strongly negative Q-Score
        self.assertLess(qs["q_score_analysis"]["q_score_delta"], -0.015)
        self.assertIn("RESERVE RELEASE RISK", qs["q_score_analysis"]["interpretation"])
        self.assertGreaterEqual(len(qs["s_score_analysis"]["warnings"]), 1)

    def test_scenario_lattice_both_positive_and_negative_noa(self) -> None:
        annual_pos = [
            _yr(2023, 1000, 120, rd=50, sga=150, opinc=160, ar=100, inv=50, cash=100, ppe=400, ta=900, eq=600, debt=200),
            _yr(2024, 1200, 150, rd=60, sga=170, opinc=200, ar=120, inv=60, cash=120, ppe=450, ta=1050, eq=750, debt=200),
            _yr(2025, 1440, 180, rd=70, sga=190, opinc=240, ar=140, inv=70, cash=150, ppe=500, ta=1200, eq=930, debt=200),
        ]
        ref_pos = [asdict(r) for r in value_engine.reformulate_statements(annual_pos)]
        ref_objs_pos = value_engine.reformulate_statements(annual_pos)
        val_pos = value_engine.compute_valuation_anchor(annual_pos[-1], ref_objs_pos[-1], {"val": 100.0, "source": "t"}, price=50.0)
        lat_pos = pro_engine.compute_scenario_lattice(annual_pos, ref_pos, val_pos)
        self.assertEqual(len(lat_pos["scenarios"]), 3)
        self.assertEqual(lat_pos["scenarios"][0]["model_basis"], "Enterprise ReOI Lattice")
        self.assertLess(lat_pos["scenarios"][0]["intrinsic_per_share"], lat_pos["scenarios"][2]["intrinsic_per_share"])

        # Negative NOA case
        annual_neg = [
            _yr(2024, 1000, 150, rd=60, sga=150, opinc=200, ar=80, inv=0, cash=800, ppe=50, ta=1000, eq=400, debt=0),
            _yr(2025, 1300, 220, rd=70, sga=170, opinc=280, ar=100, inv=0, cash=1050, ppe=60, ta=1300, eq=620, debt=0),
        ]
        ref_neg = [asdict(r) for r in value_engine.reformulate_statements(annual_neg)]
        ref_objs_neg = value_engine.reformulate_statements(annual_neg)
        val_neg = value_engine.compute_valuation_anchor(annual_neg[-1], ref_objs_neg[-1], {"val": 100.0, "source": "t"}, price=50.0)
        lat_neg = pro_engine.compute_scenario_lattice(annual_neg, ref_neg, val_neg)
        self.assertEqual(lat_neg["scenarios"][0]["model_basis"], "Equity RE Lattice (Negative/Excluded NOA)")
        self.assertLess(lat_neg["scenarios"][0]["intrinsic_per_share"], lat_neg["scenarios"][2]["intrinsic_per_share"])

    def test_dechow_f_score_risk_escalation(self) -> None:
        yr1 = _yr(2024, 1000, 100, rd=50, sga=150, opinc=130, ar=100, inv=80, cash=200, ppe=300, ta=900, eq=500, debt=200)
        # Huge AR bloat, inventory bloat, soft assets >90%, equity issuance -> high F-Score
        yr2 = _yr(2025, 1500, 80, rd=50, sga=200, opinc=120, ar=450, inv=300, cash=50, ppe=50, ta=1600, eq=800, debt=400)
        yr2["equity_issuance"] = 200_000_000.0
        f_res = pro_engine.compute_dechow_f_score([yr1, yr2])
        self.assertTrue(f_res["available"])
        self.assertGreater(f_res["f_score"], 1.85)

    def test_benford_conformity_vs_skewed(self) -> None:
        # True Benford sample vs heavy digit-9 manipulation
        n = 500
        benford_tags = {}
        skew_tags = {}
        idx = 0
        for d in range(1, 10):
            cnt = max(1, round(n * math.log10(1 + 1 / d)))
            for _ in range(cnt):
                idx += 1
                benford_tags[f"Tag{idx}"] = {
                    "units": {"USD": [{"form": "10-K", "end": "2025-12-31", "val": d * 100000.0 + idx}]}
                }
        for j in range(1, 41):
            # Force heavy bias toward digits 8 and 9
            d = 9 if j % 2 == 0 else 8
            skew_tags[f"Skew{j}"] = {
                "units": {"USD": [{"form": "10-K", "end": "2025-12-31", "val": d * 100000.0 + j * 1000}]}
            }

        res_ok = pro_engine.compute_benford_analysis({"facts": {"us-gaap": benford_tags}}, "2025-12-31")
        res_bad = pro_engine.compute_benford_analysis({"facts": {"us-gaap": skew_tags}}, "2025-12-31")
        self.assertTrue(res_ok["available"])
        self.assertLess(res_ok["latest_fy"]["mad"], 0.012)
        self.assertTrue(res_bad["available"])
        self.assertGreater(res_bad["latest_fy"]["mad"], 0.05)

    def test_10k_html_clean_and_red_flag_audit(self) -> None:
        raw_html = """
        <html><head><style>.x{color:red}</style><script>var secret="material weakness";</script></head>
        <body>
        <ix:header><div style="display:none">going concern hidden ixbrl</div></ix:header>
        <h2>Report of Independent Registered Public Accounting Firm</h2>
        <p>PricewaterhouseCoopers LLP audited the accompanying balance sheets.</p>
        <p>Note 14: We identified a material weakness in internal control over financial reporting related to related-party transactions with affiliates.</p>
        </body></html>
        """
        clean = pro_engine.html_to_clean_text(raw_html)
        self.assertNotIn("var secret", clean)
        self.assertNotIn("hidden ixbrl", clean)
        audit = pro_engine.scan_10k_text_for_flags(clean, market_cap=2_000_000_000)
        self.assertTrue(audit["is_big_6_auditor"])
        self.assertIn("PricewaterhouseCoopers", audit["auditor"])
        cats = {h["category"] for h in audit["phrase_hits"]}
        self.assertIn("material_weakness", cats)
        self.assertIn("related_party", cats)
        self.assertNotIn("going_concern", cats)

    def test_volatility_short_sizing_unit(self) -> None:
        # Volatility sizing formula check: if 6m_vol = 25.5%, 2*sigma = 51%, 100 bps budget -> 1% / 51% = 1.96% NAV
        mock_base = {
            "metadata": {"ticker": "TEST", "sic_int": 7372},
            "quote": {"six_month_vol": 0.255, "annualized_vol": 0.36, "fifty_two_week_low": 100.0, "fifty_two_week_high": 150.0},
            "valuation": {"available": True, "market_cap": 10e9, "speculation_weight_pct": 0.8, "g_implied": 0.07},
            "forensic": {"available": False},
            "sec_events": {"high_risk_events": [], "shelf_offerings_count_3y": 0},
        }
        playbook = pro_engine.compute_short_risk_playbook(
            mock_base, {"available": False}, {"available": False}, {"available": False}, {"available": False}, {}, {}, {"available": False}, max_loss_bps=100.0
        )
        sz = playbook["volatility_sizing"]
        self.assertAlmostEqual(sz["two_sigma_upside_move"], 0.51, places=4)
        self.assertAlmostEqual(sz["max_position_size_nav"], 0.01 / 0.51, places=4)

    def test_rsst_acc_excludes_cash_and_q_score_near_zero_noa_fallback(self) -> None:
        # Pure cash buildup: NI=300 stays 100% in cash, all other non-cash lines constant -> RSST_acc == 0.0
        yr1 = _yr(2024, 1000, 200, rd=80, sga=120, opinc=250, ar=100, inv=50, cash=200, ppe=150, ta=600, eq=400, debt=0)
        yr2 = _yr(2025, 1000, 300, rd=80, sga=120, opinc=350, ar=100, inv=50, cash=500, ppe=150, ta=900, eq=700, debt=0)
        f_res = pro_engine.compute_dechow_f_score([yr1, yr2])
        self.assertTrue(f_res["available"])
        self.assertAlmostEqual(f_res["components"]["rsst_acc"], 0.0, places=6)

        # Near-zero NOA (<15% of TA) falls back cleanly to Total Assets without -1000% explosion
        yr_a = _yr(2024, 800, 100, rd=150, sga=150, opinc=100, ar=50, inv=0, cash=900, ppe=20, ta=1000, eq=930, debt=0)
        yr_b = _yr(2025, 1000, 150, rd=180, sga=170, opinc=140, ar=60, inv=0, cash=850, ppe=40, ta=1150, eq=1080, debt=0)
        refs = [asdict(r) for r in value_engine.reformulate_statements([yr_a, yr_b])]
        qs = pro_engine.compute_reserve_and_sustainability([yr_a, yr_b], refs)
        self.assertIn("Total_Assets", qs["q_score_analysis"]["denominator_basis"])
        self.assertLess(abs(qs["q_score_analysis"]["q_score_delta"]), 0.25)

    def test_benford_chi2_pvalue_and_10k_boilerplate_filter(self) -> None:
        self.assertAlmostEqual(pro_engine.chi2_df8_pvalue(15.5073), 0.05, places=3)
        self.assertGreater(pro_engine.chi2_df8_pvalue(12.78), 0.10)

        # Small sample (N=40) nonconformity must NOT claim Statistically Significant Nonconformity
        small_skew = {
            f"Tag{j}": {"units": {"USD": [{"form": "10-K", "end": "2025-12-31", "val": 900000.0 + j * 100}]}}
            for j in range(1, 41)
        }
        res_small = pro_engine.compute_benford_analysis({"facts": {"us-gaap": small_skew}}, "2025-12-31")
        self.assertFalse(res_small["latest_fy"]["statistically_significant_nonconformity"])

        # Large sample (N=120) heavy skew must claim Statistically Significant Nonconformity
        big_skew = {
            f"Big{j}": {"units": {"USD": [{"form": "10-K", "end": "2025-12-31", "val": 900000.0 + j * 100}]}}
            for j in range(1, 121)
        }
        res_big = pro_engine.compute_benford_analysis({"facts": {"us-gaap": big_skew}}, "2025-12-31")
        self.assertTrue(res_big["latest_fy"]["statistically_significant_nonconformity"])
        self.assertLess(res_big["latest_fy"]["p_value"], 0.05)

        # Hypothetical & negated 10-K risk-factor phrases get filtered while real confirmed sentences stay
        text = (
            "Item 1A Risk Factors: Any failure to scale could result in a material weakness in our internal control. "
            "Errors may require a restatement of previously issued financial statements. "
            "The Company does not currently have any Level 3 assets or liabilities. "
            "Item 9A Controls: We identified a material weakness in our internal control over revenue cutoff during FY2025."
        )
        scan = pro_engine.scan_10k_text_for_flags(text, market_cap=2_000_000_000)
        self.assertEqual(scan["filtered_boilerplate_count"], 3)
        self.assertEqual(len(scan["phrase_hits"]), 1)
        self.assertEqual(scan["phrase_hits"][0]["category"], "material_weakness")
        self.assertEqual(scan["phrase_hits"][0]["count"], 1)

    def test_module8_modern_earnings_management_suite(self) -> None:
        yr1 = _yr(2024, 1000, 100, rd=100, sga=150, opinc=120, ar=100, inv=100, cash=200, ppe=300, ta=900, eq=500, debt=100)
        yr1.update({
            "ppe_gross": 600.0, "da": 150.0, "bad_debt_allowance": 10.0, "inv_finished": 40.0, "inv_raw": 50.0,
            "cap_contract_cost_total": 30.0, "cap_software": 10.0, "nonmarketable_equity": 20.0,
        })
        yr2 = _yr(2025, 1100, 200, rd=105, sga=155, opinc=160, ar=150, inv=180, cash=250, ppe=350, ta=1400, eq=700, debt=100)
        yr2.update({
            # Extended implied life (600/150=4y -> 700/100=7y), bad-debt cut (10/110=9.1% -> 5/155=3.2%),
            # finished-goods surge (40->120 vs raw 50->45), contract-cost build (30->80 vs pretax 160),
            # circular nonmarketable equity (20->250) + investment gains (40/160=25%) + purchase obligations (300)
            "ppe_gross": 700.0, "da": 100.0, "bad_debt_allowance": 5.0, "inv_finished": 120.0, "inv_raw": 45.0,
            "cap_contract_cost_total": 80.0, "cap_software": 25.0, "nonmarketable_equity": 250.0,
            "investment_gains": 40.0, "purchase_obligations": 300.0, "pretax_income": 160.0,
        })
        refs = [asdict(r) for r in value_engine.reformulate_statements([yr1, yr2])]
        dechow = pro_engine.compute_dechow_f_score([yr1, yr2])
        q4_s = {"available": True, "prior_fy": {"fiscal_year": 2024, "q4_share": 0.25}, "latest_fy": {"fiscal_year": 2025, "q4_share": 0.31}, "q4_share_delta": 0.06, "hockey_stick_flag": True}
        mod = pro_engine.compute_modern_earnings_management([yr1, yr2], refs, {"available": False}, dechow, q4_seasonality=q4_s)
        self.assertTrue(mod["available"])
        self.assertTrue(mod["depreciation_life_extension"]["flag"])
        self.assertTrue(mod["bad_debt_reserve_dipping"]["flag"])
        self.assertTrue(mod["inventory_mix_skew"]["flag"])
        self.assertTrue(mod["capitalization_creep"]["flag"])
        self.assertTrue(mod["ai_circularity_and_commitments"]["investment_gains_flag"])
        self.assertTrue(mod["ai_circularity_and_commitments"]["purchase_obligations_flag"])
        self.assertTrue(mod["q4_hockey_stick"]["flag"])
        self.assertGreaterEqual(len(mod["active_modern_flags"]), 6)

    def test_multi_occurrence_pcaob_auditor_and_toc_risk_boilerplate(self) -> None:
        # TOC entry for Auditor Report appears early with no firm name; real report far later uses PCAOB ID 42 (EY)
        # Also verify PCAOB ID 1424 (PwC) and suppression of TOC/incorporated-by-reference + Risk-Factor "may cause"
        spacer = "x " * 15000
        text_ey = (
            "Table of Contents Item 8. Report of Independent Registered Public Accounting Firm 65 "
            + spacer
            + "Item 13. Certain Relationships and Related Party Transactions are incorporated by reference to our Proxy Statement. "
            + "Identification of material weaknesses in our internal controls, even if quickly remediated, may cause investors to lose confidence. "
            + "Report of Independent Registered Public Accounting Firm To the Shareholders: We have audited... (PCAOB ID: 42)."
        )
        scan_ey = pro_engine.scan_10k_text_for_flags(text_ey, market_cap=200_000_000_000)
        self.assertTrue(scan_ey["is_big_6_auditor"])
        self.assertIn("Ernst & Young", scan_ey["auditor"])
        self.assertEqual(len(scan_ey["phrase_hits"]), 0)
        self.assertGreaterEqual(scan_ey["filtered_boilerplate_count"], 2)

        text_pwc = (
            "Index Report of Independent Registered Public Accounting Firm "
            + spacer
            + "Report of Independent Registered Public Accounting Firm (PCAOB ID 1424) Shanghai China."
        )
        scan_pwc = pro_engine.scan_10k_text_for_flags(text_pwc, market_cap=200_000_000_000)
        self.assertTrue(scan_pwc["is_big_6_auditor"])
        self.assertIn("PricewaterhouseCoopers", scan_pwc["auditor"])

    def test_ma_goodwill_context_cyber_playbook_and_proxy_level3_boilerplate(self) -> None:
        # 1. PANW-style Goodwill M&A jump surfaced in Module 8 structural_drivers + SIC 3577 DefRev>25% -> Software playbook
        yr1 = _yr(2025, 9220, 1130, rd=1900, sga=3500, opinc=1200, ar=2900, inv=150, cash=3000, ppe=350, ta=23000, eq=7820, debt=400, def_rev=12750)
        yr1["goodwill"] = 4_000.0
        yr2 = _yr(2026, 11480, 307, rd=2550, sga=4830, opinc=500, ar=3600, inv=180, cash=3200, ppe=400, ta=50000, eq=27490, debt=400, def_rev=14750)
        yr2["goodwill"] = 22_010.0
        refs = [asdict(r) for r in value_engine.reformulate_statements([yr1, yr2])]
        dechow = pro_engine.compute_dechow_f_score([yr1, yr2])
        mod = pro_engine.compute_modern_earnings_management([yr1, yr2], refs, {"available": False}, dechow)
        drivers = " | ".join(mod["statistical_false_positive_context"]["structural_drivers"])
        self.assertIn("Major M&A / purchase-accounting jump", drivers)

        mock_base = {
            "metadata": {"ticker": "PANW", "sic_int": 3577, "is_financial_sector": False},
            "quote": {},
            "valuation": {"available": False},
            "forensic": {"available": False},
            "sec_events": {"high_risk_events": [], "shelf_offerings_count_3y": 0},
            "reformulated": refs,
        }
        pb = pro_engine.compute_short_risk_playbook(mock_base, {"available": False}, {"available": False}, dechow, {"available": False}, {}, {}, {"available": False})
        var_joined = " | ".join(pb["zero_mnpi_var_playbook"])
        self.assertIn("USASpending.gov", var_joined)
        self.assertNotIn("ImportYeti", var_joined)

        # 2. AVGO-style definitive Proxy Statement & ASC 820 Level 3 textbook definition suppressed, while SPE VIE stays confirmed
        txt_avgo = (
            "Item 13. Certain Relationships and Related Party Transactions are incorporated from our definitive Proxy Statement for our 2027 Annual Meeting. "
            "Level 3 inputs are unobservable inputs under the fair value hierarchy under the guidance on fair value measurements. "
            "Guarantees with a Special Purpose Entity: In October 2026, we entered into an arrangement with an SPE deemed to be a VIE."
        )
        scan = pro_engine.scan_10k_text_for_flags(txt_avgo, market_cap=1_900_000_000_000)
        cats = {h["category"] for h in scan["phrase_hits"]}
        self.assertIn("vie_spe", cats)
        self.assertNotIn("related_party", cats)
        self.assertNotIn("level_3", cats)
        self.assertGreaterEqual(scan["filtered_boilerplate_count"], 2)

    def test_multi_reserve_q_lifo_quantitative_s_score_and_complexity(self) -> None:
        # 1. Multi-Reserve Q-Score (R&D + Advertising + LIFO) + LIFO liquidation dipping
        annual = [
            _yr(2023, 1000, 100, rd=100, sga=200, opinc=140, ar=100, inv=80, cash=100, ppe=300, ta=900, eq=500, debt=100),
            _yr(2024, 1150, 130, rd=110, sga=210, opinc=170, ar=110, inv=85, cash=120, ppe=320, ta=980, eq=630, debt=100),
            _yr(2025, 1350, 180, rd=140, sga=230, opinc=240, ar=120, inv=75, cash=180, ppe=330, ta=1120, eq=810, debt=100),
        ]
        annual[0].update({"advertising_expense": 80.0, "lifo_reserve": 50.0})
        annual[1].update({"advertising_expense": 90.0, "lifo_reserve": 50.0})
        annual[2].update({"advertising_expense": 110.0, "lifo_reserve": 30.0})
        refs = [asdict(r) for r in value_engine.reformulate_statements(annual)]
        qs = pro_engine.compute_reserve_and_sustainability(annual, refs, sloan_accruals=-0.02)
        qa = qs["q_score_analysis"]
        sa = qs["s_score_analysis"]
        self.assertEqual(qa["components_included"], ["R&D", "Advertising", "LIFO"])
        self.assertTrue(qa["lifo_dip_flag"])
        self.assertTrue(any("LIFO Reserve Liquidation" in f for f in qs["big_bath_and_cookie_jar_flags"]))
        self.assertLessEqual(sa["s_score_numeric"], 1.0)

        # Clean high-persistence company (rising OPM, rising ATO, sales > NOA growth, rising R&D Q-score) -> S-Score >= 0.65
        annual_hp = [
            _yr(2024, 1000, 100, rd=100, sga=200, opinc=140, ar=90, inv=60, cash=100, ppe=300, ta=900, eq=500, debt=100),
            _yr(2025, 1400, 210, rd=160, sga=240, opinc=280, ar=100, inv=65, cash=220, ppe=320, ta=1050, eq=710, debt=50),
        ]
        refs_hp = [asdict(r) for r in value_engine.reformulate_statements(annual_hp)]
        qs_hp = pro_engine.compute_reserve_and_sustainability(annual_hp, refs_hp, sloan_accruals=-0.04)
        self.assertGreaterEqual(qs_hp["s_score_analysis"]["s_score_numeric"], 0.65)
        self.assertEqual(qs_hp["s_score_analysis"]["sustainability_regime"], "Strong / High RNOA Persistence")

        # 2. Complexity acronyms, squeeze trap clauses, and 8-K 5.02 CFO departure vs routine comp grant
        txt_complex = (
            "In October 2026, we guaranteed residual value guarantees (RVG) for a consolidated SPE / VIE. "
            "We also maintain a supply chain financing reverse factoring program, ABCP conduit, and CDO-squared tranches. "
            "Notice: shares issued via non-transferable preferred stock dividend to common are not eligible for electronic transfer through DTC."
        )
        scan = pro_engine.scan_10k_text_for_flags(txt_complex, market_cap=5_000_000_000)
        self.assertGreater(scan["complexity_acronyms"]["counts"]["rvg"], 0)
        self.assertGreater(scan["complexity_acronyms"]["counts"]["supply_chain_finance"], 0)
        self.assertGreaterEqual(scan["complexity_acronyms"]["counts"]["structured_credit"], 2)
        self.assertEqual(len(scan["squeeze_trap_hits"]), 2)

        txt_exit = "On November 12, 2026, Jane Doe notified the Board that she will resign as Chief Financial Officer effective December 1."
        txt_comp = "On November 12, 2026, the Compensation Committee approved the annual RSU grant and base salary for the Chief Financial Officer."
        exits_hit = pro_engine.parse_8k_502_cfo_departure(txt_exit)
        exits_comp = pro_engine.parse_8k_502_cfo_departure(txt_comp)
        self.assertEqual(len(exits_hit), 1)
        self.assertEqual(len(exits_comp), 0)

    def test_workforce_evaluator_correlation_and_risk_parity(self) -> None:
        yr1 = _yr(2024, 1000, -50, rd=100, sga=200, opinc=-40, ar=100, inv=50, cash=200, ppe=100, ta=600, eq=400, debt=50)
        yr1["employee_count"] = 1000.0
        yr2 = _yr(2025, 1150, -60, rd=110, sga=210, opinc=-50, ar=120, inv=55, cash=180, ppe=100, ta=620, eq=380, debt=50)
        yr2.update({"employee_count": 850.0, "equity_issuance": 50_000_000.0, "debt_issuance": 0.0, "ocf": -20.0, "capex": 25.0})
        refs = [asdict(r) for r in value_engine.reformulate_statements([yr1, yr2])]
        dechow = pro_engine.compute_dechow_f_score([yr1, yr2])
        mod = pro_engine.compute_modern_earnings_management([yr1, yr2], refs, {"available": False}, dechow)
        wff = mod["workforce_and_financing"]
        self.assertTrue(wff["headcount_drop_flag"])
        self.assertTrue(wff["equity_only_issuance_flag"])

        # Correlation Matrix + Risk Parity weights
        dates = [f"2026-08-{d:02d}" for d in range(1, 25)]
        series_a = {d: (0.01 * ((i % 5) - 2)) for i, d in enumerate(dates)}
        series_b = {d: (0.02 * ((i % 5) - 2)) for i, d in enumerate(dates)}  # r == 1.0 with A
        series_c = {d: (0.015 if i % 2 == 0 else -0.015) for i, d in enumerate(dates)}  # orthogonal to A/B
        corr = pro_engine.compute_correlation_matrix({"A": series_a, "B": series_b, "C": series_c}, min_overlap=20)
        self.assertAlmostEqual(corr["matrix"]["A"]["B"], 1.0, places=5)
        self.assertEqual(len(corr["high_corr_pairs"]), 1)
        self.assertEqual(corr["high_corr_pairs"][0]["pair"], ["A", "B"])

        rp = pro_engine.compute_risk_parity_weights({"A": 0.20, "B": 0.40})
        self.assertAlmostEqual(rp["A"], 0.6667, places=3)
        self.assertAlmostEqual(rp["B"], 0.3333, places=3)
        self.assertAlmostEqual(rp["A"] + rp["B"], 1.0, places=4)

    def test_probability_weighted_lattice_and_asymmetry_skew(self) -> None:
        annual_pos = [
            _yr(2023, 1000, 120, rd=50, sga=150, opinc=160, ar=100, inv=50, cash=100, ppe=400, ta=900, eq=600, debt=200),
            _yr(2024, 1200, 150, rd=60, sga=170, opinc=200, ar=120, inv=60, cash=120, ppe=450, ta=1050, eq=750, debt=200),
            _yr(2025, 1440, 180, rd=70, sga=190, opinc=240, ar=140, inv=70, cash=150, ppe=500, ta=1200, eq=930, debt=200),
        ]
        ref_objs = value_engine.reformulate_statements(annual_pos)
        ref_dicts = [asdict(r) for r in ref_objs]
        val = value_engine.compute_valuation_anchor(annual_pos[-1], ref_objs[-1], {"val": 100.0, "source": "t"}, price=22.0)
        lat = pro_engine.compute_scenario_lattice(annual_pos, ref_dicts, val)
        bear = lat["scenarios"][0]["intrinsic_per_share"]
        base = lat["scenarios"][1]["intrinsic_per_share"]
        bull = lat["scenarios"][2]["intrinsic_per_share"]
        self.assertAlmostEqual(lat["prob_weighted_per_share"], 0.25 * bear + 0.50 * base + 0.25 * bull, places=4)
        self.assertIsNotNone(lat["upside_downside_skew"])
        self.assertAlmostEqual(lat["upside_downside_skew"], (bull - 22.0) / (22.0 - bear), places=4)


if __name__ == "__main__":
    unittest.main()
