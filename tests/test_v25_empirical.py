"""Offline unit tests for edgar-xray v2.5 empirical research upgrades."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import edgar_client  # noqa: E402
import filing_diff  # noqa: E402
import interrogation  # noqa: E402
import value_engine  # noqa: E402
import xray_engine  # noqa: E402


def _make_hist_yr(fy: int, rev: float = 1000.0, rd: float = 120.0, sga: float = 300.0, emp: float = 1000.0) -> dict:
    opinc = rev * 0.18
    ni = opinc * 0.80
    return {
        "fiscal_year": fy,
        "period_end": f"{fy}-12-31",
        "revenue": rev,
        "cogs": rev * 0.35,
        "gross_profit": rev * 0.65,
        "rd_expense": rd,
        "sga_expense": sga,
        "sm_expense": sga * 0.60,
        "operating_income": opinc,
        "interest_expense": 5.0,
        "interest_income": 4.0,
        "pretax_income": opinc - 1.0,
        "tax_expense": (opinc - 1.0) * 0.20,
        "net_income": ni,
        "da": 30.0,
        "real_estate_da": 30.0,
        "gain_on_real_estate_sale": 0.0,
        "gross_ppe": 400.0,
        "ppe_net": 220.0,
        "sbc": 40.0,
        "ocf": ni + 35.0,
        "cfi": -35.0,
        "capex": 30.0,
        "cash": 200.0,
        "financial_assets": 250.0,
        "st_investments": 50.0,
        "lt_investments": 0.0,
        "receivables": 120.0,
        "allowance_for_doubtful_accounts": 4.0,
        "inventory": 80.0,
        "ap": 60.0,
        "accrued_liabilities": 40.0,
        "deferred_revenue_total": 150.0,
        "current_assets": 500.0,
        "current_liabilities": 260.0,
        "goodwill": 50.0,
        "intangibles": 20.0,
        "total_assets": 900.0,
        "st_debt_clean": 10.0,
        "lt_debt_clean": 90.0,
        "total_debt": 100.0,
        "total_liabilities": 450.0,
        "equity": 450.0,
        "retained_earnings": 270.0,
        "preferred_stock": 0.0,
        "operating_lease_liability": 0.0,
        "shares_outstanding_bs": 100.0,
        "shares_diluted": 102.0,
        "dividends_paid": 0.0,
        "buybacks": 10.0,
        "equity_issuance": 0.0,
        "debt_issuance": 0.0,
        "employee_count": emp,
        "comprehensive_income": ni,
        "aoci": 0.0,
        "_provenance": {},
    }


class TestIntangibleCapitalAdjustment(unittest.TestCase):
    def test_perpetual_inventory_and_gaap_identity_preservation(self) -> None:
        annual = [_make_hist_yr(fy, rev=1000 + i * 100, rd=150.0, sga=400.0) for i, fy in enumerate(range(2021, 2026))]
        refs = value_engine.reformulate_statements(annual, is_financial_sector=False)
        for r in refs:
            self.assertAlmostEqual(r.identity_bs_error, 0.0, places=6)
            self.assertAlmostEqual(r.identity_is_error, 0.0, places=6)

        val = value_engine.compute_valuation_anchor(annual[-1], refs[-1], {"val": 100.0, "source": "Test"}, price=35.0)
        ic = value_engine.compute_intangible_capital_adjustment(annual, refs, val, is_financial_sector=False)

        self.assertTrue(ic["available"])
        self.assertGreater(ic["knowledge_capital"], 450.0)
        self.assertGreater(ic["organization_capital"], 350.0)
        self.assertGreater(ic["b_int"], refs[-1].cse)
        self.assertLess(ic["p_b_int"], val["p_b"])
        self.assertIsNotNone(ic["rnoa_int"])
        # Financial institutions must still be excluded
        ic_fin = value_engine.compute_intangible_capital_adjustment(annual, refs, val, is_financial_sector=True)
        self.assertFalse(ic_fin["available"])

        # Offline --no-quote report must still render Off-Balance Intangible Capital
        no_quote_val = value_engine.compute_valuation_anchor(annual[-1], refs[-1], {"val": 100.0, "source": "Test"}, price=None)
        ic_nq = value_engine.compute_intangible_capital_adjustment(annual, refs, no_quote_val, is_financial_sector=False)
        self.assertIsNotNone(ic_nq["b_int_per_share"])
        md = value_engine.format_markdown_report(
            {
                "metadata": {"name": "Test Tech", "ticker": "TTCH", "cik10": "0000000001", "sic": "7372", "sic_description": "SOFTWARE", "fiscal_year_end": "1231", "is_financial_sector": False},
                "quote": {"price": None},
                "quote_error": "Skipped (--no-quote)",
                "currencies": ["USD"],
                "currency_warning": None,
                "ttm": None,
                "reformulated": [asdict_row for asdict_row in [r.__dict__ for r in refs]],
                "valuation": no_quote_val,
                "intangible_capital": ic_nq,
                "forensic": {"available": False},
                "quant_diagnostics": {"available": False},
                "sec_events": {"high_risk_events": [], "shelf_offerings_count_3y": 0, "comment_letters_3y": []},
                "restatement_diffs": [],
            }
        )
        self.assertIn("Off-Balance Intangible Capital", md)
        self.assertIn("Identity Audit", md)


class TestBlindModeAndAtomicProvenance(unittest.TestCase):
    def test_blind_redaction_and_unmask_for_multiword_issuer(self) -> None:
        payload = {
            "core": {
                "metadata": {
                    "ticker": "PANW",
                    "name": "Palo Alto Networks, Inc.",
                    "cik10": "0001327567",
                    "cik_int": 1327567,
                    "sic": "3577",
                    "sic_description": "COMPUTER PERIPHERAL EQUIPMENT, NEC",
                },
                "valuation": {"available": True, "price": 190.0, "market_cap": 130e9, "p_e": 95.0, "v_no_growth_per_share": 25.0, "speculation_weight_pct": 0.87, "g_implied": 0.075},
                "reformulated": [{"revenue": 9e9, "oi": 1.3e9, "net_income": 1.1e9, "fcf_cash": 3.5e9, "fcf_after_sbc": 2.2e9, "noa": 4e9, "cse": 7e9, "rnoa": 0.32, "identity_bs_error": 0.0, "identity_is_error": 0.0}],
                "intangible_capital": {"available": True, "total_intangible_capital": 6e9, "knowledge_capital": 4e9, "organization_capital": 2e9, "b_int": 13e9, "p_b_int": 10.0, "rnoa_int": 0.24},
                "forensic": {"available": True, "beneish": {"m_score": -2.3}, "divergences": ["Palo Alto Networks capitalized sales commissions."]},
                "quant_diagnostics": {"piotroski_f_score": {"score": 7}, "diagnostic_flags": []},
                "restatement_diffs": [],
            },
            "pro": {
                "form4_insiders": {
                    "skipped": False,
                    "open_market_buys_count": 0,
                    "open_market_buys_usd": 0.0,
                    "open_market_sells_count": 5,
                    "open_market_sells_usd": 45e6,
                    "discretionary_sells_count": 2,
                    "discretionary_sells_usd": 12e6,
                    "distinct_sellers": ["Nikesh Arora"],
                    "discretionary_sellers": ["Nikesh Arora"],
                    "c_suite_sellers": ["Nikesh Arora"],
                    "cluster_selling_flag": False,
                    "top_sells": [{"owner": "Nikesh Arora", "usd_value": 12e6}],
                },
                "filing_10k_audit": {"annual_filing_audit": {"available": False}, "cfo_cao_departures": []},
                "audit_report_signals": {"available": True, "cam_latest_themes": ["revenue_recognition"], "new_cam_themes": ["ma_valuation"], "new_high_risk_cam_flag": True, "re_audit_flag": False},
                "exhibit_21_diff": {"available": True, "latest_count": 42, "prior_count": 28, "delta_count": 14, "offshore_latest": 9, "offshore_share_latest": 0.214, "subsidiary_bloat_flag": True},
                "disclosure_quality": {"available": True, "gunning_fog_latest": 21.4, "gunning_fog_delta": 1.8, "length_bloat_pct": 0.28, "xbrl_tag_count": 320, "asc606_principal_agent": {"detected": True, "snippets": ["Palo Alto acts as principal for PANW cloud bundles on paloaltonetworks.com."]}, "principal_rpt_flag": False, "poison_pill_flag": False, "item_408_flag": True, "item_408_snippets": ["Rule 10b5-1 trading arrangement terminated by Nikesh Arora."]},
            },
        }
        diff_res = {
            "available": True,
            "latest_filing": {"form": "10-K", "filing_date": "2026-09-01"},
            "prior_filing": {"filing_date": "2025-09-02"},
            "sections_matched": 4,
            "high_churn_sections": [
                {
                    "label": "Revenue Recognition (ASC 606)",
                    "churn_ratio": 0.22,
                    "added_numeric_tokens": ["60 months"],
                    "removed_numeric_tokens": [],
                    "added_clauses": ["PANW (CIK 0001327567-26-000101) extended multi-year contract recognition for Palo Alto firewall bundles."],
                    "removed_clauses": [],
                }
            ],
        }
        comm_res = {
            "available": True,
            "sources": ["PANW 8-K Ex 99.1"],
            "nongaap_persistence": {"filings_checked": 3, "persistent_categories": ["Stock-Based Compensation"], "persistent_nongaap_flag": True},
            "reality_cross_checks": ["Recurring SBC adjustments across 3 consecutive releases for Palo Alto Networks, Inc."],
            "non_gaap_excerpts": ["Palo Alto delivered record Non-GAAP billings."],
            "guidance_excerpts": [],
            "qa_excerpts": [],
        }

        dossier, rmap = interrogation.build_interrogation_dossier_with_map(
            payload, diff_res, comm_res, blind_mode=True
        )
        # Zero identity leakage
        for leak in ("Palo Alto", "PANW", "0001327567", "1327567", "Nikesh Arora", "paloaltonetworks.com"):
            self.assertNotIn(leak.lower(), dossier.lower(), f"Leaked identifier: {leak}")
        # Atomic provenance & redaction tokens present
        self.assertIn("[E1]", dossier)
        self.assertIn("[D1]", dossier)
        self.assertIn("[M1]", dossier)
        self.assertIn("[TARGET_CO]", dossier)
        self.assertIn("[INSIDER_1]", dossier)

        fake_ai_reply = "Finding [E3] and [D1]: [TARGET_CO] ([TARGET_TICKER]) saw [INSIDER_1] sell into [M1]."
        restored = interrogation.unmask_blind_text(fake_ai_reply, rmap)
        self.assertIn("Palo Alto Networks, Inc.", restored)
        self.assertIn("PANW", restored)
        self.assertIn("Nikesh Arora", restored)
        self.assertIn("Post-Audit Identity Unmasking Legend", restored)

    def test_single_letter_ticker_guardrail_preserves_prose(self) -> None:
        payload = {
            "core": {
                "metadata": {"ticker": "O", "name": "Realty Income Corporation", "cik10": "0000726728", "cik_int": 726728, "sic": "6798", "sic_description": "REITS"},
                "valuation": {"available": False},
                "reformulated": [{"revenue": 5e9, "oi": 2e9, "net_income": 1e9, "fcf_cash": 2e9, "fcf_after_sbc": 2e9, "noa": 40e9, "cse": 25e9, "identity_bs_error": 0.0, "identity_is_error": 0.0}],
                "forensic": {"available": False},
                "quant_diagnostics": {},
                "restatement_diffs": [],
            },
            "pro": {"form4_insiders": {"skipped": True}, "filing_10k_audit": {"annual_filing_audit": {"available": False}}},
        }
        dossier, _ = interrogation.build_interrogation_dossier_with_map(payload, None, None, blind_mode=True)
        self.assertNotIn("Realty Income", dossier)
        self.assertIn("[TARGET_CO] ([TARGET_TICKER])", dossier)
        # Normal prose 'O' words remain intact
        self.assertIn("Operating Reformulation", dossier)
        self.assertIn("Option", dossier)


class TestCamReauditExhibit21AndDisclosureQuality(unittest.TestCase):
    def test_cam_section_pattern_and_reaudit(self) -> None:
        self.assertTrue(any(p[0] == "critical_audit_matters" for p in filing_diff.SECTION_PATTERNS))
        prior_10k = (
            "Table of Contents Critical Audit Matters .... 45\n"
            "ITEM 8. Report of Independent Registered Public Accounting Firm\n"
            "Critical Audit Matters\n"
            "Revenue recognition involved complex variable consideration judgments.\n"
        )
        latest_10k = (
            "ITEM 8. Report of Independent Registered Public Accounting Firm\n"
            "The financial statements for 2024 were previously audited by other auditors whose report dated March 1, 2025 expressed an unqualified opinion; certain prior period adjustments required re-audit procedures.\n"
            "Critical Audit Matters\n"
            "Revenue recognition involved variable consideration judgments.\n"
            "Goodwill impairment testing of the Enterprise reporting unit required significant valuation assumptions.\n"
        )
        sig = filing_diff.analyze_audit_report_signals(latest_10k, prior_10k)
        self.assertTrue(sig["available"])
        self.assertIn("goodwill_impairment", sig["new_cam_themes"])
        self.assertTrue(sig["new_high_risk_cam_flag"])
        self.assertTrue(sig["re_audit_flag"])

    def test_exhibit_21_subsidiary_and_offshore_bloat(self) -> None:
        prior_html = "\n".join(
            [f"<p>Alpha OpCo {i} Inc. (Delaware)</p>" for i in range(10)]
        )
        latest_html = prior_html + "\n" + "\n".join(
            [f"<p>Beta Holding {i} Ltd. (Cayman Islands)</p>" for i in range(6)]
        )
        res = filing_diff.compare_exhibit_21(
            {"filename": "ex21_new.htm", "raw_html": latest_html},
            {"filename": "ex21_old.htm", "raw_html": prior_html},
        )
        self.assertTrue(res["available"])
        self.assertEqual(res["latest_count"], 16)
        self.assertEqual(res["prior_count"], 10)
        self.assertEqual(res["delta_count"], 6)
        self.assertTrue(res["subsidiary_bloat_flag"])

        # Real-world SEC Exhibit 21 filename matching (e.g. panwex211fy26.htm vs panwex231fy26.htm)
        fake_index = [
            {"name": "panw-20260731.htm", "size": "1500000"},
            {"name": "panwex231fy26.htm", "size": "12000"},
            {"name": "panwex211fy26.htm", "size": "48000"},
        ]
        with mock.patch.object(edgar_client, "fetch_filing_index", return_value=fake_index), mock.patch.object(
            edgar_client, "fetch_filing_text", return_value="<p>Sub A (Delaware)</p>"
        ) as m_txt:
            ex21_hit = edgar_client.fetch_exhibit_21(1327567, {"accession": "0001327567-26-000023", "primary_document": "panw-20260731.htm"}, use_cache=False)
        self.assertIsNotNone(ex21_hit)
        self.assertEqual(ex21_hit["filename"], "panwex211fy26.htm")
        m_txt.assert_called_once()

    def test_principal_rpt_boilerplate_suppression(self) -> None:
        txt = (
            "ITEM 13. Certain Relationships and Related Transactions, and Director Independence. "
            "The information required by this item will be set forth in the Proxy Statement and is incorporated herein by reference. "
            "ITEM 15. EXHIBITS. 10-K 001-35594 10.16 Amended and Restated Outside Director Compensation Policy."
        )
        dq = filing_diff.analyze_disclosure_quality_and_governance(txt)
        self.assertFalse(dq["principal_rpt_flag"])
        self.assertEqual(dq["principal_rpt_snippets"], [])

    def test_disclosure_quality_fog_asc606_rpt_poison_pill_item408(self) -> None:
        prior_txt = (
            "NOTE 2. REVENUE RECOGNITION\nSales of software licenses are recognized ratably.\n"
            "We have strong demand. Our platform is fast. Users love it. Growth remained steady. " * 25
        )
        latest_txt = (
            "NOTE 2. REVENUE RECOGNITION\nIn reseller arrangements, management evaluates whether the company acts as principal versus agent on a gross versus net basis.\n"
            "ITEM 13. RELATED PARTY TRANSACTIONS\n"
            "During 2025 the company leased an aircraft from an entity owned by our Chief Executive Officer for $4.2 million.\n"
            "Proxy statement references are not applicable here.\n"
            "In June 2026 the Board adopted a stockholder rights plan (poison pill) triggered at 10% beneficial ownership.\n"
            "ITEM 9B. Item 408(a) disclosure: A Rule 10b5-1 trading arrangement was terminated ahead of schedule by the President.\n"
            "Notwithstanding complex interjurisdictional consolidated restructuring initiatives incorporating multifaceted contingencies, subsidiaries experienced macroeconomic uncertainties. " * 15
        )
        dq = filing_diff.analyze_disclosure_quality_and_governance(latest_txt, prior_txt, xbrl_tag_count=412)
        self.assertTrue(dq["available"])
        self.assertEqual(dq["xbrl_tag_count"], 412)
        self.assertGreater(dq["gunning_fog_delta"], 1.5)
        self.assertTrue(dq["obfuscation_drift_flag"])
        self.assertTrue(dq["asc606_principal_agent"]["newly_added_yoy"])
        self.assertTrue(dq["principal_rpt_flag"])
        self.assertTrue(dq["poison_pill_flag"])
        self.assertTrue(dq["item_408_flag"])
        self.assertEqual(dq["item_408_counts"]["terminated"], 1)


class TestWorkforceOverbuildingDiscretionaryInsidersAndPersistence(unittest.TestCase):
    def test_workforce_overbuilding_divergence(self) -> None:
        y_prev = _make_hist_yr(2024, rev=1000.0, emp=1000.0)
        y_curr = _make_hist_yr(2025, rev=1020.0, emp=1250.0)  # +25% headcount vs +2% rev
        refs = value_engine.reformulate_statements([y_prev, y_curr])
        mod = xray_engine.compute_modern_earnings_management(
            [y_prev, y_curr],
            [r.__dict__ for r in refs],
            {"available": False},
            {"available": False},
        )
        wf = mod["workforce_and_financing"]
        self.assertTrue(wf["overbuilding_divergence_flag"])
        self.assertFalse(wf["headcount_drop_flag"])
        self.assertTrue(any("Workforce Overbuilding Divergence" in fl for fl in mod["active_modern_flags"]))

    def test_attention_timed_discretionary_insider_selling(self) -> None:
        subs = {
            "filings": {
                "recent": {
                    "form": ["4", "4"],
                    "accessionNumber": ["0001-26-000001", "0001-26-000002"],
                    "filingDate": ["2026-12-01", "2026-12-10"],
                    "primaryDocument": ["f4_1.xml", "f4_2.xml"],
                }
            }
        }
        xml_disc = """<ownershipDocument>
            <rptOwnerName>Jane CEO</rptOwnerName>
            <isOfficer>1</isOfficer>
            <officerTitle>Chief Executive Officer</officerTitle>
            <aff10b5One>0</aff10b5One>
            <nonDerivativeTransaction>
                <transactionCoding><transactionCode>S</transactionCode></transactionCoding>
                <transactionDate><value>2026-12-01</value></transactionDate>
                <transactionAmounts>
                    <transactionShares><value>100000</value></transactionShares>
                    <transactionPricePerShare><value>65.00</value></transactionPricePerShare>
                    <transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode>
                </transactionAmounts>
            </nonDerivativeTransaction>
        </ownershipDocument>"""
        xml_plan = xml_disc.replace("Jane CEO", "Bob VP").replace("Chief Executive Officer", "VP Sales").replace("<aff10b5One>0</aff10b5One>", "<aff10b5One>1</aff10b5One>").replace("100000", "20000")

        with mock.patch.object(edgar_client, "fetch_filing_text", side_effect=[xml_disc, xml_plan]):
            f4 = edgar_client.fetch_recent_form4_transactions(subs, 12345, lookback_days=3650, use_cache=False)

        self.assertEqual(f4["discretionary_sells_count"], 1)
        self.assertAlmostEqual(f4["discretionary_sells_usd"], 6_500_000.0)
        self.assertTrue(f4["discretionary_selling_flag"])

        attn = xray_engine.compute_attention_insider_signal(
            f4,
            {"signals": {"wikipedia_attention": {"available": True, "yoy_pct": 0.45}}},
            {"pct_from_52w_high": -0.02, "six_month_vol": 0.55},
        )
        self.assertTrue(attn["attention_elevated"])
        self.assertTrue(attn["attention_timed_selling_flag"])
        self.assertEqual(attn["regime"], "ATTENTION_TIMED_DISCRETIONARY_SELLING")

    def test_multi_quarter_nongaap_persistence_and_implementable_watchlist(self) -> None:
        exhibits = [
            {"filename": "ex99_1.htm", "filing_date": f"2026-0{q}-01", "accession": f"0001-26-00000{q}", "raw_html": "<p>Non-GAAP operating income excludes stock-based compensation expense and restructuring charges.</p>"}
            for q in (1, 2, 3)
        ]
        comm = filing_diff.analyze_management_commentary(exhibits, None, {"reformulated": [{"revenue": 1000.0, "net_income": 50.0, "fcf_cash": 200.0}]})
        self.assertTrue(comm["nongaap_persistence"]["persistent_nongaap_flag"])
        self.assertIn("Stock-Based Compensation", comm["nongaap_persistence"]["persistent_categories"])
        self.assertTrue(any("Persistent Non-GAAP Exclusion Alert" in c for c in comm["reality_cross_checks"]))

        def _fake_xray(ticker: str, **kwargs) -> dict:
            if ticker == "ILLIQ":
                adtv, mod_cnt = 1_500_000.0, 2  # ~324 bps $10M impact
            else:
                adtv, mod_cnt = 500_000_000.0, 2  # ~22 bps $10M impact
            return {
                "core": {
                    "metadata": {"ticker": ticker, "name": ticker},
                    "quote": {"six_month_vol": 0.40, "adtv_20d_usd": adtv},
                    "valuation": {"available": True, "enterprise_p_e": 30.0, "g_implied": 0.05, "speculation_weight_pct": 0.50},
                    "forensic": {"available": True, "beneish": {"flag": False, "m_score": -2.0}, "divergences": []},
                    "quant_diagnostics": {"piotroski_f_score": {"score": 5}},
                    "sec_events": {"high_risk_events": [], "ownership_alt_events": {}},
                    "restatement_diffs": [],
                },
                "pro": {
                    "reserve_and_sustainability": {"available": False},
                    "dechow_f_score": {"available": False},
                    "modern_earnings_management": {"available": True, "active_modern_flags": ["flag"] * mod_cnt},
                    "short_risk_playbook": {"volatility_sizing": {"max_position_size_nav": 0.03}, "crowd_mob_regime": "NORMAL"},
                    "alt_data": {"signals": {"sec_ownership": {"form144_accel_flag": False}}},
                },
            }

        with mock.patch.object(xray_engine, "run_xray_analysis", side_effect=_fake_xray):
            wl_impl = xray_engine.run_watchlist_screen(["ILLIQ", "LIQ"], skip_quote=True, sort_by="implementable")
        self.assertEqual(wl_impl["sort_by"], "implementable")
        self.assertEqual(wl_impl["rows"][0]["ticker"], "LIQ")
        self.assertGreater(wl_impl["rows"][0]["implementable_score"], wl_impl["rows"][1]["implementable_score"])
        self.assertLess(wl_impl["rows"][0]["est_10m_impact_bps"], wl_impl["rows"][1]["est_10m_impact_bps"])
        md = xray_engine.format_watchlist_markdown(wl_impl)
        self.assertIn("$10M Imp(bps)", md)
        self.assertIn("ImplScore", md)


if __name__ == "__main__":
    unittest.main()
