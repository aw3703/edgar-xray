"""Offline unit tests for edgar-xray v3.0 institutional upgrades (Point-in-Time --as-of, 8Q trajectory, debt wall, DEF 14A proxy audit, CAM/concentration)."""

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
import proxy_audit  # noqa: E402


def _make_q_obs(start: str, end: str, filed: str, val: float, form: str = "10-Q") -> dict:
    return {"start": start, "end": end, "filed": filed, "val": val, "form": form}


def _make_inst_obs(end: str, filed: str, val: float, form: str = "10-Q") -> dict:
    return {"end": end, "filed": filed, "val": val, "form": form}


class TestPointInTimeZeroLookahead(unittest.TestCase):
    def test_filter_facts_and_submissions_as_of(self) -> None:
        raw_facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                _make_q_obs("2023-07-01", "2024-06-30", "2024-07-28", 14900.0, "10-K"),
                                _make_q_obs("2024-07-01", "2025-06-30", "2025-08-15", 22000.0, "10-K"),
                            ]
                        }
                    }
                }
            }
        }
        filt = edgar_client.filter_company_facts_as_of(raw_facts, "2024-08-01")
        vals = filt["facts"]["us-gaap"]["Revenues"]["units"]["USD"]
        self.assertEqual(len(vals), 1)
        self.assertEqual(vals[0]["end"], "2024-06-30")

        raw_subs = {
            "name": "Example Corp",
            "filings": {
                "recent": {
                    "form": ["10-K", "DEF 14A", "10-K", "4"],
                    "filingDate": ["2025-08-15", "2024-04-01", "2024-07-28", "2026-01-05"],
                    "items": ["", "", "", ""],
                    "accessionNumber": ["acc-25", "acc-p24", "acc-24", "acc-f26"],
                    "primaryDocument": ["a25.htm", "p24.htm", "a24.htm", "f4.xml"],
                }
            },
        }
        f_subs = edgar_client.filter_submissions_as_of(raw_subs, "2024-08-01")
        self.assertEqual(f_subs["filings"]["recent"]["accessionNumber"], ["acc-p24", "acc-24"])
        evs = edgar_client.extract_sec_events(f_subs, lookback_days=1095, as_of_date="2024-08-01")
        self.assertEqual(evs["latest_annual_filing"]["accession"], "acc-24")
        self.assertEqual(evs["recent_proxy_filings"][0]["accession"], "acc-p24")

    def test_form4_and_quote_as_of_bounding(self) -> None:
        subs = {
            "filings": {
                "recent": {
                    "form": ["4", "4"],
                    "filingDate": ["2026-01-10", "2024-07-15"],
                    "accessionNumber": ["0001-26-1", "0001-24-1"],
                    "primaryDocument": ["future.xml", "past.xml"],
                }
            }
        }
        past_xml = """<ownershipDocument><rptOwnerName>Early Seller</rptOwnerName><isOfficer>1</isOfficer><officerTitle>CFO</officerTitle><aff10b5One>0</aff10b5One><nonDerivativeTransaction><transactionCoding><transactionCode>S</transactionCode></transactionCoding><transactionDate><value>2024-07-12</value></transactionDate><transactionAmounts><transactionShares><value>1000</value></transactionShares><transactionPricePerShare><value>50.0</value></transactionPricePerShare><transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts></nonDerivativeTransaction></ownershipDocument>"""
        with mock.patch.object(edgar_client, "fetch_filing_text", return_value=past_xml) as m_f4:
            f4 = edgar_client.fetch_recent_form4_transactions(subs, 123, lookback_days=365, use_cache=False, as_of_date="2024-08-01")
        self.assertEqual(f4["filings_scanned"], 1)
        m_f4.assert_called_once_with(123, "0001-24-1", "past.xml", use_cache=False, cache_dir=edgar_client.DEFAULT_CACHE_DIR)

        fake_chart = {
            "chart": {
                "result": [
                    {
                        "meta": {"symbol": "TEST", "regularMarketPrice": 999.0, "fiftyTwoWeekHigh": 999.0, "fiftyTwoWeekLow": 10.0},
                        "timestamp": [1721865600, 1722384000, 1750000000],  # 2024-07-25, 2024-07-31, 2025-06-15
                        "indicators": {"quote": [{"close": [80.0, 82.0, 999.0], "volume": [100000, 120000, 999999]}]},
                    }
                ]
            }
        }
        with mock.patch.object(edgar_client, "_http_get_json", return_value=fake_chart):
            q = edgar_client.fetch_market_quote("TEST", use_cache=False, as_of_date="2024-08-01")
        self.assertAlmostEqual(q["price"], 82.0)
        self.assertAlmostEqual(q["fifty_two_week_high"], 82.0)


