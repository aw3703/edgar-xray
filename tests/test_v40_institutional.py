"""Offline unit tests for edgar-xray v4.0 (R1 multi-class shares, FilingSummary R-files, SEC FTD/RegSHO, 6-K guidance, consensus/borrow, 20-stock PIT calibration)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import alt_data  # noqa: E402
import edgar_client  # noqa: E402
import filing_diff  # noqa: E402
import interrogation  # noqa: E402
import pit_validator  # noqa: E402
import table_parser  # noqa: E402
import value_engine  # noqa: E402
import xray_engine  # noqa: E402


class TestR1MulticlassAndHostFailover(unittest.TestCase):
    def test_brk_googl_cvna_r1_multiclass_share_recovery(self) -> None:
        # 1. Berkshire Hathaway (1 Class A = 1,500 Class B)
        brk_r1 = """<html><body><table>
        <tr><th>Document and Entity Information - shares</th><th>9 Months Ended</th></tr>
        <tr><td>Common Class A [Member]</td><td></td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td></td><td>480,476</td></tr>
        <tr><td>Common Class B [Member]</td><td></td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td></td><td>1,403,805,594</td></tr>
        <tr><td>- Definition Indicate number of shares outstanding...</td></tr>
        </table></body></html>"""
        res_b = edgar_client.parse_r1_multiclass_shares(brk_r1, ticker="BRK-B", cik10="0001067983", form="10-Q", filed_date="2026-11-09")
        self.assertIsNotNone(res_b)
        self.assertTrue(res_b["multiclass_recovered"])
        self.assertAlmostEqual(res_b["val"], 480_476 * 1500.0 + 1_403_805_594.0, places=2)
        self.assertIn("1,500 Class B", res_b["parity_note"])

        res_a = edgar_client.parse_r1_multiclass_shares(brk_r1, ticker="BRK-A", cik10="0001067983", form="10-Q")
        self.assertAlmostEqual(res_a["val"], 480_476.0 + (1_403_805_594.0 / 1500.0), places=2)

        # 2. Alphabet (shares in Millions across Class A, Class C, Class B; ignoring Preferred)
        googl_r1 = """<html><body><table>
        <tr><th>COVER PAGE - shares shares in Millions</th><th>9 Months Ended</th></tr>
        <tr><td>Class A Common Stock</td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td>5,888</td></tr>
        <tr><td>Class C share repurchases</td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td>5,579</td></tr>
        <tr><td>Depositary Shares Series A Preferred Stock</td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td>999</td></tr>
        <tr><td>Class B Common Stock</td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td>827</td></tr>
        </table></body></html>"""
        res_g = edgar_client.parse_r1_multiclass_shares(googl_r1, ticker="GOOGL", cik10="0001652044", form="10-Q")
        self.assertEqual(len(res_g["classes"]), 3)
        self.assertAlmostEqual(res_g["val"], 12_294_000_000.0, places=1)

        # 3. CVNA Class A + Class B unscaled
        cvna_r1 = """<html><body><table>
        <tr><th>Cover Page - shares</th><th>9 Months Ended</th></tr>
        <tr><td>Class A Common Stock</td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td>722,713,745</td></tr>
        <tr><td>Class B Common Stock</td><td></td></tr>
        <tr><td>Entity Common Stock, Shares Outstanding</td><td>380,547,355</td></tr>
        </table></body></html>"""
        res_c = edgar_client.parse_r1_multiclass_shares(cvna_r1, ticker="CVNA", form="10-Q")
        self.assertAlmostEqual(res_c["val"], 1_103_261_100.0, places=1)

    def test_yahoo_query1_to_query2_failover(self) -> None:
        fake_chart = {
            "chart": {
                "result": [
                    {
                        "meta": {"symbol": "NVDA", "regularMarketPrice": 180.0, "fiftyTwoWeekHigh": 200.0, "fiftyTwoWeekLow": 100.0},
                        "timestamp": [1766000000, 1766100000],
                        "indicators": {"quote": [{"close": [175.0, 180.0], "volume": [10_000_000, 12_000_000]}]},
                    }
                ]
            }
        }
        with mock.patch.object(
            edgar_client,
            "_http_get_json",
            side_effect=[urllib.error.URLError("query1 blocked"), fake_chart],
        ) as m_get:
            q = edgar_client.fetch_market_quote("NVDA", use_cache=False)
        self.assertAlmostEqual(q["price"], 180.0)
        self.assertEqual(m_get.call_count, 2)
        self.assertIn("query1.finance.yahoo.com", m_get.call_args_list[0].args[0])
        self.assertIn("query2.finance.yahoo.com", m_get.call_args_list[1].args[0])


class TestFilingSummaryRfileSegmentsAndSixKGuidance(unittest.TestCase):
    def test_filing_summary_discovery_and_rfile_parser_variants(self) -> None:
        fs_xml = """<FilingSummary><MyReports>
        <Report><ShortName>Segment and Geographical Information (Narrative)</ShortName><HtmlFileName>R89.htm</HtmlFileName></Report>
        <Report><ShortName>Revenue - Breakdown by segment (Details)</ShortName><HtmlFileName>R76.htm</HtmlFileName></Report>
        </MyReports></FilingSummary>"""
        with mock.patch.object(
            edgar_client,
            "fetch_filing_text",
            side_effect=[fs_xml, "<html><body><table><tr><th>Test ($ in Millions)</th><th>12 Months Ended</th></tr></table></body></html>"],
        ):
            rpts = edgar_client.fetch_filing_summary_segment_reports(1577552, {"accession": "0001-26-1"}, use_cache=False)
        self.assertEqual(len(rpts), 1)
        self.assertEqual(rpts[0]["html_file"], "R76.htm")

        # Variant A: BABA dual-currency 20-F R123.htm (CNY + USD in top consolidated row, CNY in segment rows)
        baba_r123 = """<html><body><table>
        <tr><th>Segment information - Schedule of segment reporting (Details) ¥ in Millions, $ in Millions</th><th>12 Months Ended</th></tr>
        <tr><th>Mar. 31, 2026 CNY (¥)</th><th>Mar. 31, 2026 USD ($)</th><th>Mar. 31, 2025 CNY (¥)</th></tr>
        <tr><td>Segment Reporting Information [Line Items]</td><td></td><td></td><td></td></tr>
        <tr><td>Revenues</td><td>¥ 1,000,000</td><td>$ 150,000</td><td>¥ 900,000</td></tr>
        <tr><td>Total segments | Alibaba China E-commerce Group</td><td></td><td></td><td></td></tr>
        <tr><td>Revenues</td><td>600,000</td><td></td><td>650,000</td></tr>
        <tr><td>Total segments | Alibaba Cloud Intelligence</td><td></td><td></td><td></td></tr>
        <tr><td>Revenues</td><td>250,000</td><td></td><td>160,000</td></tr>
        <tr><td>Total segments | International Commerce</td><td></td><td></td><td></td></tr>
        <tr><td>Revenues</td><td>150,000</td><td></td><td>90,000</td></tr>
        </table></body></html>"""
        res_baba = table_parser.parse_sec_rfile_segment_table(
            baba_r123, short_name="Segment information (Details)", consolidated_revenue=150_000_000_000.0
        )
        self.assertTrue(res_baba["available"])
        self.assertEqual(res_baba["table_kind"], "REPORTABLE_SEGMENTS")
        self.assertAlmostEqual(res_baba["reconciliation_ratio"], 1.0, places=3)
        self.assertTrue(res_baba["hidden_segment_erosion_flag"])
        self.assertEqual(res_baba["segments"][0]["name"], "Alibaba China E-commerce Group")
        self.assertAlmostEqual(res_baba["segments"][0]["latest_rev"], 90_000_000_000.0, delta=1e7)

        # Variant B: LLY R48.htm Product | U.S. + Product | Outside U.S. aggregation
        lly_r48 = """<html><body><table>
        <tr><th>Revenue - Disaggregation of Revenue by Product (Details) - USD ($) $ in Millions</th><th>12 Months Ended</th></tr>
        <tr><th>Dec. 31, 2025</th><th>Dec. 31, 2024</th></tr>
        <tr><td>Revenue</td><td>$ 65,000</td><td>$ 45,000</td></tr>
        <tr><td>U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>43,000</td><td>30,000</td></tr>
        <tr><td>Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>22,000</td><td>15,000</td></tr>
        <tr><td>Cardiometabolic Health | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>34,000</td><td>22,000</td></tr>
        <tr><td>Cardiometabolic Health | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>14,000</td><td>9,000</td></tr>
        <tr><td>Oncology | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>9,000</td><td>8,000</td></tr>
        <tr><td>Oncology | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>8,000</td><td>6,000</td></tr>
        </table></body></html>"""
        res_lly = table_parser.parse_sec_rfile_segment_table(
            lly_r48, short_name="Disaggregation of Revenue by Product (Details)", consolidated_revenue=65_000_000_000.0
        )
        self.assertTrue(res_lly["available"])
        self.assertEqual(res_lly["table_kind"], "PRODUCT_DISAGGREGATION")
        self.assertAlmostEqual(res_lly["reconciliation_ratio"], 1.0, places=3)
        self.assertEqual(res_lly["segments"][0]["name"], "Cardiometabolic Health")
        self.assertAlmostEqual(res_lly["segments"][0]["latest_rev"], 48_000_000_000.0, delta=1e6)

        # Variant C: LLY R48.htm with hierarchical therapeutic subtotal + leaf drug rows + mixed bare/geo row
        lly_r48_hier = """<html><body><table>
        <tr><th>Revenue - Disaggregation of Revenue by Product (Details) - USD ($) $ in Millions</th><th>12 Months Ended</th></tr>
        <tr><th>Dec. 31, 2025</th><th>Dec. 31, 2024</th></tr>
        <tr><td>Revenue</td><td>$ 65,000</td><td>$ 45,000</td></tr>
        <tr><td>Cardiometabolic Health | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>34,000</td><td>22,000</td></tr>
        <tr><td>Cardiometabolic Health | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>14,000</td><td>9,000</td></tr>
        <tr><td>Mounjaro | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>15,000</td><td>8,000</td></tr>
        <tr><td>Mounjaro | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>8,000</td><td>4,000</td></tr>
        <tr><td>Jardiance</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>3,500</td><td>3,000</td></tr>
        <tr><td>Jardiance | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>1,600</td><td>1,500</td></tr>
        <tr><td>Jardiance | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>1,900</td><td>1,500</td></tr>
        <tr><td>Zepbound | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>19,500</td><td>14,000</td></tr>
        <tr><td>Zepbound | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>2,000</td><td>2,000</td></tr>
        <tr><td>Oncology | U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>9,000</td><td>8,000</td></tr>
        <tr><td>Oncology | Outside U.S.</td><td></td><td></td></tr>
        <tr><td>Revenue</td><td>8,000</td><td>6,000</td></tr>
        </table></body></html>"""
        res_lly_hier = table_parser.parse_sec_rfile_segment_table(
            lly_r48_hier, short_name="Disaggregation of Revenue by Product (Details)", consolidated_revenue=65_000_000_000.0
        )
        self.assertTrue(res_lly_hier["available"])
        self.assertAlmostEqual(res_lly_hier["reconciliation_ratio"], 1.0, places=3)
        seg_names = [s["name"] for s in res_lly_hier["segments"]]
        self.assertNotIn("Cardiometabolic Health", seg_names)
        self.assertIn("Mounjaro", seg_names)
        self.assertIn("Jardiance", seg_names)
        self.assertEqual(res_lly_hier["segments"][0]["name"], "Mounjaro")
        self.assertAlmostEqual(res_lly_hier["segments"][0]["latest_rev"], 23_000_000_000.0, delta=1e6)

    def test_foreign_6k_and_directional_guidance_signals(self) -> None:
        exhibits = [
            {
                "filename": "baba_6k_ex99_1.htm",
                "filing_date": "2026-11-19",
                "accession": "0001-26-999",
                "raw_html": (
                    "<p>For the quarter ended September 30, 2026, revenue grew 14%. "
                    "Management is lowering full-year revenue guidance to $140 billion to $144 billion "
                    "and expects GAAP gross margin of 38.5%. Non-GAAP EBITA excludes share-based compensation.</p>"
                ),
            }
        ]
        comm = filing_diff.analyze_management_commentary(
            exhibits,
            None,
            {"reformulated": [{"revenue": 148e9, "net_income": 15e9, "fcf_cash": 35e9, "sbc": 4e9}]},
        )
        self.assertTrue(comm["available"])
        self.assertEqual(comm["guidance_signals"]["direction"], "LOWERED_OR_WITHDRAWN")
        self.assertTrue(any("140 billion" in s for s in comm["guidance_signals"]["revenue_guidance_snippets"]))
        self.assertTrue(any("38.5%" in s for s in comm["guidance_signals"]["margin_or_eps_snippets"]))
        self.assertTrue(any("Forward Guidance Cut" in rc for rc in comm["reality_cross_checks"]))


class TestSecFtdConsensusAndShortBorrow(unittest.TestCase):
    def test_sec_ftd_zip_and_regsho_wire_into_short_playbook(self) -> None:
        buf = io.BytesIO()
        ftd_rows = ["SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE"]
        for d in ("20261102", "20261103", "20261104", "20261105", "20261106"):
            ftd_rows.append(f"{d}|36467W109|GME|250000|GAMESTOP CORP|28.00")
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("cnsfails202611a.txt", "\n".join(ftd_rows))
        zbytes = buf.getvalue()

        idx_html = '<a href="/files/data/fails-deliver-data/cnsfails202611a.zip">First Half Nov 2026</a>'
        reg_txt = "Symbol|Security Name|Market Category|Reg SHO Threshold Flag|Rule 3210|Filler\nGME|GAMESTOP CORP|N|Y|N|\n"

        with mock.patch.object(
            alt_data,
            "_http_get_bytes",
            side_effect=[idx_html.encode("utf-8"), zbytes, reg_txt.encode("utf-8")],
        ):
            ftd_res = alt_data.fetch_sec_ftd_and_regsho("GME", adtv_20d_usd=80_000_000.0, use_cache=False)

        self.assertTrue(ftd_res["available"])
        self.assertEqual(ftd_res["ftd_days_count"], 5)
        self.assertEqual(ftd_res["max_consecutive_ftd_days"], 5)
        self.assertTrue(ftd_res["reg_sho_threshold_flag"])
        self.assertTrue(ftd_res["flag"])
        self.assertAlmostEqual(ftd_res["peak_ftd_usd"], 7_000_000.0, places=2)

        # Wire FTD + Short Interest + Borrow Fee into compute_short_risk_playbook -> elevates to AVOID_OR_OPTIONS_ONLY
        mock_base = {
            "metadata": {"ticker": "GME", "sic_int": 5734},
            "quote": {"six_month_vol": 0.25, "annualized_vol": 0.35, "adtv_20d_usd": 80_000_000.0, "fifty_two_week_low": 20.0, "fifty_two_week_high": 35.0},
            "valuation": {"available": True, "market_cap": 12_000_000_000.0, "speculation_weight_pct": 0.65, "g_implied": 0.06},
            "forensic": {"available": False},
            "sec_events": {"high_risk_events": [], "shelf_offerings_count_3y": 0},
        }
        pb = xray_engine.compute_short_risk_playbook(
            mock_base,
            {"available": False},
            {"available": False},
            {"available": False},
            {},
            {},
            {"available": False},
            alt_data_res={"signals": {"sec_ftd_regsho": ftd_res}, "active_alt_flags": []},
            short_interest_pct=24.0,
            borrow_fee_bps=850.0,
        )
        self.assertEqual(pb["crowd_mob_regime"], "AVOID_OR_OPTIONS_ONLY")
        sbm = pb["short_borrow_metrics"]
        self.assertTrue(sbm["available"])
        self.assertAlmostEqual(sbm["annual_carry_drag"], 0.085, places=4)
        self.assertAlmostEqual(sbm["days_to_cover"], 36.0, places=1)
        self.assertGreaterEqual(len(sbm["flags"]), 3)

    def test_street_consensus_eps_anchor_calculation(self) -> None:
        rec = {
            "fiscal_year": 2025,
            "period_end": "2025-12-31",
            "revenue": 1000.0,
            "net_income": 100.0,
            "interest_expense": 5.0,
            "interest_income": 2.0,
            "pretax_income": 125.0,
            "tax_expense": 25.0,
            "cash": 200.0,
            "financial_assets": 200.0,
            "total_assets": 800.0,
            "total_liabilities": 300.0,
            "st_debt_clean": 0.0,
            "lt_debt_clean": 100.0,
            "total_debt": 100.0,
            "preferred_stock": 0.0,
            "equity": 500.0,
        }
        ref = value_engine.reformulate_statements([rec])[-1]
        val = value_engine.compute_valuation_anchor(
            rec,
            ref,
            {"val": 100.0, "filed": "2026-02-01", "source": "test"},
            price=40.0,
            consensus_eps=2.0,
        )
        sc = val["street_consensus"]
        self.assertTrue(sc["available"])
        self.assertAlmostEqual(sc["consensus_forward_ni"], 200.0, places=2)
        self.assertAlmostEqual(sc["consensus_pe"], 20.0, places=2)
        self.assertAlmostEqual(sc["consensus_vs_audited_ni_pct"], 1.0, places=2)


class TestPitStatisticalCalibration(unittest.TestCase):
    def test_spearman_rank_ic_student_t_quantile_spread_and_cases_file(self) -> None:
        ic_pos = pit_validator.compute_spearman_rank_ic([1, 2, 3, 4, 5, 6], [10, 20, 30, 40, 50, 60])
        self.assertAlmostEqual(ic_pos["rank_ic"], 1.0, places=6)
        self.assertAlmostEqual(ic_pos["p_value"], 0.0, places=6)

        # Verify numerical Student-t CDF p-value at known critical value: df=18, |t|=2.10092 -> p = 0.0500
        self.assertAlmostEqual(pit_validator._student_t_two_sided_pvalue(2.10092, 18), 0.05, places=4)

        mock_rows = [
            {"ticker": "A", "piotroski_f": 8, "realized_fwd_return_pct": 0.40, "adtv_20d_usd": 200e6, "six_month_vol": 0.25},
            {"ticker": "B", "piotroski_f": 7, "realized_fwd_return_pct": 0.30, "adtv_20d_usd": 200e6, "six_month_vol": 0.25},
            {"ticker": "C", "piotroski_f": 5, "realized_fwd_return_pct": 0.10, "adtv_20d_usd": 200e6, "six_month_vol": 0.25},
            {"ticker": "D", "piotroski_f": 4, "realized_fwd_return_pct": 0.05, "adtv_20d_usd": 200e6, "six_month_vol": 0.25},
            {"ticker": "E", "piotroski_f": 2, "realized_fwd_return_pct": -0.15, "adtv_20d_usd": 200e6, "six_month_vol": 0.25},
            {"ticker": "F", "piotroski_f": 1, "realized_fwd_return_pct": -0.25, "adtv_20d_usd": 200e6, "six_month_vol": 0.25},
        ]
        qs = pit_validator.compute_quantile_spread(mock_rows, "piotroski_f", "Piotroski F-Score", higher_is_bullish=True)
        self.assertTrue(qs["available"])
        self.assertAlmostEqual(qs["gross_spread"], 0.55, places=4)
        self.assertLess(qs["net_spread_after_impact"], qs["gross_spread"])
        self.assertAlmostEqual(qs["top_hit_rate_vs_median"], 1.0, places=4)

        with tempfile.TemporaryDirectory() as td:
            csv_p = Path(td) / "cases.csv"
            csv_p.write_text("ticker,as_of_date,label\nNVDA,2024-05-01,AI\nWMT,2024-05-01,Retail\n", encoding="utf-8")
            loaded_csv = pit_validator.load_cases_file(str(csv_p))
            self.assertEqual(loaded_csv, [("NVDA", "2024-05-01", "AI"), ("WMT", "2024-05-01", "Retail")])

            json_p = Path(td) / "cases.json"
            json_p.write_text(json.dumps([{"ticker": "AAPL", "as_of_date": "2024-05-01", "label": "Tech"}]), encoding="utf-8")
            loaded_json = pit_validator.load_cases_file(str(json_p))
            self.assertEqual(loaded_json, [("AAPL", "2024-05-01", "Tech")])

        self.assertEqual(len(pit_validator.INSTITUTIONAL_20_CASES), 20)

    def test_cli_json_shorthand_flag(self) -> None:
        sample_res = {"ticker": "BRK-B", "ok": True}
        with (
            mock.patch.object(value_engine, "analyze_ticker", return_value=sample_res),
            mock.patch.object(sys, "argv", ["value_engine.py", "BRK-B", "--json", "--no-quote"]),
            mock.patch("sys.stdout", new_callable=io.StringIO) as buf1,
        ):
            rc1 = value_engine.main()
        self.assertEqual(rc1, 0)
        self.assertEqual(json.loads(buf1.getvalue()), sample_res)

        sample_xray = {"ticker": "NVDA", "pro": {}}
        with (
            mock.patch.object(xray_engine, "run_xray_analysis", return_value=sample_xray),
            mock.patch.object(sys, "argv", ["xray_engine.py", "NVDA", "--json", "--no-quote"]),
            mock.patch("sys.stdout", new_callable=io.StringIO) as buf2,
        ):
            rc2 = xray_engine.main()
        self.assertEqual(rc2, 0)
        self.assertEqual(json.loads(buf2.getvalue()), sample_xray)

    def test_legal_suffix_stripping_and_redos_resilience(self) -> None:
        self.assertEqual(interrogation._strip_legal_suffixes("ASML Holding N.V."), "ASML")
        self.assertEqual(interrogation._strip_legal_suffixes("Foo Group Inc."), "Foo")
        self.assertEqual(interrogation._strip_legal_suffixes("Bar Holdings Ltd."), "Bar")
        self.assertEqual(interrogation._strip_legal_suffixes("Baz S.A."), "Baz")

        adversarial = "Example" + (". se" * 5000) + "!"
        t0 = time.monotonic()
        stripped = interrogation._strip_legal_suffixes(adversarial)
        elapsed = time.monotonic() - t0
        self.assertEqual(stripped, adversarial)
        self.assertLess(elapsed, 0.2)


if __name__ == "__main__":
    unittest.main()
