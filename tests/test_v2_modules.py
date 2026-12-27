"""Offline unit tests for edgar-xray v2.0 modules (filing_diff, sector_models, real_options, interrogation, TTM lattice)."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, timedelta
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import edgar_client  # noqa: E402
import filing_diff  # noqa: E402
import interrogation  # noqa: E402
import real_options  # noqa: E402
import sector_models  # noqa: E402
import value_engine  # noqa: E402
import xray_engine  # noqa: E402


def _make_yr(
    fy: int,
    rev: float = 1000.0,
    ni: float = 100.0,
    opinc: float = 140.0,
    gp: float = 600.0,
    cash: float = 200.0,
    debt: float = 100.0,
    eq: float = 500.0,
    ta: float = 900.0,
    ocf: float = 150.0,
    capex: float = 30.0,
    sbc: float = 20.0,
    da: float = 40.0,
    rd: float = 80.0,
    sm: float = 200.0,
    def_rev: float = 100.0,
    gw: float = 50.0,
    intang: float = 20.0,
    aoci: float = 0.0,
    div_paid: float = 0.0,
    shares: float = 100.0,
) -> dict:
    return {
        "fiscal_year": fy,
        "period_end": f"{fy}-12-31",
        "revenue": rev,
        "cogs": rev - gp,
        "gross_profit": gp,
        "rd_expense": rd,
        "sga_expense": sm + 50.0,
        "sm_expense": sm,
        "operating_income": opinc,
        "interest_expense": debt * 0.05,
        "interest_income": cash * 0.03,
        "pretax_income": opinc,
        "tax_expense": opinc - ni,
        "net_income": ni,
        "da": da,
        "real_estate_da": da,
        "gain_on_real_estate_sale": 0.0,
        "sbc": sbc,
        "ocf": ocf,
        "cfi": -capex,
        "capex": capex,
        "dividends_paid": div_paid,
        "equity_issuance": 0.0,
        "receivables": rev * 0.12,
        "inventory": rev * 0.08,
        "cash": cash,
        "financial_assets": cash,
        "lt_investments": 0.0,
        "current_assets": cash + rev * 0.22,
        "ppe_net": 250.0,
        "total_assets": ta,
        "current_liabilities": 120.0,
        "total_liabilities": ta - eq,
        "st_debt_clean": 0.0,
        "lt_debt_clean": debt,
        "total_debt": debt,
        "preferred_stock": 0.0,
        "equity": eq,
        "retained_earnings": eq * 0.6,
        "aoci": aoci,
        "goodwill": gw,
        "intangibles": intang,
        "deferred_revenue_total": def_rev,
        "operating_lease_liability": 0.0,
        "shares_diluted": shares,
        "shares_outstanding_bs": shares,
        "_provenance": {},
    }


class TestV2Modules(unittest.TestCase):
    def test_filing_diff_toc_skip_added_removed_and_commentary(self) -> None:
        toc = (
            "Table of Contents Item 1A. Risk Factors 4 Item 7. Critical Accounting Policies and Estimates 32 "
            "Note 3. Revenue Recognition 55 Note 12. Related-Party Transactions 72 "
        )
        body_old = (
            "Item 1A. Risk Factors. Customer concentration remained stable across enterprise accounts during the fiscal year. "
            "In fiscal 2024, two distributors accounted for 22% of total revenue and export controls did not apply to our flagship line. "
            "Note 3. Revenue Recognition. We recognize hardware and support revenue upon delivery to end customers with standard 30-day payment terms. "
            "Note 12. Related-Party Transactions. Purchases from Affiliated Supply Co totaled $15 million during fiscal 2024."
        )
        body_new = (
            "Item 1A. Risk Factors. Customer concentration remained stable across enterprise accounts during the fiscal year. "
            "In fiscal 2025, a single distributor accounted for 38% of total revenue and export licensing restrictions halted shipments of high-end accelerators. "
            "Note 3. Revenue Recognition. We recognize software and hardware revenue upon transfer to channel partners and extended selected distributor terms to 120 days. "
            "Note 12. Related-Party Transactions. Purchases from Affiliated Supply Co surged to $95 million and we issued a guarantee for an unconsolidated supplier."
        )
        # Pad between TOC and body so TOC hits occur cleanly in early <5% region
        filler = " Routine financial disclosure sentence. " * 250
        txt_old = toc + filler + body_old
        txt_new = toc + filler + body_new

        sections_new = filing_diff.extract_10k_sections(txt_new)
        self.assertIn("risk_factors", sections_new)
        self.assertIn("revenue_recognition", sections_new)
        self.assertIn("related_party", sections_new)
        self.assertIn("38%", sections_new["risk_factors"])

        diff = filing_diff.compute_yoy_10k_diff(
            txt_new,
            txt_old,
            latest_meta={"form": "10-K", "filing_date": "2026-02-20", "accession": "0001-26-001"},
            prior_meta={"form": "10-K", "filing_date": "2025-02-20", "accession": "0001-25-001"},
        )
        self.assertTrue(diff["available"])
        self.assertGreaterEqual(diff["sections_matched"], 3)
        by_key = {s["section_key"]: s for s in diff["sections"]}
        rf = by_key["risk_factors"]
        self.assertGreater(rf["churn_ratio"], 0.0)
        self.assertIn("38%", rf["added_numeric_tokens"])
        self.assertIn("22%", rf["removed_numeric_tokens"])
        self.assertTrue(any("38%" in c or "export" in c.lower() for c in rf["added_clauses"]))
        self.assertTrue(any("22%" in c for c in rf["removed_clauses"]))

        # Management 8-K Ex 99.1 + Local Transcript Cross-Check
        yr = _make_yr(2025, rev=1000.0, ni=40.0, ocf=240.0, capex=20.0, sbc=180.0)  # Cash FCF=220 vs NI=40 (<50%)
        ref_dicts = [asdict(r) for r in value_engine.reformulate_statements([yr])]
        exhibits = [
            {
                "filename": "ex99-1.htm",
                "filing_date": "2026-02-25",
                "raw_html": "<p>Record Non-GAAP Adjusted EBITDA margin expanded while demand and backlog outlook remained robust across enterprise cohorts.</p>",
            }
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".txt", encoding="utf-8", delete=False) as tf:
            tf.write("Operator: Welcome to Q&A. Analyst asked to clarify pushback on distributor backlog and margin compression.")
            tf_path = tf.name
        try:
            comm = filing_diff.analyze_management_commentary(
                exhibits,
                tf_path,
                {
                    "reformulated": ref_dicts,
                    "forensic": {"available": True, "working_capital": {"dso_delta": 22.0}},
                    "ttm": {"available": True, "latest_q_yoy_rev_growth": 0.02},
                },
            )
        finally:
            Path(tf_path).unlink(missing_ok=True)

        self.assertTrue(comm["available"])
        self.assertTrue(comm["transcript_provided"])
        self.assertGreaterEqual(len(comm["non_gaap_excerpts"]), 1)
        self.assertGreaterEqual(len(comm["guidance_excerpts"]), 1)
        self.assertGreaterEqual(len(comm["qa_excerpts"]), 1)
        checks_str = " | ".join(comm["reality_cross_checks"])
        self.assertIn("Non-GAAP / Adjusted Emphasis", checks_str)
        self.assertIn("Heavy SBC Dilution Gap", checks_str)
        self.assertIn("Receivables Stretch", checks_str)

    def test_sector_models_all_five_verticals_and_fallback(self) -> None:
        # Critical routing test: REIT (6798) must take precedence over Bank (6000-6999);
        # subscription cybersecurity firms under SIC 3577 route to SAAS_CYBER
        self.assertEqual(sector_models.classify_sector(6798, "REAL ESTATE INVESTMENT TRUST"), "REIT")
        self.assertEqual(sector_models.classify_sector(6021, "NATIONAL COMMERCIAL BANKS"), "BANK_FINANCIAL")
        self.assertEqual(sector_models.classify_sector(7372, "PREPACKAGED SOFTWARE"), "SAAS_CYBER")
        self.assertEqual(sector_models.classify_sector(3577, "COMPUTER PERIPHERAL EQUIPMENT", "PANW"), "SAAS_CYBER")
        self.assertEqual(
            sector_models.classify_sector(3577, "COMPUTER PERIPHERAL EQUIPMENT", "CYBR_NEW", {"revenue": 100.0, "deferred_revenue_total": 60.0}),
            "SAAS_CYBER",
        )
        self.assertEqual(sector_models.classify_sector(3674, "SEMICONDUCTORS"), "SEMI_AI_HARDWARE")
        self.assertEqual(sector_models.classify_sector(2834, "PHARMACEUTICAL PREPARATIONS"), "BIOTECH_PHARMA")
        self.assertEqual(sector_models.classify_sector(5331, "VARIETY STORES"), "GENERAL_CORPORATE")

        # 1. SAAS_CYBER: Headline Rule of 40 inflated by SBC (25% rev growth + 20% FCF margin = 45 vs post-SBC = 20)
        y_s1 = _make_yr(2024, rev=800.0, sm=250.0, def_rev=400.0)
        y_s2 = _make_yr(2025, rev=1000.0, ni=30.0, ocf=220.0, capex=20.0, sbc=250.0, sm=280.0, def_rev=420.0)
        refs_s = value_engine.reformulate_statements([y_s1, y_s2])
        val_s = value_engine.compute_valuation_anchor(y_s2, refs_s[-1], {"val": 100.0, "source": "t"}, price=150.0)
        s_saas = sector_models.compute_sector_diagnostics({"sic_int": 7372, "sic_description": "Software"}, [y_s1, y_s2], refs_s, val_s)
        self.assertEqual(s_saas["sector_code"], "SAAS_CYBER")
        self.assertAlmostEqual(s_saas["metrics"]["rule_of_40_fcf"], 45.0, places=1)
        self.assertAlmostEqual(s_saas["metrics"]["true_rule_of_40_post_sbc"], 20.0, places=1)
        self.assertTrue(any("SBC Rule-of-40 Illusion" in f for f in s_saas["sector_flags"]))
        self.assertTrue(any("Severe GAAP-vs-FCF Divergence" in f for f in s_saas["sector_flags"]))

        # 2. SEMI_AI_HARDWARE: Peak gross margin + finished goods surge + purchase obligations
        y_h1 = _make_yr(2023, rev=1000.0, gp=500.0)
        y_h2 = _make_yr(2024, rev=1200.0, gp=600.0)
        y_h3 = _make_yr(2025, rev=1800.0, gp=1260.0)  # GM = 70% vs median 50% (+2000 bps)
        y_h2.update({"inv_finished": 40.0, "inv_raw": 50.0})
        y_h3.update({"inv_finished": 100.0, "inv_raw": 55.0, "purchase_obligations": 600.0, "nonmarketable_equity": 100.0})
        refs_h = value_engine.reformulate_statements([y_h1, y_h2, y_h3])
        val_h = value_engine.compute_valuation_anchor(y_h3, refs_h[-1], {"val": 100.0, "source": "t"}, price=100.0)
        s_semi = sector_models.compute_sector_diagnostics({"sic_int": 3674}, [y_h1, y_h2, y_h3], refs_h, val_h)
        self.assertEqual(s_semi["sector_code"], "SEMI_AI_HARDWARE")
        self.assertGreater(s_semi["metrics"]["gross_margin_vs_median_bps"], 500.0)
        self.assertGreater(s_semi["metrics"]["fg_minus_raw_skew"], 0.40)
        self.assertGreaterEqual(len(s_semi["sector_flags"]), 4)

        # 3. BANK_FINANCIAL: P/TBV, ROTCE, AOCI stress, Loans/Deposits
        y_b1 = _make_yr(2024, eq=500.0, gw=100.0, intang=50.0, ta=4000.0)
        y_b2 = _make_yr(2025, ni=50.0, eq=500.0, gw=100.0, intang=50.0, ta=4200.0, aoci=-80.0)  # TCE=350, AOCI/TCE=-22.9%
        y_b2.update({"net_interest_income": 120.0, "credit_loss_provision": 40.0, "loans_net": 2600.0, "deposits": 2500.0})
        refs_b = value_engine.reformulate_statements([y_b1, y_b2], is_financial_sector=True)
        val_b = value_engine.compute_valuation_anchor(y_b2, refs_b[-1], {"val": 100.0, "source": "t"}, price=7.0)
        s_bank = sector_models.compute_sector_diagnostics({"sic_int": 6021}, [y_b1, y_b2], refs_b, val_b)
        self.assertEqual(s_bank["sector_code"], "BANK_FINANCIAL")
        self.assertAlmostEqual(s_bank["metrics"]["tangible_common_equity"], 350.0, places=2)
        self.assertAlmostEqual(s_bank["metrics"]["p_tbv"], 2.0, places=2)
        self.assertAlmostEqual(s_bank["metrics"]["loans_to_deposits"], 1.04, places=2)
        self.assertGreaterEqual(len(s_bank["sector_flags"]), 3)

        # 4. REIT: FFO, AFFO Proxy, Dividend Coverage > 100% AFFO, plus unclassified NotesPayable net debt
        y_r1 = _make_yr(2024, ni=40.0, da=80.0)
        y_r2 = _make_yr(2025, ni=50.0, da=90.0, capex=12.0, div_paid=-135.0, debt=0.0, cash=20.0, opinc=80.0)
        y_r2.update({"real_estate_da": 90.0, "gain_on_real_estate_sale": 10.0, "reit_notes_payable": 800.0, "reit_loans_payable": 100.0})  # FFO = 130; AFFO = 118; Net Debt = 880; EBITDA = 170 -> 5.18x
        refs_r = value_engine.reformulate_statements([y_r1, y_r2], is_financial_sector=True)
        val_r = value_engine.compute_valuation_anchor(y_r2, refs_r[-1], {"val": 100.0, "source": "t"}, price=35.0)
        s_reit = sector_models.compute_sector_diagnostics({"sic_int": 6798, "sic_description": "REAL ESTATE INVESTMENT TRUST"}, [y_r1, y_r2], refs_r, val_r)
        self.assertEqual(s_reit["sector_code"], "REIT")
        self.assertAlmostEqual(s_reit["metrics"]["ffo"], 130.0, places=2)
        self.assertAlmostEqual(s_reit["metrics"]["affo_proxy"], 118.0, places=2)
        self.assertAlmostEqual(s_reit["metrics"]["net_debt_to_ebitda_proxy"], 880.0 / 170.0, places=2)
        self.assertTrue(any("AFFO Dividend Deficit" in f for f in s_reit["sector_flags"]))

        # 5. BIOTECH_PHARMA: Cash Runway < 6 quarters + Heavy 1Y Dilution
        y_p1 = _make_yr(2024, rev=50.0, ni=-120.0, ocf=-100.0, cash=300.0, rd=120.0, shares=100.0)
        y_p2 = _make_yr(2025, rev=60.0, ni=-180.0, ocf=-160.0, cash=160.0, rd=150.0, shares=125.0)  # Q burn=40, runway=4.0q, dil=+25%
        refs_p = value_engine.reformulate_statements([y_p1, y_p2])
        val_p = value_engine.compute_valuation_anchor(y_p2, refs_p[-1], {"val": 125.0, "source": "t"}, price=10.0)
        s_bio = sector_models.compute_sector_diagnostics(
            {"sic_int": 2836},
            [y_p1, y_p2],
            refs_p,
            val_p,
            sec_events={"shelf_offerings_count_3y": 3},
        )
        self.assertEqual(s_bio["sector_code"], "BIOTECH_PHARMA")
        self.assertAlmostEqual(s_bio["metrics"]["cash_runway_quarters"], 4.0, places=2)
        self.assertAlmostEqual(s_bio["metrics"]["dilution_1y_pct"], 0.25, places=3)
        self.assertGreaterEqual(len(s_bio["sector_flags"]), 3)

    def test_real_options_bs_rnpv_hurdle_matrix_and_sotp(self) -> None:
        # Canonical Black-Scholes call verification: S=100, K=100, T=1, r=0.05, sigma=0.20 -> ~10.4506
        bs = real_options.black_scholes_real_option(s_pv=100.0, k_capex=100.0, t_years=1.0, r_f=0.05, sigma=0.20, prob_success=0.5)
        self.assertAlmostEqual(bs["gross_bs_value"], 10.4506, places=3)
        self.assertAlmostEqual(bs["risk_adjusted_value"], 5.2253, places=3)
        self.assertEqual(real_options.black_scholes_real_option(0.0, 100.0, 1.0, 0.05, 0.20)["gross_bs_value"], 0.0)
        self.assertAlmostEqual(real_options.black_scholes_real_option(120.0, 0.0, 1.0, 0.05, 0.20)["gross_bs_value"], 120.0, places=4)

        # Market-implied decomposition + Hurdle Matrix + BS/rNPV SOTP Bridge
        val_mock = {
            "available": True,
            "price": 400.0,
            "shares_outstanding": 1e9,
            "market_cap": 400e9,
            "required_return_eq": 0.09,
            "risk_free_rate": 0.05,
            "v_gdp_per_share": 40.0,
            "b0": 30e9,
        }
        annual_mock = [_make_yr(2025, rev=100e9)]
        ro = real_options.compute_real_options_analysis(
            val_mock,
            annual_mock,
            option_pv_b=500.0,
            option_capex_b=100.0,
            option_years=5.0,
            option_vol=0.50,
            option_prob=0.50,
        )
        self.assertTrue(ro["available"])
        self.assertAlmostEqual(ro["core_floor_per_share"], 40.0, places=2)
        self.assertAlmostEqual(ro["embedded_option_per_share"], 360.0, places=2)
        self.assertEqual(ro["option_regime"], "OPTION_DOMINATED (>=65% of MktCap)")
        self.assertGreaterEqual(len(ro["hurdle_matrix"]), 6)
        self.assertTrue(ro["bs_rnpv_pricer"]["provided"])
        self.assertEqual(len(ro["bs_rnpv_pricer"]["sensitivity_grid"]), 3)
        self.assertGreater(ro["bs_rnpv_pricer"]["sotp_value_per_share"], 40.0)

    def test_interrogation_dossier_budget_and_openai_audit(self) -> None:
        yr = _make_yr(2025, rev=1000.0, ni=100.0)
        refs = [asdict(r) for r in value_engine.reformulate_statements([yr])]
        payload = {
            "mode": "both",
            "core": {
                "metadata": {"ticker": "SMCI", "name": "Super Micro", "cik10": "0001375365", "sic": "3571", "sic_description": "Electronic Computers"},
                "valuation": {"available": True, "price": 50.0, "market_cap": 5000.0, "p_e": 20.0, "v_no_growth_per_share": 30.0, "speculation_weight_pct": 0.4, "g_implied": 0.05},
                "reformulated": refs,
                "forensic": {"available": True, "beneish": {"m_score": 0.11}, "divergences": ["DSO stretched"]},
                "quant_diagnostics": {"piotroski_f_score": {"score": 4}, "diagnostic_flags": ["Accruals elevated"]},
                "restatement_diffs": [{"concept_tag": "Revenues"}],
            },
            "pro": {
                "dechow_f_score": {"available": True, "f_score": 2.9},
                "reserve_and_sustainability": {"available": True, "s_score_analysis": {"s_score_numeric": 0.35}},
                "modern_earnings_management": {"active_modern_flags": ["Finished-Goods Inventory Skew"]},
                "sector_specialization": {"available": True, "sector_code": "SEMI_AI_HARDWARE", "metrics": {"inv_pct_rev": 0.25}, "sector_flags": ["Inventory build"]},
                "real_options": {"available": True, "core_floor_per_share": 30.0, "core_floor_basis": "GDP", "embedded_option_total_usd": 2000.0, "embedded_option_pct_mktcap": 0.40, "option_regime": "HYBRID", "hurdle_matrix": []},
                "filing_10k_audit": {"annual_filing_audit": {"available": True, "auditor": "Big 4"}},
                "form4_insiders": {"skipped": False, "open_market_buys_count": 0, "open_market_sells_count": 5, "open_market_buys_usd": 0.0, "open_market_sells_usd": 10_000_000.0, "cluster_selling_flag": True},
            },
        }
        # Deliberately tiny max_chars budget to prove Section D prompt is never truncated away
        dossier = interrogation.build_interrogation_dossier(payload, {"available": False, "reason": "No prior"}, None, max_chars=2800)
        self.assertLessEqual(len(dossier), 4500)
        self.assertIn("D. Frontier-Model Interrogation Prompt", dossier)
        self.assertIn("Rule 2 (Zero-Defamation)", dossier)

        with mock.patch.dict("os.environ", {"OPENAI_API_KEY": ""}, clear=False):
            with self.assertRaises(ValueError):
                interrogation.run_openai_compatible_audit(dossier, api_key="")

        mock_resp = mock.MagicMock()
        mock_resp.read.return_value = json.dumps({"choices": [{"message": {"content": "Verified 7-axis finding."}}], "usage": {"total_tokens": 500}}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_resp.__exit__.return_value = False
        with mock.patch("urllib.request.urlopen", return_value=mock_resp):
            audit = interrogation.run_openai_compatible_audit(dossier, model="gpt-6.3-astra", api_key="sk-test-dummy")
        self.assertEqual(audit["model"], "gpt-6.3-astra")
        self.assertIn("Verified 7-axis finding.", audit["analysis_markdown"])

    def test_edgar_client_events_exhibits_and_ttm_scenario_lattice(self) -> None:
        today = date.today()
        d1 = (today - timedelta(days=30)).isoformat()
        d2 = (today - timedelta(days=395)).isoformat()
        d_8k = (today - timedelta(days=15)).isoformat()
        subs = {
            "filings": {
                "recent": {
                    "form": ["8-K", "10-K", "10-K/A", "10-K"],
                    "filingDate": [d_8k, d1, d1, d2],
                    "items": ["2.02,9.01", "", "", ""],
                    "accessionNumber": ["0001-26-888", "0001-26-101", "0001-26-102", "0001-25-101"],
                    "primaryDocument": ["f8k.htm", "f10k_26.htm", "f10ka.htm", "f10k_25.htm"],
                }
            }
        }
        ev = edgar_client.extract_sec_events(subs)
        self.assertEqual(len(ev["recent_annual_filings"]), 2)
        self.assertEqual(ev["recent_annual_filings"][0]["accession"], "0001-26-101")
        self.assertEqual(ev["recent_annual_filings"][1]["accession"], "0001-25-101")
        self.assertEqual(len(ev["recent_earnings_8ks"]), 1)

        idx_items = [
            {"name": "f8k.htm", "size": "12000"},
            {"name": "ex99-1.htm", "size": "45000"},
            {"name": "R1.htm", "size": "9000"},
        ]
        with mock.patch.object(edgar_client, "fetch_filing_index", return_value=idx_items):
            with mock.patch.object(edgar_client, "fetch_filing_text", return_value="<p>Q3 Release Revenue</p>"):
                exhibits = edgar_client.fetch_earnings_release_exhibits(1045810, ev["recent_earnings_8ks"][0], use_cache=False)
        self.assertEqual(len(exhibits), 1)
        self.assertEqual(exhibits[0]["filename"], "ex99-1.htm")

        # TTM-anchored Scenario Lattice must exceed FY-anchored lattice when TTM revenue/OI doubled
        a1 = _make_yr(2025, rev=1000.0, ni=100.0, opinc=140.0)
        a2 = _make_yr(2026, rev=1300.0, ni=150.0, opinc=200.0)
        ref_objs = value_engine.reformulate_statements([a1, a2])
        ref_dicts = [asdict(r) for r in ref_objs]
        ttm_snap = {"available": True, "latest_q_end": "2026-09-30", "ttm_revenue": 2400.0, "ttm_operating_income": 600.0, "ttm_net_income": 480.0, "latest_q_yoy_rev_growth": 0.80}
        val = value_engine.compute_valuation_anchor(a2, ref_objs[-1], {"val": 100.0, "source": "t"}, price=50.0, ttm_snapshot=ttm_snap, use_ttm=True)
        lat_fy = xray_engine.compute_scenario_lattice([a1, a2], ref_dicts, val, use_ttm=False)
        lat_ttm = xray_engine.compute_scenario_lattice([a1, a2], ref_dicts, val, ttm_snapshot=ttm_snap, use_ttm=True)
        self.assertFalse(lat_fy["ttm_anchored"])
        self.assertTrue(lat_ttm["ttm_anchored"])
        self.assertGreater(lat_ttm["prob_weighted_per_share"], lat_fy["prob_weighted_per_share"])
        self.assertIn("(TTM-Anchored)", lat_ttm["scenarios"][0]["model_basis"])


if __name__ == "__main__":
    unittest.main()