class TestQuarterlyTrajectoryAndDebtMaturityWall(unittest.TestCase):
    def test_quarterly_trajectory_derived_q4_and_inflections(self) -> None:
        # Build 7 standalone/YTD quarters + 2 FYs with YoY growth deceleration and GM compression
        rev_obs = [
            _make_q_obs("2024-01-01", "2024-03-31", "2024-05-01", 100.0),
            _make_q_obs("2024-04-01", "2024-06-30", "2024-08-01", 105.0),
            _make_q_obs("2024-07-01", "2024-09-30", "2024-11-01", 110.0),
            _make_q_obs("2024-01-01", "2024-09-30", "2024-11-01", 315.0),  # 9M YTD 2024
            _make_q_obs("2025-01-01", "2025-03-31", "2025-05-01", 130.0),  # +30% YoY
            _make_q_obs("2025-04-01", "2025-06-30", "2025-08-01", 126.0),  # +20% YoY
            _make_q_obs("2025-07-01", "2025-09-30", "2025-11-01", 121.0),  # +10% YoY
            _make_q_obs("2025-01-01", "2025-09-30", "2025-11-01", 377.0),  # 9M YTD 2025
        ]
        gp_obs = [
            _make_q_obs("2024-01-01", "2024-03-31", "2024-05-01", 50.0),
            _make_q_obs("2024-04-01", "2024-06-30", "2024-08-01", 52.5),
            _make_q_obs("2024-07-01", "2024-09-30", "2024-11-01", 55.0),
            _make_q_obs("2024-01-01", "2024-09-30", "2024-11-01", 157.5),
            _make_q_obs("2025-01-01", "2025-03-31", "2025-05-01", 65.0),   # 50% GM
            _make_q_obs("2025-04-01", "2025-06-30", "2025-08-01", 56.7),   # 45% GM
            _make_q_obs("2025-07-01", "2025-09-30", "2025-11-01", 48.4),   # 40% GM
            _make_q_obs("2025-01-01", "2025-09-30", "2025-11-01", 170.1),
        ]
        ar_obs = [
            _make_inst_obs("2024-09-30", "2024-11-01", 60.0),
            _make_inst_obs("2025-09-30", "2025-11-01", 95.0),  # DSO jumps from ~49.8d to ~71.6d
        ]
        facts_root = {
            "us-gaap": {
                "Revenues": {"units": {"USD": rev_obs}},
                "GrossProfit": {"units": {"USD": gp_obs}},
                "AccountsReceivableNetCurrent": {"units": {"USD": ar_obs}},
            }
        }
        annual = [
            {"fiscal_year": 2024, "period_end": "2024-12-31", "revenue": 435.0, "gross_profit": 217.5},  # Q4=120
        ]
        traj = edgar_client.extract_quarterly_trajectory(facts_root, annual, max_quarters=8)
        self.assertTrue(traj["available"])
        self.assertTrue(any(q["is_derived_q4"] for q in traj["quarters"]))
        self.assertTrue(traj["rev_deceleration_streak"])
        self.assertTrue(traj["gm_compression_streak"])
        self.assertTrue(traj["dso_expansion_alert"])
        self.assertEqual(len(traj["inflection_flags"]), 3)

    def test_debt_maturity_wall_fresh_vs_stale_rejection(self) -> None:
        fresh_facts = {
            "us-gaap": {
                "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths": {"units": {"USD": [_make_inst_obs("2026-06-30", "2026-08-28", 2_000_000_000.0, "10-K")]}},
                "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo": {"units": {"USD": [_make_inst_obs("2026-06-30", "2026-08-28", 500_000_000.0, "10-K")]}},
                "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearFive": {"units": {"USD": [_make_inst_obs("2026-06-30", "2026-08-28", 1_500_000_000.0, "10-K")]}},
            }
        }
        annual = [{"fiscal_year": 2026, "period_end": "2026-06-30", "financial_assets": 1_200_000_000.0, "cash": 1_200_000_000.0}]
        dw = edgar_client.extract_debt_maturity_wall(fresh_facts, annual)
        self.assertTrue(dw["available"])
        self.assertTrue(dw["maturity_wall_flag"])
        self.assertAlmostEqual(dw["due_24m"], 2_500_000_000.0)
        self.assertAlmostEqual(dw["pct_due_24m"], 0.625)

        stale_facts = {
            "us-gaap": {
                "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths": {"units": {"USD": [_make_inst_obs("2016-12-31", "2017-02-20", 175_000_000.0, "10-K")]}},
            }
        }
        dw_stale = edgar_client.extract_debt_maturity_wall(stale_facts, annual)
        self.assertFalse(dw_stale["available"])


