"""Offline unit tests for edgar-xray v3.5 (HTML SCT/ASC-280 tables, 20-F Ex-8.1, concentration fixes, Markdown safety, and PIT validator)."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import edgar_client  # noqa: E402
import filing_diff  # noqa: E402
import interrogation  # noqa: E402
import pit_validator  # noqa: E402
import proxy_audit  # noqa: E402
import table_parser  # noqa: E402
import value_engine  # noqa: E402
import xray_engine  # noqa: E402


class TestSctCeoCompParser(unittest.TestCase):
    def test_nvda_split_title_and_sup_footnotes(self) -> None:
        html_doc = """<html><body><table>
        <tr><th>Name and Principal Position</th><th>Fiscal Year</th><th>Salary ($)</th><th>Stock Awards ($)<sup>(1)</sup></th><th>Non-Equity Incentive ($)</th><th>All Other ($)</th><th>Total ($)<sup>(3)</sup></th></tr>
        <tr><td>Jen-Hsun Huang</td><td>2026</td><td>1,497,627</td><td>24,800,511</td><td>6,000,000</td><td>4,045,691<sup>(4)</sup></td><td>36,343,830</td></tr>
        <tr><td>President and CEO</td><td>2025</td><td>1,486,199</td><td>38,811,306</td><td>6,000,000</td><td>3,568,746</td><td>49,866,251</td></tr>
        <tr><td></td><td>2024</td><td>996,514</td><td>26,676,415</td><td>4,000,000</td><td>2,494,973</td><td>34,167,902</td></tr>
        <tr><td>Colette M. Kress</td><td>2026</td><td>898,577</td><td>12,825,872</td><td>600,000</td><td>16,402<sup>(5)</sup></td><td>14,340,850</td></tr>
        <tr><td>EVP and CFO</td><td>2025</td><td>893,739</td><td>19,849,891</td><td>600,000</td><td>18,902</td><td>21,362,532</td></tr>
        </table></body></html>"""
        res = table_parser.extract_sct_ceo_comp(html_doc)
        self.assertTrue(res["available"])
        self.assertEqual(res["ceo_name"], "Jen-Hsun Huang")
        self.assertEqual(res["latest_year"], 2026)
        self.assertAlmostEqual(res["latest_total_usd"], 36_343_830.0)
        self.assertAlmostEqual(res["prior_total_usd"], 49_866_251.0)
        self.assertAlmostEqual(res["yoy_total_change_pct"], (36_343_830.0 - 49_866_251.0) / 49_866_251.0)
        self.assertAlmostEqual(res["equity_pay_share_pct"], 24_800_511.0 / 36_343_830.0)

    def test_skips_one_year_cda_and_strips_extra_css_footnote_cell(self) -> None:
        html_doc = """<html><body>
        <table>
        <tr><td>Incentive Compensation</td></tr>
        <tr><td>Name and principal position</td><td>Salary</td><td>Cash</td><td>RSUs</td><td>PSUs</td><td>Total</td></tr>
        <tr><td>James Dimon Chairman and CEO</td><td>1,500,000</td><td>5,000,000</td><td>—</td><td>36,500,000</td><td>43,000,000</td></tr>
        </table>
        <table>
        <tr><td>Name and principal position</td><td>Year</td><td>Salary ($)</td><td>Bonus ($)</td><td>Stock awards ($)</td><td>Change in pension ($)</td><td>All other ($)</td><td>Total ($)</td></tr>
        <tr><td>James Dimon Chairman and CEO</td><td>2025</td><td>1,500,000</td><td>5,000,000</td><td>32,500,000</td><td>44,872</td><td>1,587,852</td><td>6</td><td>40,632,724</td></tr>
        <tr><td></td><td>2024</td><td>1,500,000</td><td>5,000,000</td><td>29,500,000</td><td>50,826</td><td>1,632,636</td><td>37,683,462</td></tr>
        <tr><td>Mary Callahan Erdoes CEO, AWM</td><td>2025</td><td>1,000,000</td><td>12,000,000</td><td>16,500,000</td><td>28,934</td><td>—</td><td>29,528,934</td></tr>
        </table></body></html>"""
        res = table_parser.extract_sct_ceo_comp(html_doc)
        self.assertTrue(res["available"])
        self.assertEqual(res["ceo_name"], "James Dimon")
        self.assertAlmostEqual(res["latest_total_usd"], 40_632_724.0)
        self.assertAlmostEqual(res["prior_total_usd"], 37_683_462.0)

    def test_pay_for_non_performance_divergence_wired_to_proxy_audit(self) -> None:
        html_doc = """<html><body><table>
        <tr><th>Name and Principal Position</th><th>Year</th><th>Salary ($)</th><th>Stock Awards ($)</th><th>Total ($)</th></tr>
        <tr><td>Jane Roe<br>Chief Executive Officer</td><td>2026</td><td>1,200,000</td><td>16,800,000</td><td>18,000,000</td></tr>
        <tr><td></td><td>2025</td><td>1,100,000</td><td>8,900,000</td><td>10,000,000</td></tr>
        </table></body></html>"""
        annual = [
            {"fiscal_year": 2025, "revenue": 2_000_000_000.0, "net_income": 200_000_000.0},
            {"fiscal_year": 2026, "revenue": 1_850_000_000.0, "net_income": 120_000_000.0},
        ]
        pxy = proxy_audit.analyze_proxy_statement(html_doc, {"filing_date": "2026-04-15"}, annual_records=annual)
        self.assertTrue(pxy["sct_ceo_comp"]["available"])
        self.assertTrue(pxy["sct_ceo_comp"]["pay_performance_divergence_flag"])
        self.assertTrue(any("Pay-for-Non-Performance Divergence" in f for f in pxy["governance_risk_flags"]))


class TestAsc280SegmentTableParser(unittest.TestCase):
    def test_row_per_segment_stops_before_operating_income(self) -> None:
        html_doc = """<html><body>
        <p>Reportable Segments ($ in millions)</p>
        <table>
        <tr><th></th><th>Jan 25, 2026</th><th>Jan 26, 2025</th><th>$ Change</th><th>% Change</th></tr>
        <tr><td>Compute &amp; Networking</td><td>193,479</td><td>116,193</td><td>77,286</td><td>67%</td></tr>
        <tr><td>Graphics</td><td>22,459</td><td>14,304</td><td>8,155</td><td>57%</td></tr>
        <tr><td>Total</td><td>215,938</td><td>130,497</td><td>85,441</td><td>65%</td></tr>
        <tr><td>Operating income</td><td>130,141</td><td>82,875</td><td>47,266</td><td>57%</td></tr>
        </table></body></html>"""
        res = table_parser.extract_segment_table(html_doc, consolidated_revenue=215_938_000_000.0)
        self.assertTrue(res["available"])
        self.assertAlmostEqual(res["reconciliation_ratio"], 1.0, places=4)
        self.assertEqual(len(res["segments"]), 2)
        self.assertEqual(res["segments"][0]["name"], "Compute & Networking")
        self.assertTrue(res["segment_concentration_flag"])
        self.assertFalse(res["hidden_segment_erosion_flag"])

    def test_section_header_layout_flags_hidden_segment_erosion(self) -> None:
        html_doc = """<html><body>
        <p>The following table presents revenues and gross profit by reportable segment (in millions):</p>
        <table>
        <tr><th>Year Ended December 31,</th><th>2025</th><th>2024</th><th>2023</th></tr>
        <tr><td>Automotive segment</td></tr>
        <tr><td>Revenues</td><td>82,056</td><td>87,604</td><td>90,738</td></tr>
        <tr><td>Cost of revenues</td><td>68,764</td><td>72,794</td><td>74,219</td></tr>
        <tr><td>Gross profit</td><td>13,292</td><td>14,810</td><td>16,519</td></tr>
        <tr><td>Energy generation and storage segment</td></tr>
        <tr><td>Revenues</td><td>12,771</td><td>10,086</td><td>6,035</td></tr>
        <tr><td>Gross profit</td><td>3,802</td><td>2,640</td><td>1,141</td></tr>
        </table>
        <p>Disaggregation of revenue by reportable segment and geography (in millions):</p>
        <table>
        <tr><th>Year Ended December 31,</th><th>2025</th><th>2024</th><th>2023</th></tr>
        <tr><td>United States</td><td>47,627</td><td>47,725</td><td>45,235</td></tr>
        <tr><td>China</td><td>20,962</td><td>20,944</td><td>21,745</td></tr>
        <tr><td>Other international</td><td>26,238</td><td>29,021</td><td>29,793</td></tr>
        </table></body></html>"""
        res = table_parser.extract_segment_table(html_doc, consolidated_revenue=94_827_000_000.0)
        self.assertTrue(res["available"])
        self.assertEqual(res["table_kind"], "REPORTABLE_SEGMENTS")
        self.assertTrue(res["hidden_segment_erosion_flag"])
        self.assertAlmostEqual(res["segments"][0]["yoy_growth"], (82056 - 87604) / 87604, places=4)
        self.assertTrue(any("Hidden Segment Erosion" in f for f in res["segment_flags"]))

    def test_warranty_schedule_not_misclassified_as_segments(self) -> None:
        html_doc = """<html><body>
        <p>Accrued warranty activity related to automotive segment (in millions):</p>
        <table>
        <tr><th>Year Ended Dec 31,</th><th>2025</th><th>2024</th></tr>
        <tr><td>Beginning balance</td><td>6,716</td><td>5,152</td></tr>
        <tr><td>Warranty costs incurred</td><td>(1,723)</td><td>(1,453)</td></tr>
        </table></body></html>"""
        res = table_parser.extract_segment_table(html_doc, consolidated_revenue=94_827_000_000.0)
        self.assertFalse(res["available"])


class TestEx21Ex81AndConcentrationPrecision(unittest.TestCase):
    def test_ex21_additional_real_names_and_20f_exhibit_8_1(self) -> None:
        for fname in ("pfe-exh21x12312025x10k.htm", "exhibit21132426.htm", "exhibit21110kq42025.htm"):
            idx = [{"name": "ex210.htm", "size": "9000"}, {"name": fname, "size": "22000"}]
            with mock.patch.object(edgar_client, "fetch_filing_index", return_value=idx), mock.patch.object(
                edgar_client, "fetch_filing_text", return_value="<p>Sub One LLC (Delaware)</p>"
            ):
                res = edgar_client.fetch_exhibit_21(123, {"form": "10-K", "accession": "0001-26-1", "primary_document": "m.htm"}, use_cache=False)
            self.assertIsNotNone(res, f"Failed for {fname}")
            self.assertEqual(res["exhibit_type"], "EX-21")

        # 20-F accepts Exhibit 8.1 while 10-K ignores Exhibit 8.1 and 20-F ignores Exhibit 8.2
        idx_20f = [{"name": "baba-ex8_2.htm", "size": "9000"}, {"name": "baba-ex8_1.htm", "size": "28000"}]
        with mock.patch.object(edgar_client, "fetch_filing_index", return_value=idx_20f), mock.patch.object(
            edgar_client, "fetch_filing_text", return_value="<tr><td>Taobao (China) Ltd</td><td>PRC</td></tr>"
        ):
            res_20f = edgar_client.fetch_exhibit_21(456, {"form": "20-F", "accession": "0002-26-1", "primary_document": "baba.htm"}, use_cache=False)
            res_10k = edgar_client.fetch_exhibit_21(456, {"form": "10-K", "accession": "0002-26-1", "primary_document": "baba.htm"}, use_cache=False)
        self.assertIsNotNone(res_20f)
        self.assertEqual(res_20f["exhibit_type"], "EX-8.1")
        self.assertEqual(res_20f["filename"], "baba-ex8_1.htm")
        self.assertIsNone(res_10k)

    def test_ex21_table_row_joining_and_header_filtering(self) -> None:
        html_ex = """<html><body><table>
        <tr><td>EX-21.1</td><td>Document</td></tr>
        <tr><th>Subsidiary name</th><th>Jurisdiction of incorporation</th></tr>
        <tr><td>CB Payments, Ltd</td><td>United Kingdom</td></tr>
        <tr><td>Coinbase Bermuda Ltd.</td><td>Bermuda</td><td>100%</td></tr>
        </table></body></html>"""
        parsed = filing_diff.parse_exhibit_21_subsidiaries(html_ex)
        self.assertTrue(parsed["available"])
        self.assertEqual(parsed["total_count"], 2)
        self.assertEqual(parsed["offshore_count"], 1)

    def test_concentration_filters_customer_support_negation_and_rival_region(self) -> None:
        txt = (
            "Customer support increased 79% and represented 25% of net revenue in 2025. "
            "No individual customer accounted for 10% or more of net accounts receivable or revenue. "
            "In 2025, 41% of our total revenues were derived from international operations, "
            "including 21% from Europe and 12% from China, Japan and the rest of the Asia Pacific region. "
            "China was our largest market outside the U.S. in 2025 (representing 5% of total revenues)."
        )
        conc = filing_diff.analyze_concentration_exposure(txt)
        self.assertIsNone(conc["max_single_customer_pct"])
        self.assertFalse(conc["single_customer_risk_flag"])
        self.assertAlmostEqual(conc["china_max_pct"], 12.0)
        self.assertFalse(conc["china_exposure_flag"])


class TestMarkdownSafetyAndBlindRedaction(unittest.TestCase):
    def test_null_multiples_no_nax_glitches_and_blind_sct_ceo_redacted(self) -> None:
        core = {
            "as_of_date": None,
            "metadata": {"ticker": "LOSS", "name": "Loss Corp.", "cik10": "0000999888", "cik_int": 999888, "sic": "7372", "sic_description": "PREPACKAGED SOFTWARE", "fiscal_year_end": "1231", "is_financial_sector": False},
            "quote": {"price": 12.50, "fifty_two_week_low": 8.0, "fifty_two_week_high": 20.0, "pct_from_52w_high": -0.375, "six_month_vol": 0.42, "annualized_vol": 0.60, "adtv_20d_usd": 35_000_000.0},
            "currencies": ["USD"],
            "reformulated": [{
                "fiscal_year": 2025, "period_end": "2025-12-31", "revenue": 500_000_000.0, "oi": -20_000_000.0,
                "net_income": -25_000_000.0, "unusual_items_gap": 0.0, "cse": 100_000_000.0, "nfo": -30_000_000.0,
                "noa": 70_000_000.0, "reoi": -25_600_000.0, "rnoa": None, "roce": None, "opm": -0.04, "ato": None,
                "ollev": None, "fcf_cash": -15_000_000.0, "fcf_after_sbc": -45_000_000.0, "sbc": 30_000_000.0,
                "sbc_pct_rev": 0.06, "sbc_pct_ocf": None, "noa_regime": "POSITIVE", "noa_float_class": "POSITIVE_NOA",
                "fcf_regime": "LOW_RETURN_OR_OPERATING_CASH_BURN", "identity_bs_error": 0.0, "identity_is_error": 0.0,
            }],
            "valuation": {
                "available": True, "price": 12.50, "market_cap": 625_000_000.0, "shares_outstanding": 50_000_000.0,
                "shares_source": "dei", "enterprise_p_noa": 595_000_000.0, "quadrant": "Low E/P, High P/B",
                "p_b": 6.25, "b_p": 0.16, "p_e": None, "e_p": -0.04, "e1_source": "FY2025", "e1": -25_000_000.0,
                "enterprise_p_b": 8.5, "enterprise_p_e": None, "v_no_growth": -277_777_777.0,
                "v_no_growth_per_share": None, "v_no_growth_unlevered_per_share": None, "v_risky_growth_per_share": None,
                "speculation_weight_pct": 1.44, "speculation_weight_unlevered_pct": 1.40, "g_implied": None,
                "no_growth_return_r0": -0.04, "required_return_eq": 0.09, "gdp_growth_anchor": 0.04,
                "risk_free_rate": 0.043, "slope_equity_1_minus_bp": 0.84, "r_curve": [], "aeg_analysis": {"available": False},
            },
            "intangible_capital": {"available": True, "knowledge_capital": 4e7, "organization_capital": 2e7, "total_intangible_capital": 6e7, "b_int": 1.6e8, "b_int_per_share": None, "p_b_int": None, "intangible_share_of_adj_book": 0.375, "rnoa_int": None, "gaap_book_distortion_flag": False},
            "forensic": {"available": False, "reason": "Excluded"},
            "quant_diagnostics": {"available": False},
            "sec_events": {"high_risk_events": [], "shelf_offerings_count_3y": 0, "comment_letters_3y": []},
            "restatement_diffs": [],
            "debt_maturity_wall": {"available": False},
            "quarterly_trajectory": {"available": False},
        }
        payload = {
            "mode": "both",
            "core": core,
            "pro": {
                "reserve_and_sustainability": {"available": False},
                "scenario_lattice": {"available": False},
                "sector_specialization": {"available": False},
                "real_options": {"available": False},
                "dechow_f_score": {"available": False, "reason": "N/A"},
                "benford_analysis": {"available": False},
                "modern_earnings_management": {"available": False},
                "filing_10k_audit": {"annual_filing_audit": {"available": False}},
                "segment_disaggregation": {"available": True, "table_kind": "PRODUCT_DISAGGREGATION", "latest_year": 2025, "prior_year": 2024, "segments": [{"name": "Cloud", "latest_rev": 3.5e8, "prior_rev": 3.0e8, "yoy_growth": 0.1667, "rev_share_pct": 0.70}], "hidden_segment_erosion_flag": False, "segment_flags": []},
                "proxy_audit": {"available": True, "filing_date": "2025-04-01", "pledging_status": "PROHIBITED_OR_NONE", "share_pledging_flag": False, "dual_class_flag": False, "staggered_board_flag": False, "tax_gross_up_flag": False, "say_on_pay_approval_pct": None, "ceo_pay_ratio": None, "nongaap_bonus_metrics": [], "proxy_rpt_flag": False, "sct_ceo_comp": {"available": True, "ceo_name": "Nikesh Arora", "latest_year": 2025, "latest_total_usd": 20_000_000.0, "yoy_total_change_pct": 0.12, "equity_pay_share_pct": 0.85, "pay_performance_divergence_flag": False}, "governance_risk_flags": []},
                "form4_insiders": {"skipped": True},
                "alt_data": {},
                "peer_benchmark": {"available": False, "reason": "Skipped"},
                "short_risk_playbook": {"crowd_mob_regime": "PLAY_SMALL_SIZED", "four_necessities": {"1_fundamentals_or_multiple": ["a"], "2_reasons_longs_sell": ["b"], "3_borrow_and_squeeze_guardrails": ["c"], "4_catalysts_6_to_12m": ["d"]}, "short_pitch_evaluator": {"composite_average": 2.5, "narrative_behavioral": {"score": 3, "note": "n"}, "accounting": {"score": 2, "note": "n"}, "diligence_readiness": {"score": 2, "note": "n"}, "variant_edge": {"score": 2, "note": "n"}, "risk_mitigation": {"score": 3, "note": "n"}}, "volatility_sizing": {"available": False}, "zero_mnpi_var_playbook": ["check 10-K"]},
            },
        }
        md_val = value_engine.format_markdown_report(core)
        md_xray = xray_engine.format_xray_markdown(payload)
        for doc in (md_val, md_xray):
            bad = re.findall(r"(?:N/Ax|N/A/sh|\$N/A|\bN/Ad\b)", doc)
            self.assertEqual(bad, [], f"Found formatting glitch: {bad}")

        dossier, rmap = interrogation.build_interrogation_dossier_with_map(payload, None, None, blind_mode=True)
        self.assertNotIn("Nikesh Arora", dossier)
        self.assertNotIn("Loss Corp", dossier)
        self.assertIn("ASC 280 Segment Disaggregation", dossier)
        self.assertIn("CEO SCT", dossier)
        restored = interrogation.unmask_blind_text(dossier, rmap, include_legend=False)
        self.assertIn("Nikesh Arora", restored)


class TestPitValidatorHarness(unittest.TestCase):
    def test_pit_calibration_forward_return_and_leak_detection(self) -> None:
        fake_chart = {
            "chart": {
                "result": [
                    {
                        "timestamp": [1714435200, 1746057600],  # 2024-04-30 -> 2025-05-01
                        "indicators": {
                            "quote": [{"close": [100.0, 130.0]}],
                            "adjclose": [{"adjclose": [98.0, 127.4]}],
                        },
                    }
                ]
            }
        }
        with mock.patch.object(pit_validator, "_http_get_json", return_value=fake_chart):
            fwd = pit_validator.fetch_realized_forward_return("NVDA", "2024-05-01", horizon_days=365, use_cache=False)
        self.assertTrue(fwd["available"])
        self.assertAlmostEqual(fwd["forward_return_pct"], 0.30, places=4)

        clean_payload = {
            "core": {
                "metadata": {"ticker": "NVDA", "sic_description": "SEMIS"},
                "valuation": {"available": True, "price": 85.0, "p_e": 42.0, "g_implied": 0.06, "speculation_weight_pct": 0.72},
                "reformulated": [{"period_end": "2024-01-28", "identity_bs_error": 0.0, "identity_is_error": 0.0}],
                "quant_diagnostics": {"piotroski_f_score": {"score": 8}},
                "forensic": {"available": True, "beneish": {"m_score": -1.4}},
                "quarterly_trajectory": {"available": True, "quarters": [{"period_end": "2024-01-28"}]},
                "sec_events": {"high_risk_events": [{"date": "2024-03-01", "code": "8-K 5.02"}]},
            },
            "pro": {
                "dechow_f_score": {"available": True, "f_score": 1.1},
                "modern_earnings_management": {"available": True, "active_modern_flags": ["flag1"]},
            },
        }
        with mock.patch.object(pit_validator, "run_xray_analysis", return_value=clean_payload), mock.patch.object(
            pit_validator, "_http_get_json", return_value=fake_chart
        ):
            cal = pit_validator.run_pit_calibration([("NVDA", "2024-05-01", "AI_Test")], use_cache=False)
        self.assertTrue(cal["all_zero_lookahead_ok"])
        md = pit_validator.format_pit_markdown(cal)
        self.assertIn("NVDA", md)
        self.assertIn("+30.0%", md)
        self.assertIn("PASS", md)

        # Verify leak detection triggers False when a future SEC event slips in
        leaky_payload = dict(clean_payload)
        leaky_payload["core"] = dict(clean_payload["core"], sec_events={"high_risk_events": [{"date": "2025-01-15", "code": "8-K 4.02"}]})
        ok, errs = pit_validator._check_zero_lookahead_invariants(leaky_payload, "2024-05-01")
        self.assertFalse(ok)
        self.assertTrue(any("Future SEC event" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
