"""Offline unit tests for edgar-xray v3.1 hardening (pagination, quarterly freshness, Exhibit 21, proxy/geo filters, peer as-of, and blind exec redaction)."""

from __future__ import annotations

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
import xray_engine  # noqa: E402


def _q(start: str, end: str, filed: str, val: float, form: str = "10-Q") -> dict:
    return {"start": start, "end": end, "filed": filed, "val": val, "form": form}


def _inst(end: str, filed: str, val: float, form: str = "10-Q") -> dict:
    return {"end": end, "filed": filed, "val": val, "form": form}


class TestV31EdgarClientHardening(unittest.TestCase):
    def test_hydrate_submissions_overflow_and_as_of(self) -> None:
        base_subs = {
            "name": "Big Bank Corp",
            "filings": {
                "recent": {
                    "form": ["10-Q", "10-K", "DEF 14A"],
                    "filingDate": ["2026-05-01", "2026-02-13", "2026-04-01"],
                    "items": ["", "", ""],
                    "accessionNumber": ["acc-q1", "acc-k26", "acc-p26"],
                    "primaryDocument": ["q1.htm", "k26.htm", "p26.htm"],
                },
                "files": [
                    {"name": "CIK0000019617-submissions-001.json", "filingCount": 2, "filingFrom": "2024-01-01", "filingTo": "2025-12-31"}
                ],
            },
        }
        ov_json = {
            "form": ["10-K", "DEF 14A"],
            "filingDate": ["2025-02-15", "2025-04-05"],
            "items": ["", ""],
            "accessionNumber": ["acc-k25", "acc-p25"],
            "primaryDocument": ["k25.htm", "p25.htm"],
        }
        with mock.patch.object(edgar_client, "_http_get_json", return_value=ov_json) as m_ov:
            hydrated = edgar_client.hydrate_submissions_history(base_subs, use_cache=False)
        m_ov.assert_called_once()
        evs = edgar_client.extract_sec_events(hydrated, lookback_days=1095)
        self.assertEqual(len(evs["recent_annual_filings"]), 2)
        self.assertEqual(evs["recent_annual_filings"][1]["accession"], "acc-k25")

    def test_quarterly_stale_rejection_def_rev_sum_and_no_annual_cogs_guard(self) -> None:
        # 1. Stale 2014 10-Q tags rejected when latest annual FY is 2025
        stale_facts = {
            "us-gaap": {
                "Revenues": {"units": {"USD": [
                    _q("2014-01-01", "2014-03-31", "2014-05-01", 100.0),
                    _q("2014-04-01", "2014-06-30", "2014-08-01", 102.0),
                    _q("2014-07-01", "2014-09-30", "2014-11-01", 104.0),
                ]}}
            }
        }
        traj_stale = edgar_client.extract_quarterly_trajectory(
            stale_facts, [{"fiscal_year": 2025, "period_end": "2025-12-31", "revenue": 450.0}]
        )
        self.assertFalse(traj_stale["available"])

        # 2. Current + Noncurrent deferred rev summed; missing annual GP/COGS keeps gm=None
        cur_facts = {
            "us-gaap": {
                "Revenues": {"units": {"USD": [
                    _q("2026-01-01", "2026-03-31", "2026-05-01", 700.0),
                    _q("2026-04-01", "2026-06-30", "2026-08-01", 710.0),
                    _q("2026-07-01", "2026-09-30", "2026-11-01", 720.0),
                ]}},
                "CostOfGoodsAndServicesSold": {"units": {"USD": [
                    _q("2026-01-01", "2026-03-31", "2026-05-01", 70.0),
                    _q("2026-04-01", "2026-06-30", "2026-08-01", 71.0),
                    _q("2026-07-01", "2026-09-30", "2026-11-01", 72.0),
                ]}},
                "ContractWithCustomerLiabilityCurrent": {"units": {"USD": [_inst("2026-09-30", "2026-11-01", 400.0)]}},
                "ContractWithCustomerLiabilityNoncurrent": {"units": {"USD": [_inst("2026-09-30", "2026-11-01", 150.0)]}},
            }
        }
        traj = edgar_client.extract_quarterly_trajectory(
            cur_facts,
            [{"fiscal_year": 2025, "period_end": "2025-12-31", "revenue": 2600.0, "cogs": None, "gross_profit": None}],
        )
        self.assertTrue(traj["available"])
        last_q = traj["quarters"][-1]
        self.assertAlmostEqual(last_q["deferred_rev"], 550.0)
        self.assertIsNone(last_q["gm"])

    def test_debt_maturity_wall_ocf_liquidity_guardrail(self) -> None:
        facts = {
            "us-gaap": {
                "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths": {"units": {"USD": [_inst("2025-12-31", "2026-02-20", 0.0, "10-K")]}},
                "LongTermDebtMaturitiesRepaymentsOfPrincipalInYearTwo": {"units": {"USD": [_inst("2025-12-31", "2026-02-20", 3_200_000_000.0, "10-K")]}},
                "LongTermDebtMaturitiesRepaymentsOfPrincipalAfterYearFive": {"units": {"USD": [_inst("2025-12-31", "2026-02-20", 36_800_000_000.0, "10-K")]}},
            }
        }
        # MCD pattern: 8% due in 24M, $774M cash, $10B OCF -> strong liquidity coverage -> flag False
        annual_ok = [{"fiscal_year": 2025, "period_end": "2025-12-31", "financial_assets": 774_000_000.0, "cash": 774_000_000.0, "ocf": 10_000_000_000.0}]
        dw_ok = edgar_client.extract_debt_maturity_wall(facts, annual_ok)
        self.assertTrue(dw_ok["available"])
        self.assertFalse(dw_ok["maturity_wall_flag"])

        # True liquidity crunch: low OCF -> flag True
        annual_bad = [{"fiscal_year": 2025, "period_end": "2025-12-31", "financial_assets": 774_000_000.0, "cash": 774_000_000.0, "ocf": 500_000_000.0}]
        dw_bad = edgar_client.extract_debt_maturity_wall(facts, annual_bad)
        self.assertTrue(dw_bad["maturity_wall_flag"])

    def test_exhibit_21_real_sec_filename_patterns(self) -> None:
        good_names = [
            "corp10k2025exhibit21.htm",
            "mcd-ex2110xk.htm",
            "panwex211fy26.htm",
            "smci-ex211_2026630xxex211s.htm",
            "tsla-2025x12x31xex211.htm",
            "subsidiariesofregistrantfy.htm",
        ]
        noise_names = [
            "corp10k2025exhibit222.htm",
            "corp10k2025exhibit23.htm",
            "mcd-ex2310xk.htm",
            "panwex231fy26.htm",
            "ex210.htm",
        ]
        for fname in good_names:
            idx = [{"name": n, "size": "10000"} for n in noise_names] + [{"name": fname, "size": "25000"}]
            with mock.patch.object(edgar_client, "fetch_filing_index", return_value=idx), mock.patch.object(
                edgar_client, "fetch_filing_text", return_value="<p>Sub A</p>"
            ):
                res = edgar_client.fetch_exhibit_21(123, {"accession": "0001-26-1", "primary_document": "main10k.htm"}, use_cache=False)
            self.assertIsNotNone(res, f"Failed to match Exhibit 21 filename: {fname}")
            self.assertEqual(res["filename"], fname)


