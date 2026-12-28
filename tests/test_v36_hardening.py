"""Offline unit tests for edgar-xray v3.6 hardening (split-adjusted PIT, dual-class shares, proxy/Ex21/China/segment fixes)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import edgar_client  # noqa: E402
import filing_diff  # noqa: E402
import proxy_audit  # noqa: E402
import table_parser  # noqa: E402
import value_engine  # noqa: E402


class TestSplitAdjustedPitAndShareGuardrails(unittest.TestCase):
    def test_post_asof_split_unadjusts_historical_price_and_post_filing_split_scales_shares(self) -> None:
        # NVDA as-of 2024-05-01 (pre 10:1 split on 2024-06-10): Yahoo reports split-adjusted $83.04;
        # un-adjusting by 10x restores true nominal $830.40 matching pre-split 2.5B shares ($2.076T MktCap).
        fake_chart = {
            "chart": {
                "result": [
                    {
                        "meta": {"symbol": "NVDA", "currency": "USD"},
                        "timestamp": [1714435200, 1714521600, 1720000000],  # 2024-04-30, 2024-05-01, 2024-07-03 (future)
                        "indicators": {
                            "quote": [
                                {
                                    "close": [82.0, 83.04, 130.0],
                                    "volume": [400_000_000, 420_000_000, 300_000_000],
                                }
                            ]
                        },
                        "events": {
                            "splits": {
                                "1718026200": {
                                    "date": 1718026200,  # 2024-06-10 UTC
                                    "numerator": 10.0,
                                    "denominator": 1.0,
                                    "splitRatio": "10:1",
                                }
                            }
                        },
                    }
                ]
            }
        }
        with mock.patch.object(edgar_client, "_http_get_json", return_value=fake_chart):
            q_pre = edgar_client.fetch_market_quote("NVDA", use_cache=False, as_of_date="2024-05-01")
        self.assertAlmostEqual(q_pre["post_asof_split_factor"], 10.0, places=4)
        self.assertAlmostEqual(q_pre["price"], 830.40, places=2)
        self.assertEqual(q_pre["splits_up_to_cutoff"], [])  # zero future split leakage
        # ADTV is split-invariant: 83.04 * 420M = ~34.88B
        self.assertGreater(q_pre["adtv_20d_usd"], 30_000_000_000.0)

        rec = {
            "fiscal_year": 2024,
            "period_end": "2024-01-28",
            "revenue": 60_922_000_000.0,
            "cogs": 16_621_000_000.0,
            "gross_profit": 44_301_000_000.0,
            "operating_income": 32_972_000_000.0,
            "interest_expense": 257_000_000.0,
            "interest_income": 866_000_000.0,
            "pretax_income": 33_818_000_000.0,
            "tax_expense": 4_058_000_000.0,
            "net_income": 29_760_000_000.0,
            "cash": 25_984_000_000.0,
            "financial_assets": 25_984_000_000.0,
            "lt_investments": 1_500_000_000.0,
            "receivables": 9_999_000_000.0,
            "inventory": 5_282_000_000.0,
            "current_assets": 44_345_000_000.0,
            "ppe_net": 3_914_000_000.0,
            "total_assets": 65_728_000_000.0,
            "current_liabilities": 10_631_000_000.0,
            "total_liabilities": 22_750_000_000.0,
            "st_debt_clean": 1_250_000_000.0,
            "lt_debt_clean": 8_459_000_000.0,
            "total_debt": 9_709_000_000.0,
            "preferred_stock": 0.0,
            "equity": 42_978_000_000.0,
            "retained_earnings": 29_417_000_000.0,
            "shares_diluted": 2_494_000_000.0,
            "shares_basic": 2_469_000_000.0,
        }
        ref = value_engine.reformulate_statements([rec])[-1]
        sh_info = {"val": 2_500_000_000.0, "end": "2024-04-28", "filed": "2024-04-30", "source": "dei:EntityCommonStockSharesOutstanding (10-Q)"}
        val_pre = value_engine.compute_valuation_anchor(
            rec, ref, sh_info, price=q_pre["price"], quote_splits=q_pre["splits_up_to_cutoff"]
        )
        self.assertTrue(val_pre["available"])
        self.assertAlmostEqual(val_pre["market_cap"], 2_076_000_000_000.0, delta=1e8)
        self.assertAlmostEqual(val_pre["p_e"], 69.76, places=1)

        # Now test as-of 2024-06-20 (split occurred on 2024-06-10 AFTER share filing 2024-05-29): shares scale 10x
        sh_may = {"val": 2_500_000_000.0, "end": "2024-05-24", "filed": "2024-05-29", "source": "dei:EntityCommonStockSharesOutstanding (10-Q)"}
        splits_post = [{"date": "2024-06-10", "ratio": 10.0, "split_ratio": "10:1"}]
        val_post = value_engine.compute_valuation_anchor(
            rec, ref, sh_may, price=130.0, quote_splits=splits_post
        )
        self.assertAlmostEqual(val_post["shares_outstanding"], 25_000_000_000.0, delta=1.0)
        self.assertAlmostEqual(val_post["market_cap"], 3_250_000_000_000.0, delta=1e6)

    def test_stale_and_dual_class_share_guardrails_reject_brk_mismatch(self) -> None:
        stale_facts = {
            "dei": {
                "EntityCommonStockSharesOutstanding": {
                    "units": {"shares": [{"form": "10-Q", "end": "2011-04-29", "filed": "2011-05-06", "val": 941481}]}
                }
            }
        }
        sh = edgar_client._latest_any_filing_shares(stale_facts, latest_period_end="2025-12-31")
        self.assertIsNotNone(sh)
        self.assertTrue(sh["stale_shares_rejected"])
        self.assertIsNone(sh["val"])

        rec = {
            "fiscal_year": 2025,
            "period_end": "2025-12-31",
            "revenue": 247_244_000_000.0,
            "net_income": 66_968_000_000.0,
            "interest_expense": 0.0,
            "interest_income": 0.0,
            "pretax_income": 80_000_000_000.0,
            "tax_expense": 13_000_000_000.0,
            "cash": 300_000_000_000.0,
            "financial_assets": 300_000_000_000.0,
            "total_assets": 1_200_000_000_000.0,
            "total_liabilities": 482_581_000_000.0,
            "st_debt_clean": 0.0,
            "lt_debt_clean": 0.0,
            "total_debt": 0.0,
            "preferred_stock": 0.0,
            "equity": 717_419_000_000.0,
        }
        ref = value_engine.reformulate_statements([rec], is_financial_sector=True)[-1]
        val_stale = value_engine.compute_valuation_anchor(rec, ref, sh, price=587.84)
        self.assertFalse(val_stale["available"])
        self.assertIn("Stale/dimensional", val_stale["reason"])

        # Secondary guardrail catches recent single-class share count mismatch (<1% of Book and <0.25x NI)
        bad_recent_sh = {"val": 941_481.0, "end": "2025-12-31", "filed": "2026-02-28", "source": "us-gaap:CommonStockSharesOutstanding (10-K)"}
        val_mismatch = value_engine.compute_valuation_anchor(rec, ref, bad_recent_sh, price=587.84)
        self.assertFalse(val_mismatch["available"])
        self.assertIn("Dual-class or share-class mismatch guardrail", val_mismatch["reason"])


class TestProxyEx21ConcentrationAndTableFixes(unittest.TestCase):
    def test_lly_pledging_negation_and_cvna_multisection_rpt(self) -> None:
        html_proxy = """<html><body>
        <p>Table of Contents: Related Person Transactions ....... 88</p>
        <p>Section 5: Related Person Transactions</p>
        <p>In 2025, we purchased vehicles totaling $145 million under agreements with DriveTime Automotive Group, an entity controlled by our Chairman and controlling stockholder.</p>
        <p>Stock Ownership Table: None of the stock or stock units owned by any of the listed individuals has been pledged as collateral for a loan or other obligation.</p>
        <p>For further details see Form 10-K for 2025, Item 8, Note 6 — Related Party Transactions.</p>
        </body></html>"""
        res = proxy_audit.analyze_proxy_statement(html_proxy, {"filing_date": "2026-03-25"})
        self.assertTrue(res["available"])
        self.assertEqual(res["pledging_status"], "PROHIBITED_OR_NONE")
        self.assertFalse(res["share_pledging_flag"])
        self.assertTrue(res["proxy_rpt_flag"])
        self.assertIn("DriveTime", res["proxy_rpt_snippets"][0])

    def test_delaware_not_counted_as_offshore_and_china_yoy_change_blocked(self) -> None:
        ex21 = """<html><body><table>
        <tr><th>Subsidiary</th><th>Jurisdiction</th></tr>
        <tr><td>Realty Income Texas LLC</td><td>Delaware</td></tr>
        <tr><td>Realty Income Funding Corp</td><td>Delaware</td></tr>
        <tr><td>Realty Income Europe Ltd</td><td>Ireland</td></tr>
        </table></body></html>"""
        parsed = filing_diff.parse_exhibit_21_subsidiaries(ex21)
        self.assertEqual(parsed["total_count"], 3)
        self.assertEqual(parsed["offshore_count"], 1)  # Only Ireland counts; Delaware does not

        txt_aapl = (
            "The following table shows net sales by reportable segment for 2026, 2025 and 2024 (dollars in millions): "
            "2026 Change 2025 Change 2024 Americas $ 198,083 11 % Greater China 82,378 28 % 64,377 (4) % 66,952. "
            "Revenue in Greater China increased 28% in fiscal 2026 due to strong iPhone upgrades."
        )
        conc = filing_diff.analyze_concentration_exposure(txt_aapl)
        self.assertIsNone(conc["china_max_pct"])
        self.assertFalse(conc["china_exposure_flag"])

    def test_co_ceo_name_and_segment_parser_precision(self) -> None:
        self.assertEqual(table_parser._extract_person_name("TED SARANDOSCo-Chief Executive Officer"), "TED SARANDOS")
        self.assertEqual(table_parser._extract_person_name("TED SARANDOS, Co-CEO"), "TED SARANDOS")

        # 1. NFLX single-operating-segment P&L breakdown must be rejected
        nflx_html = """<html><body>
        <p>Information with respect to the Company's single operating segment for the years ended December 31, 2025 and 2024 (in thousands):</p>
        <table>
        <tr><th></th><th>2025</th><th>2024</th></tr>
        <tr><td>Revenues</td><td>45,183,036</td><td>39,000,966</td></tr>
        <tr><td>Technology and development</td><td>3,391,390</td><td>2,925,295</td></tr>
        <tr><td>Sales and marketing</td><td>3,301,306</td><td>2,917,554</td></tr>
        <tr><td>General and administrative</td><td>1,888,408</td><td>1,702,035</td></tr>
        </table></body></html>"""
        self.assertFalse(table_parser.extract_segment_table(nflx_html, consolidated_revenue=45_183_036_000.0)["available"])

        # 2. BRK-B balance sheet Goodwill row must not be treated as a revenue segment
        brk_html = """<html><body>
        <p>Business segment data (in millions):</p>
        <table>
        <tr><th></th><th>2025</th><th>2024</th></tr>
        <tr><td>Goodwill</td><td>83,070</td><td>83,875</td></tr>
        <tr><td>Manufacturing</td><td>26,928</td><td>27,715</td></tr>
        <tr><td>Insurance</td><td>16,557</td><td>16,557</td></tr>
        </table></body></html>"""
        self.assertFalse(table_parser.extract_segment_table(brk_html, consolidated_revenue=247_244_000_000.0)["available"])

        # 3. MSFT product-and-service table preceded earlier by geographic paragraph stays PRODUCT_DISAGGREGATION
        msft_html = """<html><body>
        <p>See Note 19 for information regarding the geographic source of the revenue.</p>
        <p>Revenue, classified by significant product and service offerings, was as follows (in millions):</p>
        <table>
        <tr><th>Year Ended June 30,</th><th>2026</th><th>2025</th></tr>
        <tr><td>Server products and cloud services</td><td>129,425</td><td>98,435</td></tr>
        <tr><td>Microsoft 365 Commercial products and cloud services</td><td>101,997</td><td>87,767</td></tr>
        <tr><td>Gaming / Xbox</td><td>21,790</td><td>23,455</td></tr>
        </table></body></html>"""
        msft_seg = table_parser.extract_segment_table(msft_html)
        self.assertTrue(msft_seg["available"])
        self.assertEqual(msft_seg["table_kind"], "PRODUCT_DISAGGREGATION")

        # 4. AMZN explicitly titled reportable segments table stays REPORTABLE_SEGMENTS
        amzn_html = """<html><body>
        <p>Information on reportable segments is as follows (in millions):</p>
        <table>
        <tr><th>Year Ended December 31,</th><th>2025</th><th>2024</th></tr>
        <tr><td>North America</td><td>426,305</td><td>387,497</td></tr>
        <tr><td>International</td><td>161,894</td><td>142,906</td></tr>
        <tr><td>AWS</td><td>128,725</td><td>107,556</td></tr>
        </table></body></html>"""
        amzn_seg = table_parser.extract_segment_table(amzn_html, consolidated_revenue=716_924_000_000.0)
        self.assertTrue(amzn_seg["available"])
        self.assertEqual(amzn_seg["table_kind"], "REPORTABLE_SEGMENTS")


if __name__ == "__main__":
    unittest.main()