class TestProxyAuditCamBoundaryAndConcentration(unittest.TestCase):
    def test_proxy_audit_active_pledging_vs_boilerplate(self) -> None:
        html_active = """<html><body>
        <p>Our Class B common stock carries 10 votes per share.</p>
        <p>The Board of Directors is classified into three classes serving staggered terms.</p>
        <p>Our CEO has pledged 4,500,000 shares as collateral for personal loans.</p>
        <p>Annual cash incentive bonus payouts depend 70% on Adjusted EBITDA and Non-GAAP Operating Income.</p>
        <p>Last year our say-on-pay advisory vote received 68.4% shareholder approval.</p>
        <p>Our CEO pay ratio is 312 to 1 relative to the median employee.</p>
        <h2>Certain Relationships and Related Person Transactions</h2>
        <p>The Company paid $21.5 million for components purchased from Able Entity, owned by the Chief Executive Officer's spouse.</p>
        </body></html>"""
        res = proxy_audit.analyze_proxy_statement(html_active, {"filing_date": "2026-10-15", "accession": "0001-26-1"})
        self.assertTrue(res["available"])
        self.assertTrue(res["share_pledging_flag"])
        self.assertTrue(res["dual_class_flag"])
        self.assertTrue(res["staggered_board_flag"])
        self.assertTrue(res["nongaap_bonus_flag"])
        self.assertAlmostEqual(res["say_on_pay_approval_pct"], 68.4)
        self.assertTrue(res["say_on_pay_dissent_flag"])
        self.assertEqual(res["ceo_pay_ratio"], 312)
        self.assertTrue(res["proxy_rpt_flag"])

        html_clean = """<html><body>
        <p>Our insider trading policy strictly prohibits hedging or pledging of company shares by directors and officers, and no shares are pledged.</p>
        <p>The company does not provide 280G excise tax gross-ups.</p>
        <h2>Related Person Transactions</h2>
        <p>There have been no related person transactions since the beginning of fiscal 2025.</p>
        </body></html>"""
        clean_res = proxy_audit.analyze_proxy_statement(html_clean, {"filing_date": "2026-10-15"})
        self.assertTrue(clean_res["available"])
        self.assertFalse(clean_res["share_pledging_flag"])
        self.assertFalse(clean_res["tax_gross_up_flag"])
        self.assertFalse(clean_res["proxy_rpt_flag"])

    def test_cam_boundary_truncation_and_concentration(self) -> None:
        txt = (
            "Report of Independent Registered Public Accounting Firm\n"
            "Critical Audit Matters\n"
            "Valuation of Inventories — We identified inventory excess and obsolescence reserves as a critical audit matter.\n"
            "/s/ Auditor LLP\nWe have served as the Company's auditor since 2024.\n"
            "Note 1. Credit Loss Allowance and Income Taxes. " * 20
            + " In fiscal 2026, Customer A accounted for approximately 24.5% of total revenue. "
            "Approximately 29.0% of our revenue was derived from customers in Greater China and Taiwan. "
            "Hypothetical risks could account for 50% of future losses."
        )
        cam = filing_diff.analyze_audit_report_signals(txt, None)
        self.assertIn("inventory_valuation", cam["cam_latest_themes"])
        self.assertNotIn("credit_loss", cam["cam_latest_themes"])
        self.assertNotIn("tax_reserves", cam["cam_latest_themes"])

        conc = filing_diff.analyze_concentration_exposure(txt)
        self.assertTrue(conc["available"])
        self.assertAlmostEqual(conc["max_single_customer_pct"], 24.5)
        self.assertTrue(conc["single_customer_risk_flag"])
        self.assertAlmostEqual(conc["china_max_pct"], 29.0)
        self.assertTrue(conc["china_exposure_flag"])

    def test_interrogation_v30_and_blind_mode(self) -> None:
        payload = {
            "core": {
                "as_of_date": "2024-08-01",
                "metadata": {"ticker": "TESTCO", "name": "Test Example Corp", "cik10": "0000123456", "cik_int": 123456, "sic": "3571", "sic_description": "COMPUTERS"},
                "valuation": {"available": False},
                "reformulated": [{"revenue": 1e9, "oi": 1e8, "net_income": 8e7, "fcf_cash": 5e7, "fcf_after_sbc": 3e7, "noa": 5e8, "cse": 4e8, "identity_bs_error": 0.0, "identity_is_error": 0.0}],
                "debt_maturity_wall": {"available": True, "as_of_period_end": "2024-06-30", "due_12m": 5e8, "due_24m": 7e8, "total_scheduled": 9e8, "pct_due_24m": 0.77, "near_term_cash_coverage": 0.5, "maturity_wall_flag": True},
                "quarterly_trajectory": {"available": True, "quarters_count": 6, "quarters": [{"period_end": "2024-06-30", "rev_yoy": 0.08, "gm": 0.14, "dso_days": 62.0}], "inflection_flags": ["Quarterly Gross Margin Compression Streak: GM narrowed across 3 consecutive quarters (18.0% -> 16.0% -> 14.0%)."]},
                "forensic": {"available": False},
                "quant_diagnostics": {},
                "restatement_diffs": [],
            },
            "pro": {
                "form4_insiders": {"skipped": True},
                "filing_10k_audit": {"annual_filing_audit": {"available": False}},
                "concentration_exposure": {"available": True, "max_single_customer_pct": 22.0, "single_customer_risk_flag": True, "china_max_pct": None, "china_exposure_flag": False, "customer_snippets": ["Test Example Corp derived 22% from one buyer."], "geo_snippets": []},
                "proxy_audit": {"available": True, "filing_date": "2024-04-01", "share_pledging_flag": True, "dual_class_flag": False, "staggered_board_flag": False, "say_on_pay_approval_pct": 69.0, "ceo_pay_ratio": 150, "nongaap_bonus_metrics": ["Adjusted EBITDA"], "proxy_rpt_flag": True, "share_pledging_snippets": ["CEO of TESTCO pledged shares."], "proxy_rpt_snippets": ["Test Example leased space."], "governance_risk_flags": ["Active Insider Share Pledging"]},
            },
        }
        dossier, _ = interrogation.build_interrogation_dossier_with_map(payload, None, None, blind_mode=True)
        self.assertIn("2024-08-01", dossier)
        self.assertIn("5Y Debt Maturity Wall", dossier)
        self.assertIn("Quarterly Inflection Trajectory", dossier)
        self.assertIn("DEF 14A Proxy Governance", dossier)
        self.assertNotIn("TESTCO", dossier)
        self.assertNotIn("Test Example", dossier)


if __name__ == "__main__":
    unittest.main()