class TestV31ProxyConcentrationPeerAndBlind(unittest.TestCase):
    def test_proxy_pledge_prohibition_and_cda_rpt_isolation(self) -> None:
        html_doc = """<html><body>
        <p>Additional prohibitions include purchasing stock on margin or pledging stock as collateral.</p>
        <p>Shares held personally by a director may not be held in margin accounts or otherwise pledged as collateral.</p>
        <p>See Certain Relationships and Related Person Transactions for details.</p>
        <h2>Certain Relationships and Related Person Transactions</h2>
        <p>Compensation Discussion and Analysis ("CD &amp; A") is organized around these factors.</p>
        <p>Annual bonus compensation depends on CEO tenure.</p>
        </body></html>"""
        res = proxy_audit.analyze_proxy_statement(html_doc, {"filing_date": "2026-04-01"})
        self.assertFalse(res["share_pledging_flag"])
        self.assertEqual(res["pledging_status"], "PROHIBITED_OR_NONE")
        self.assertFalse(res["proxy_rpt_flag"])

        html_policy = """<html><body>
        <p>Only upon approval by the NCG Committee may an executive officer pledge shares subject to a cap.</p>
        </body></html>"""
        pol = proxy_audit.analyze_proxy_statement(html_policy)
        self.assertTrue(pol["share_pledging_flag"])
        self.assertEqual(pol["pledging_status"], "PERMITTED_BY_POLICY")

    def test_concentration_filters_us_end_customer_recat(self) -> None:
        txt = (
            "In fiscal 2026, we estimate 76% of Data Center revenue from Taiwan-headquartered customers "
            "was attributed to end customers based in the United States. "
            "Sales to one direct customer represented 22% of total revenue."
        )
        conc = filing_diff.analyze_concentration_exposure(txt)
        self.assertAlmostEqual(conc["max_single_customer_pct"], 22.0)
        self.assertIsNone(conc["china_max_pct"])

    def test_peer_benchmarking_forwards_as_of_and_skip_quote(self) -> None:
        target = {
            "reformulated": [{"revenue": 100.0, "opm": 0.2, "rnoa": 0.3, "sbc_pct_rev": 0.05}],
            "forensic": {"available": False},
            "valuation": {"available": False},
        }
        fake_peer = {
            "metadata": {"ticker": "NVDA"},
            "reformulated": [{"revenue": 200.0, "opm": 0.4, "rnoa": 0.5, "sbc_pct_rev": 0.02}],
            "valuation": {"available": False},
            "forensic": {"available": False},
        }
        with mock.patch.object(xray_engine, "analyze_ticker", return_value=fake_peer) as m_ana:
            xray_engine.run_peer_benchmarking(target, ["NVDA"], skip_quote=True, as_of_date="2024-08-01", use_cache=False)
        m_ana.assert_called_once()
        kwargs = m_ana.call_args.kwargs
        self.assertTrue(kwargs["skip_quote"])
        self.assertEqual(kwargs["as_of_date"], "2024-08-01")

    def test_blind_redaction_strips_8k_and_proxy_executive_names(self) -> None:
        payload = {
            "core": {
                "metadata": {"ticker": "TSLA", "name": "Tesla, Inc.", "cik10": "0001318605", "cik_int": 1318605, "sic": "3711", "sic_description": "MOTOR VEHICLES"},
                "valuation": {"available": False},
                "reformulated": [{"revenue": 9e9, "oi": 1e9, "net_income": 8e8, "fcf_cash": 5e8, "fcf_after_sbc": 4e8, "noa": 5e9, "cse": 4e9, "identity_bs_error": 0.0, "identity_is_error": 0.0}],
                "forensic": {"available": False},
                "quant_diagnostics": {},
                "restatement_diffs": [],
            },
            "pro": {
                "form4_insiders": {"skipped": True},
                "filing_10k_audit": {
                    "annual_filing_audit": {"available": False},
                    "cfo_cao_departures": [
                        {"date": "2026-08-21", "role_match": "CEO", "excerpt": "Executives include Nikesh Arora, the Company's Chairman and William \u201cBJ\u201d Jenkins, the Company's President."}
                    ],
                },
                "proxy_audit": {
                    "available": True,
                    "filing_date": "2026-10-01",
                    "share_pledging_flag": True,
                    "dual_class_flag": False,
                    "staggered_board_flag": False,
                    "say_on_pay_approval_pct": 78.0,
                    "ceo_pay_ratio": None,
                    "nongaap_bonus_metrics": [],
                    "proxy_rpt_flag": True,
                    "share_pledging_snippets": [],
                    "proxy_rpt_snippets": ["Service agreement with a security company owned by Elon Musk."],
                    "governance_risk_flags": [],
                },
            },
        }
        dossier, rmap = interrogation.build_interrogation_dossier_with_map(payload, None, None, blind_mode=True)
        for leak in ("Tesla", "TSLA", "Nikesh Arora", "William", "Jenkins", "Elon Musk"):
            self.assertNotIn(leak.lower(), dossier.lower(), f"Executive/entity leaked: {leak}")
        self.assertIn("[INSIDER_1]", dossier)
        unmasked = interrogation.unmask_blind_text(dossier, rmap, include_legend=False)
        self.assertIn("Elon Musk", unmasked)
        self.assertIn("Nikesh Arora", unmasked)


if __name__ == "__main__":
    unittest.main()
