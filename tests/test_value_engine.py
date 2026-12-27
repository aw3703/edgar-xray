"""Unit tests for EDGAR X-Ray core valuation & quantitative diagnostics engine."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import edgar_client  # noqa: E402
import value_engine  # noqa: E402


def _make_sample_annual(
    fy: int,
    rev: float,
    ni: float,
    ocf: float,
    cash_st: float,
    debt: float,
    equity: float,
    ar: float = 100.0,
    inv: float = 80.0,
    ca: float = 400.0,
    ppe: float = 200.0,
    da: float = 30.0,
    ta: float = 800.0,
    cl: float = 150.0,
    tl: float = 350.0,
    gp: float | None = None,
    sga: float = 120.0,
    int_exp: float = 10.0,
    int_inc: float = 2.0,
    pretax: float | None = None,
    tax: float | None = None,
) -> dict:
    return {
        "fiscal_year": fy,
        "period_end": f"{fy}-12-31",
        "revenue": rev,
        "cogs": rev * 0.4 if gp is None else rev - gp,
        "gross_profit": rev * 0.6 if gp is None else gp,
        "rd_expense": 50.0,
        "sga_expense": sga,
        "operating_income": rev * 0.25,
        "interest_expense": int_exp,
        "interest_income": int_inc,
        "pretax_income": ni / 0.8 if pretax is None else pretax,
        "tax_expense": (ni / 0.8) * 0.2 if tax is None else tax,
        "net_income": ni,
        "da": da,
        "sbc": 20.0,
        "ocf": ocf,
        "capex": 40.0,
        "dividends_paid": 0.0,
        "receivables": ar,
        "inventory": inv,
        "current_assets": ca,
        "ppe_net": ppe,
        "total_assets": ta,
        "current_liabilities": cl,
        "total_liabilities": tl,
        "lt_debt_clean": debt,
        "st_debt_clean": 0.0,
        "total_debt": debt,
        "preferred_stock": 0.0,
        "equity": equity,
        "financial_assets": cash_st,
        "retained_earnings": equity * 0.6,
        "deferred_revenue_total": 30.0,
        "operating_lease_liability": 15.0,
        "shares_diluted": 100.0,
        "_provenance": {},
    }


class TestValueEngine(unittest.TestCase):
    def test_operating_and_leverage_identities(self) -> None:
        yr1 = _make_sample_annual(2024, rev=1000.0, ni=120.0, ocf=140.0, cash_st=100.0, debt=300.0, equity=500.0)
        yr2 = _make_sample_annual(2025, rev=1200.0, ni=150.0, ocf=170.0, cash_st=120.0, debt=320.0, equity=650.0)
        rows = value_engine.reformulate_statements([yr1, yr2], is_financial_sector=False)
        r2 = rows[-1]

        self.assertAlmostEqual(r2.identity_bs_error, 0.0, places=6)
        self.assertAlmostEqual(r2.identity_is_error, 0.0, places=6)
        # Exact DuPont leverage identity: ROCE = RNOA + FLEV * (RNOA - NBC)
        self.assertIsNotNone(r2.roce)
        self.assertIsNotNone(r2.rnoa)
        self.assertIsNotNone(r2.flev)
        self.assertIsNotNone(r2.nbc)
        reconstructed_roce = r2.rnoa + r2.flev * (r2.rnoa - r2.nbc)
        self.assertAlmostEqual(r2.roce, reconstructed_roce, places=8)

    def test_negative_noa_guardrail(self) -> None:
        # Cash-rich / huge deferred revenue company with CSE=200, Cash=500, Debt=0 -> NFO=-500 -> NOA=-300
        yr1 = _make_sample_annual(2024, rev=900.0, ni=100.0, ocf=180.0, cash_st=450.0, debt=0.0, equity=200.0)
        yr2 = _make_sample_annual(2025, rev=1100.0, ni=130.0, ocf=210.0, cash_st=550.0, debt=0.0, equity=220.0)
        rows = value_engine.reformulate_statements([yr1, yr2], is_financial_sector=False)
        r2 = rows[-1]
        self.assertLess(r2.noa, 0.0)
        self.assertEqual(r2.noa_regime, "NEGATIVE_OR_DEMINIMIS")
        self.assertIsNone(r2.rnoa)
        self.assertIsNone(r2.ato)

    def test_financial_sector_guardrail(self) -> None:
        yr1 = _make_sample_annual(2024, rev=1000.0, ni=200.0, ocf=250.0, cash_st=200.0, debt=400.0, equity=800.0)
        yr2 = _make_sample_annual(2025, rev=1100.0, ni=220.0, ocf=260.0, cash_st=220.0, debt=420.0, equity=900.0)
        rows = value_engine.reformulate_statements([yr1, yr2], is_financial_sector=True)
        val = value_engine.compute_valuation_anchor(yr2, rows[-1], {"val": 100.0, "source": "test"}, price=30.0)
        forensic = value_engine.compute_forensic_screen([yr1, yr2], rows, val, is_financial_sector=True, sic_int=6021)
        self.assertEqual(rows[-1].noa_regime, "FINANCIAL_SECTOR_EXCLUDED")
        self.assertIsNone(rows[-1].rnoa)
        self.assertFalse(forensic["altman"]["available"])

    def test_implied_growth_and_return_curve(self) -> None:
        yr1 = _make_sample_annual(2025, rev=1000.0, ni=150.0, ocf=180.0, cash_st=100.0, debt=0.0, equity=1000.0)
        rows = value_engine.reformulate_statements([yr1])
        # Price $40 on 100 shares -> MktCap 4000, B0=1000, E1=150, rE=0.09 -> RE1 = 150 - 90 = 60
        # g_implied = 0.09 - 60 / (4000 - 1000) = 0.09 - 0.02 = 0.07 (7%)
        val = value_engine.compute_valuation_anchor(
            yr1, rows[0], {"val": 100.0, "source": "test"}, price=40.0, required_return_eq=0.09
        )
        self.assertAlmostEqual(val["g_implied"], 0.07, places=6)
        self.assertAlmostEqual(val["v_no_growth"], 150.0 / 0.09, places=4)
        self.assertAlmostEqual(val["no_growth_return_r0"], 150.0 / 4000.0, places=6)
        # Check r_E(g=4%) = 0.0375 + (1 - 0.25)*0.04 = 0.0675
        curve = {round(pt["g"], 4): pt for pt in val["r_curve"]}
        self.assertAlmostEqual(curve[0.04]["r_E"], 0.0675, places=6)
        self.assertEqual(len(val["implied_eps_path"]), 5)

    def test_beneish_and_montier_forensic_trigger(self) -> None:
        yr1 = _make_sample_annual(2024, rev=1000.0, ni=100.0, ocf=130.0, cash_st=50.0, debt=100.0, equity=500.0, ar=100.0, inv=100.0, ta=800.0)
        # Year 2: exploding A/R, exploding inventory, positive NI but negative OCF, compressed GM, high asset growth
        yr2 = _make_sample_annual(
            2025,
            rev=1600.0,
            ni=250.0,
            ocf=-50.0,
            cash_st=20.0,
            debt=300.0,
            equity=600.0,
            ar=420.0,
            inv=300.0,
            ca=800.0,
            ta=1500.0,
            gp=700.0,
            da=25.0,
            ppe=250.0,
        )
        rows = value_engine.reformulate_statements([yr1, yr2])
        val = value_engine.compute_valuation_anchor(yr2, rows[-1], {"val": 100.0, "source": "test"}, price=30.0)
        forensic = value_engine.compute_forensic_screen([yr1, yr2], rows, val, sic_int=3571)
        self.assertTrue(forensic["beneish"]["flag"])
        self.assertGreater(forensic["beneish"]["m_score"], -1.78)
        self.assertGreaterEqual(forensic["montier"]["c_score"], 5)
        self.assertEqual(forensic["altman"]["model"], "Altman Z (Manufacturing)")

    def test_edgar_cash_and_debt_dedup(self) -> None:
        # Synthetic SEC companyfacts snippet ensuring CashAndCashEquivalents + CashCashEquivalentsAndShortTermInvestments is not double counted
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 1000.0}]
                        }
                    },
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 150.0}]
                        }
                    },
                    "Assets": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 900.0}]
                        }
                    },
                    "CashAndCashEquivalentsAtCarryingValue": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 200.0}]
                        }
                    },
                    "CashCashEquivalentsAndShortTermInvestments": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 350.0}]
                        }
                    },
                    "LongTermDebtNoncurrent": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 100.0}]
                        }
                    },
                    "LongTermDebt": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 100.0}]
                        }
                    },
                    "StockholdersEquity": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 500.0}]
                        }
                    },
                },
                "dei": {},
            }
        }
        ext = edgar_client.extract_annual_series(facts, max_years=5)
        rec = ext["annual"][0]
        self.assertEqual(rec["financial_assets"], 350.0)
        self.assertEqual(rec["cash"], 200.0)
        self.assertEqual(rec["st_investments_clean"], 150.0)
        self.assertEqual(rec["total_debt"], 100.0)

    def test_residual_marketable_securities_recovery_and_share_priority(self) -> None:
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 1000.0}]
                        }
                    },
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 200.0}]
                        }
                    },
                    "AssetsCurrent": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 500.0}]
                        }
                    },
                    "CashAndCashEquivalentsAtCarryingValue": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 100.0}]
                        }
                    },
                    "AccountsReceivableNetCurrent": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 80.0}]
                        }
                    },
                    "InventoryNet": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 70.0}]
                        }
                    },
                    "PrepaidExpenseAndOtherAssetsCurrent": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 50.0}]
                        }
                    },
                    "AvailableForSaleSecuritiesDebtSecurities": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 180.0}]
                        }
                    },
                    "Assets": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 900.0}]
                        }
                    },
                    "StockholdersEquity": {
                        "units": {
                            "USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 600.0}]
                        }
                    },
                    "CommonStockSharesOutstanding": {
                        "units": {
                            "shares": [{"form": "10-Q", "end": "2026-09-30", "filed": "2026-11-01", "val": 100.0}]
                        }
                    },
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {
                        "units": {
                            "shares": [{"form": "10-Q", "end": "2026-09-30", "filed": "2026-11-01", "val": 120.0}]
                        }
                    },
                },
                "dei": {},
            }
        }
        ext = edgar_client.extract_annual_series(facts, max_years=5)
        rec = ext["annual"][0]
        # Residual current marketable securities: 500 - (100 + 80 + 70 + 50) = 200 -> FA = 300
        self.assertEqual(rec["st_investments_clean"], 200.0)
        self.assertEqual(rec["financial_assets"], 300.0)
        # On identical filed date, CommonStockSharesOutstanding takes priority over Diluted
        self.assertEqual(ext["latest_shares"]["val"], 100.0)

    def test_single_currency_lock_share_outlier_and_lease_fallback(self) -> None:
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [{"form": "20-F", "start": "2025-04-01", "end": "2026-03-31", "filed": "2026-06-25", "val": 140_000.0}],
                            "CNY": [{"form": "20-F", "start": "2025-04-01", "end": "2026-03-31", "filed": "2026-06-25", "val": 990_000.0}],
                        }
                    },
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [{"form": "20-F", "start": "2025-04-01", "end": "2026-03-31", "filed": "2026-06-25", "val": 20_000.0}],
                        }
                    },
                    # CNY-only line item must NOT leak into USD-locked annual extract
                    "Goodwill": {
                        "units": {
                            "CNY": [{"form": "20-F", "end": "2026-03-31", "filed": "2026-06-25", "val": 300_000.0}],
                        }
                    },
                    "Assets": {
                        "units": {
                            "USD": [{"form": "20-F", "end": "2026-03-31", "filed": "2026-06-25", "val": 250_000.0}],
                        }
                    },
                    "StockholdersEquity": {
                        "units": {
                            "USD": [{"form": "20-F", "end": "2026-03-31", "filed": "2026-06-25", "val": 140_000.0}],
                        }
                    },
                    "LesseeOperatingLeaseLiabilityPaymentsDue": {
                        "units": {
                            "USD": [{"form": "20-F", "end": "2026-03-31", "filed": "2026-06-25", "val": 16_500.0}],
                        }
                    },
                    "CommonStockSharesOutstanding": {
                        "units": {
                            "shares": [{"form": "20-F", "end": "2026-03-31", "filed": "2026-06-25", "val": 18_580_000_000.0}],
                        }
                    },
                },
                "dei": {
                    "EntityCommonStockSharesOutstanding": {
                        "units": {
                            # 10x missing-digit typo relative to CommonStockSharesOutstanding
                            "shares": [{"form": "20-F", "end": "2026-03-31", "filed": "2026-06-25", "val": 1_858_000_000.0}],
                        }
                    }
                },
            }
        }
        ext = edgar_client.extract_annual_series(facts, max_years=5)
        rec = ext["annual"][0]
        self.assertEqual(ext["currencies"], ["USD"])
        self.assertTrue(ext["is_foreign_20f"])
        self.assertIn("20-F", ext["currency_warning"])
        self.assertEqual(rec["operating_lease_liability"], 16_500.0)
        self.assertIn("undiscounted", rec["operating_lease_basis"].lower())
        # Outlier guard rescues ordinary share count instead of picking 10x truncated DEI value
        self.assertEqual(ext["latest_shares"]["val"], 18_580_000_000.0)
        self.assertIsNotNone(ext["latest_shares"].get("shares_warning"))

    def test_abnormal_tax_normalization_negative_equity_and_financial_skip(self) -> None:
        # Negative ETR (-127%): Pretax $182M, Tax -$232M -> NI $414M while core opinc $136M
        yr_tax = _make_sample_annual(
            2025, rev=1000.0, ni=414.0, ocf=300.0, cash_st=900.0, debt=0.0, equity=1100.0, pretax=182.0, tax=-232.0
        )
        yr_tax["operating_income"] = 136.0
        yr_tax["interest_expense"] = 0.0
        yr_tax["interest_income"] = 46.0
        refs_tax = value_engine.reformulate_statements([yr_tax])
        self.assertTrue(refs_tax[0].abnormal_tax_flag)
        self.assertLess(refs_tax[0].core_normalized_ni, 150.0)
        val_tax = value_engine.compute_valuation_anchor(yr_tax, refs_tax[0], {"val": 40.0, "source": "test"}, price=180.0)
        self.assertIsNotNone(val_tax["core_normalized"])
        self.assertGreater(val_tax["core_normalized"]["p_e_normalized"], val_tax["p_e"] * 2.5)

        # Negative book equity (MCD/SBUX pattern): B_0 <= 0 triggers explicit guard instead of nonsensical g_implied
        yr_neg = _make_sample_annual(2025, rev=25_000.0, ni=8_000.0, ocf=9_000.0, cash_st=2_000.0, debt=38_000.0, equity=-2_000.0)
        refs_neg = value_engine.reformulate_statements([yr_neg])
        val_neg = value_engine.compute_valuation_anchor(yr_neg, refs_neg[0], {"val": 700.0, "source": "test"}, price=300.0)
        self.assertIsNone(val_neg["g_implied"])
        self.assertIn("Negative/zero book equity", val_neg["g_implied_note"])

        # Financial sector (SIC 6000-6999) skips Beneish & Montier
        yr1 = _make_sample_annual(2024, rev=50_000.0, ni=10_000.0, ocf=12_000.0, cash_st=100_000.0, debt=50_000.0, equity=80_000.0)
        yr2 = _make_sample_annual(2025, rev=55_000.0, ni=11_000.0, ocf=13_000.0, cash_st=110_000.0, debt=52_000.0, equity=88_000.0)
        refs_fin = value_engine.reformulate_statements([yr1, yr2], is_financial_sector=True)
        for_fin = value_engine.compute_forensic_screen([yr1, yr2], refs_fin, {"available": False}, is_financial_sector=True, sic_int=6021)
        self.assertFalse(for_fin["available"])
        self.assertIn("6000-6999", for_fin["reason"])

    def test_ttm_formula_and_q4_hockey_stick(self) -> None:
        # FY24=$1000 (9M=$750 -> Q4=$250, 25% share), FY25=$1200 (9M=$800 -> Q4=$400, 33.3% share -> +8.3% hockey-stick!)
        # 9M 2026 YTD = $1000 -> TTM Rev = 1200 + 1000 - 800 = $1400
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-20", "val": 1000.0},
                                {"form": "10-Q", "start": "2024-01-01", "end": "2024-09-30", "filed": "2024-11-05", "val": 750.0},
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 1200.0},
                                {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-05", "val": 800.0},
                                {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-05", "val": 1000.0},
                            ]
                        }
                    },
                    "NetIncomeLoss": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-20", "val": 100.0},
                                {"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 150.0},
                                {"form": "10-Q", "start": "2025-01-01", "end": "2025-09-30", "filed": "2025-11-05", "val": 100.0},
                                {"form": "10-Q", "start": "2026-01-01", "end": "2026-09-30", "filed": "2026-11-05", "val": 160.0},
                            ]
                        }
                    },
                    "Assets": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "end": "2024-12-31", "filed": "2025-02-20", "val": 1000.0},
                                {"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 1200.0},
                            ]
                        }
                    },
                    "StockholdersEquity": {
                        "units": {
                            "USD": [
                                {"form": "10-K", "end": "2024-12-31", "filed": "2025-02-20", "val": 600.0},
                                {"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 750.0},
                            ]
                        }
                    },
                },
                "dei": {},
            }
        }
        ext = edgar_client.extract_annual_series(facts, max_years=5)
        self.assertTrue(ext["ttm"]["available"])
        self.assertAlmostEqual(ext["ttm"]["ttm_revenue"], 1400.0, places=2)
        self.assertAlmostEqual(ext["ttm"]["ttm_net_income"], 210.0, places=2)
        self.assertTrue(ext["q4_seasonality"]["available"])
        self.assertTrue(ext["q4_seasonality"]["hockey_stick_flag"])
        self.assertGreater(ext["q4_seasonality"]["q4_share_delta"], 0.08)

    def test_unscaled_shares_domestic_pretax_da_priority_and_ads_ratio(self) -> None:
        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 26_885_000_000.0}]}
                    },
                    "OperatingIncomeLoss": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 12_393_000_000.0}]}
                    },
                    # Domestic-only pretax must be ignored so total pretax is derived as NI + Tax
                    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 3_291_000_000.0}]}
                    },
                    "IncomeTaxExpenseBenefit": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 2_334_000_000.0}]}
                    },
                    "NetIncomeLoss": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 8_563_000_000.0}]}
                    },
                    # DepreciationAndAmortization (total CF) must win over DepreciationDepletionAndAmortization (subline)
                    "DepreciationAndAmortization": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 2_199_000_000.0}]}
                    },
                    "DepreciationDepletionAndAmortization": {
                        "units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-24", "val": 457_000_000.0}]}
                    },
                    "Assets": {
                        "units": {"USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-24", "val": 58_000_000_000.0}]}
                    },
                    "StockholdersEquity": {
                        "units": {"USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-24", "val": 10_000_000_000.0}]}
                    },
                    # Unscaled in-millions diluted share count must be ignored when full share count exists
                    "WeightedAverageNumberOfDilutedSharesOutstanding": {
                        "units": {"shares": [{"form": "10-Q", "end": "2026-09-30", "filed": "2026-11-06", "val": 708.3}]}
                    },
                },
                "dei": {
                    "EntityCommonStockSharesOutstanding": {
                        "units": {"shares": [{"form": "10-Q", "end": "2026-09-30", "filed": "2026-11-06", "val": 705_784_744.0}]}
                    }
                },
            }
        }
        ext = edgar_client.extract_annual_series(facts, max_years=5)
        rec = ext["annual"][0]
        self.assertEqual(ext["latest_shares"]["val"], 705_784_744.0)
        self.assertIsNone(ext["latest_shares"].get("shares_warning"))
        self.assertAlmostEqual(rec["pretax_income"], 10_897_000_000.0, places=1)
        self.assertEqual(rec["_provenance"]["pretax_income"], "derived:net_income+tax_expense")
        self.assertEqual(rec["da"], 2_199_000_000.0)

        refs = value_engine.reformulate_statements([rec])
        self.assertFalse(refs[0].abnormal_tax_flag)
        # ADS ratio adjustment divides share count cleanly (e.g., 8 ordinary shares per ADS)
        val_ads = value_engine.compute_valuation_anchor(
            rec, refs[0], {"val": 16_000_000_000.0, "source": "20-F"}, price=100.0, ads_ratio=8.0
        )
        self.assertEqual(val_ads["shares_outstanding"], 2_000_000_000.0)
        self.assertEqual(val_ads["market_cap"], 200_000_000_000.0)

    def test_fmt_ps_subscription_sic_altman_and_skip_quote(self) -> None:
        from unittest import mock

        self.assertEqual(value_engine._fmt_ps(-41.54), "-$41.54")
        self.assertEqual(value_engine._fmt_ps(85.25), "$85.25")
        self.assertEqual(value_engine._fmt_ps(None), "N/A")

        # Software/subscription business carrying hardware SIC 3577 + DefRev > 25% Rev must route to Altman Z''
        yr1 = _make_sample_annual(2025, rev=9_200.0, ni=1_100.0, ocf=3_500.0, cash_st=3_000.0, debt=400.0, equity=7_800.0, ta=20_000.0, tl=12_200.0, ca=6_000.0, cl=5_500.0)
        yr2 = _make_sample_annual(2026, rev=11_480.0, ni=307.0, ocf=4_100.0, cash_st=3_200.0, debt=400.0, equity=27_490.0, ta=45_000.0, tl=17_510.0, ca=7_000.0, cl=6_500.0)
        yr1["deferred_revenue_total"] = 12_700.0
        yr2["deferred_revenue_total"] = 14_750.0
        refs = value_engine.reformulate_statements([yr1, yr2])
        val = value_engine.compute_valuation_anchor(yr2, refs[-1], {"val": 820.0, "source": "test"}, price=500.0)
        forensic = value_engine.compute_forensic_screen([yr1, yr2], refs, val, sic_int=3577)
        self.assertEqual(forensic["altman"]["model"], "Altman Z'' (Non-Manufacturing)")

        # --no-quote / skip_quote=True must never call fetch_market_quote
        sample_facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {"units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 1000.0}]}},
                    "NetIncomeLoss": {"units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 150.0}]}},
                    "Assets": {"units": {"USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 1200.0}]}},
                    "StockholdersEquity": {"units": {"USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 700.0}]}},
                },
                "dei": {},
            }
        }
        sample_subs = {"name": "Test Co", "tickers": ["TEST"], "sic": "7372", "filings": {"recent": {}}}
        with (
            mock.patch.object(value_engine, "resolve_entity", return_value={"ticker": "TEST", "cik10": "0000000001", "cik_int": 1, "title": "Test Co"}),
            mock.patch.object(value_engine, "fetch_submissions", return_value=sample_subs),
            mock.patch.object(value_engine, "fetch_company_facts", return_value=sample_facts),
            mock.patch.object(value_engine, "fetch_market_quote", side_effect=AssertionError("fetch_market_quote should be skipped")),
        ):
            out = value_engine.analyze_ticker("TEST", skip_quote=True, use_cache=False)
        self.assertFalse(out["valuation"]["available"])
        self.assertIn("--no-quote", out["quote_error"])

    def test_enterprise_multiples_vrisky_fade_w_and_buyback_leverage(self) -> None:
        # Positive net debt makes Levered P/E artificially lower than Enterprise P/E + debt-funded buybacks alert
        yr1 = _make_sample_annual(2024, rev=2000.0, ni=200.0, ocf=220.0, cash_st=100.0, debt=1200.0, equity=1000.0, ta=2600.0)
        yr2 = _make_sample_annual(2025, rev=2300.0, ni=240.0, ocf=180.0, cash_st=80.0, debt=1800.0, equity=900.0, ta=3100.0)
        yr2["buybacks"] = 600.0
        yr2["capex"] = 80.0
        yr2["sbc"] = 30.0
        yr2["shares_diluted"] = 112.0
        yr2["shares_basic"] = 100.0
        yr2["convertible_debt"] = 500.0

        refs = value_engine.reformulate_statements([yr1, yr2], required_return_ent=0.08)
        val = value_engine.compute_valuation_anchor(
            yr2,
            refs[-1],
            {"val": 100.0, "source": "test"},
            price=45.0,
            required_return_eq=0.09,
            required_return_ent=0.08,
            gdp_growth=0.04,
            risk_free_rate=0.043,
            hist_rev_cagr=0.15,
        )
        self.assertLess(val["p_e"], val["enterprise_p_e"] * 0.85)
        self.assertIn("Positive net debt", val["leverage_pe_note"])
        self.assertAlmostEqual(val["v_risky_growth"], val["b0"] + val["re1"] / 0.043, places=2)
        fade = val["competitive_fade"]
        self.assertIsNotNone(fade)
        self.assertGreater(fade["w"], 0.0)
        self.assertGreater(fade["half_life_years"], 0.0)

        forensic = value_engine.compute_forensic_screen([yr1, yr2], refs, val, sic_int=3571)
        divs = " | ".join(forensic["divergences"])
        self.assertTrue(forensic["hard_balance_sheet"]["buyback_leverage_flag"])
        self.assertIn("Debt-Funded Buyback", divs)
        self.assertIn("Contingent Dilution Overhang", divs)
        self.assertIn("Convertible Debt Overhang", divs)

    def test_reoi_serial_acquirer_dta_release_and_quant_diagnostics(self) -> None:
        # Serial acquirer: NI +50%, NOA +3x, ReOI falls -> Empire-Building Trap + DTA release + quant diagnostics
        yr1 = _make_sample_annual(
            2023, rev=1000.0, ni=100.0, ocf=120.0, cash_st=50.0, debt=200.0, equity=500.0, ta=900.0
        )
        yr2 = _make_sample_annual(
            2024, rev=1300.0, ni=130.0, ocf=140.0, cash_st=60.0, debt=600.0, equity=650.0, ta=1600.0
        )
        yr3 = _make_sample_annual(
            2025, rev=1600.0, ni=160.0, ocf=110.0, cash_st=40.0, debt=1600.0, equity=750.0, ta=3000.0, pretax=120.0, tax=-40.0
        )
        yr1.update({"accounts_payable": 50.0, "cogs": 600.0, "goodwill": 100.0})
        yr2.update({"accounts_payable": 60.0, "cogs": 780.0, "goodwill": 400.0, "dta_val_allowance": 150.0})
        yr3.update({
            "accounts_payable": 160.0,
            "cogs": 960.0,
            "cfi": -400.0,
            "comprehensive_income": 90.0,
            "aoci": -120.0,
            "goodwill": 900.0,
            "intangibles": 300.0,
            "dta_val_allowance": 60.0,
        })
        refs = value_engine.reformulate_statements([yr1, yr2, yr3], required_return_ent=0.08)
        self.assertIsNone(refs[0].reoi)
        self.assertIsNotNone(refs[1].reoi)
        self.assertLess(refs[2].reoi, refs[1].reoi)

        # Price below book (P/B < 1.0) with high goodwill -> ASC 350 impairment risk; thin ADTV
        val = value_engine.compute_valuation_anchor(yr3, refs[-1], {"val": 100.0, "source": "test"}, price=6.0)
        forensic = value_engine.compute_forensic_screen([yr1, yr2, yr3], refs, val, sic_int=7372)
        divs = " | ".join(forensic["divergences"])
        self.assertIn("Deferred Tax Valuation Allowance Release", divs)
        self.assertIn("Serial-Acquirer / Empire-Building Trap", divs)

        quote = {"adtv_20d_usd": 8_000_000.0, "days_to_liquidate_10m": 12.5, "liquidity_tier": "Thin Liquidity ($5M-$20M ADTV — elevated impact cost)"}
        quant = value_engine.compute_quant_diagnostics([yr1, yr2, yr3], refs, val, quote)
        self.assertTrue(quant["dupont_5_factor"]["available"])
        self.assertTrue(quant["dupont_5_factor"]["tax_windfall_flag"])
        self.assertTrue(quant["cash_conversion_cycle"]["supplier_stretch_flag"])
        self.assertTrue(quant["dual_accruals"]["dual_accruals_flag"])
        self.assertTrue(quant["dirty_surplus"]["dirty_surplus_flag"])
        self.assertTrue(quant["intangibles_and_pension"]["asc350_impairment_risk"])
        self.assertGreaterEqual(len(quant["diagnostic_flags"]), 5)

    def test_employee_count_non_usd_ipo_lockup_vs_seasoned_and_form144(self) -> None:
        from datetime import date, timedelta

        facts = {
            "facts": {
                "us-gaap": {
                    "Revenues": {"units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 1000.0}]}},
                    "NetIncomeLoss": {"units": {"USD": [{"form": "10-K", "start": "2025-01-01", "end": "2025-12-31", "filed": "2026-02-20", "val": 100.0}]}},
                    "Assets": {"units": {"USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 900.0}]}},
                    "StockholdersEquity": {"units": {"USD": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 500.0}]}},
                },
                "dei": {
                    "EntityNumberOfEmployees": {"units": {"pure": [{"form": "10-K", "end": "2025-12-31", "filed": "2026-02-20", "val": 4200.0}]}}
                },
            }
        }
        ext = edgar_client.extract_annual_series(facts, max_years=5)
        self.assertEqual(ext["annual"][0]["employee_count"], 4200.0)
        self.assertEqual(ext["currencies"], ["USD"])

        # Recent IPO (90d ago, no seasoned 10-K > 365d) + Form 144 acceleration + SC 13D
        today = date.today()
        d_90 = (today - timedelta(days=90)).isoformat()
        d_20 = (today - timedelta(days=20)).isoformat()
        subs_ipo = {
            "filings": {
                "recent": {
                    "form": ["144", "144", "144", "144", "SC 13D", "424B4", "S-1", "10-K"],
                    "filingDate": [d_20, d_20, d_20, d_20, d_20, d_90, d_90, d_20],
                    "items": ["", "", "", "", "", "", "", ""],
                    "accessionNumber": [f"acc-{i}" for i in range(8)],
                    "primaryDocument": [f"doc-{i}.htm" for i in range(8)],
                }
            }
        }
        ev_ipo = edgar_client.extract_sec_events(subs_ipo)
        self.assertTrue(ev_ipo["ipo_lockup"]["detected"])
        self.assertTrue(ev_ipo["ipo_lockup"]["lockup_window_alert"])
        self.assertTrue(ev_ipo["ownership_alt_events"]["form144_accel_flag"])
        self.assertEqual(len(ev_ipo["ownership_alt_events"]["sc13d_365d"]), 1)

        # Seasoned issuer (>365d old 10-K) doing secondary 424B4 must NOT trigger IPO lockup
        d_old = (today - timedelta(days=450)).isoformat()
        subs_seasoned = {
            "filings": {
                "recent": {
                    "form": ["424B4", "S-1", "10-K"],
                    "filingDate": [d_90, d_90, d_old],
                    "items": ["", "", ""],
                    "accessionNumber": ["a1", "a2", "a3"],
                    "primaryDocument": ["d1.htm", "d2.htm", "d3.htm"],
                }
            }
        }
        ev_seas = edgar_client.extract_sec_events(subs_seasoned)
        self.assertFalse(ev_seas["ipo_lockup"]["detected"])

    def test_unlevered_anchor_negative_noa_float_and_aeg_trap(self) -> None:
        # 1. Negative NOA float (OI > 0, NOA < 0, B0 <= 0) -> NEGATIVE_NOA_QUALITY_FLOAT, ReOI > OI, positive float value
        yr1 = _make_sample_annual(2024, rev=1000.0, ni=100.0, ocf=180.0, cash_st=600.0, debt=100.0, equity=100.0, ta=900.0)
        yr2 = _make_sample_annual(2025, rev=1050.0, ni=105.0, ocf=190.0, cash_st=650.0, debt=100.0, equity=-20.0, ta=950.0)
        refs = value_engine.reformulate_statements([yr1, yr2], required_return_ent=0.08)
        r1, r2 = refs[0], refs[1]
        self.assertEqual(r2.noa_float_class, "NEGATIVE_NOA_QUALITY_FLOAT")
        self.assertIsNotNone(r2.float_value_created)
        self.assertGreater(r2.float_value_created, 0.0)
        self.assertGreater(r2.reoi, r2.oi)
        self.assertAlmostEqual(r2.operating_assets - r2.operating_liabilities, r2.noa, places=6)

        val = value_engine.compute_valuation_anchor(
            yr2, r2, {"val": 100.0, "source": "test"}, price=35.0,
            required_return_eq=0.09, required_return_ent=0.08,
            prior_rec=yr1, prior_ref=r1,
        )
        # B0 <= 0 disables equity g_implied, but Unlevered No-Growth Anchor works cleanly!
        self.assertIsNone(val["g_implied"])
        self.assertIsNotNone(val["v_no_growth_unlevered_per_share"])
        self.assertGreater(val["v_no_growth_unlevered_per_share"], 0.0)
        # +5% NI growth with $0 dividend at r_E=9% -> cum_div_growth=5% < 9% -> negative AEG below-hurdle trap!
        aeg = val["aeg_analysis"]
        self.assertTrue(aeg["available"])
        self.assertLess(aeg["aeg_latest"], 0.0)
        self.assertTrue(aeg["aeg_below_hurdle_trap"])

        # 2. Good negative FCF (HIGH_RNOA_REINVESTMENT_BURN) vs Liquidation-Boosted FCF + SBC buyback offset
        yr_g1 = _make_sample_annual(2024, rev=1000.0, ni=100.0, ocf=120.0, cash_st=50.0, debt=100.0, equity=300.0, ta=600.0)
        yr_g2 = _make_sample_annual(2025, rev=1300.0, ni=180.0, ocf=90.0, cash_st=20.0, debt=400.0, equity=700.0, ta=1300.0)
        refs_g = value_engine.reformulate_statements([yr_g1, yr_g2], required_return_ent=0.08)
        self.assertEqual(refs_g[-1].fcf_regime, "HIGH_RNOA_REINVESTMENT_BURN")

        yr_l1 = _make_sample_annual(2024, rev=1000.0, ni=100.0, ocf=120.0, cash_st=50.0, debt=100.0, equity=900.0, ta=1200.0)
        yr_l2 = _make_sample_annual(2025, rev=950.0, ni=120.0, ocf=200.0, cash_st=500.0, debt=100.0, equity=950.0, ta=1200.0)
        yr_l2["buybacks"] = 30.0
        yr_l2["sbc"] = 20.0
        yr_l2["shares_diluted"] = 102.0
        refs_l = value_engine.reformulate_statements([yr_l1, yr_l2], required_return_ent=0.08)
        self.assertEqual(refs_l[-1].fcf_regime, "LIQUIDATION_BOOSTED_FCF")
        val_l = value_engine.compute_valuation_anchor(yr_l2, refs_l[-1], {"val": 100.0, "source": "t"}, price=40.0)
        self.assertTrue(val_l["below_bond_floor_flag"])
        forensic_l = value_engine.compute_forensic_screen([yr_l1, yr_l2], refs_l, val_l, sic_int=3571)
        divs_l = " | ".join(forensic_l["divergences"])
        self.assertTrue(forensic_l["hard_balance_sheet"]["buyback_offset_only_flag"])
        self.assertIn("SBC Dilution Absorption", divs_l)
        self.assertIn("Asset-Liquidation Boosted FCF", divs_l)

    def test_quant_piotroski_liquidity_dol_refi_cliff_and_tail_risk(self) -> None:
        # High quality value company -> Piotroski >= 7 + DOL + Refinancing Cliff
        yr1 = _make_sample_annual(
            2024, rev=1000.0, ni=80.0, ocf=70.0, cash_st=50.0, debt=900.0, equity=400.0,
            ca=200.0, cl=150.0, ta=1500.0, gp=400.0, da=50.0, int_exp=18.0, pretax=100.0, tax=20.0,
        )
        yr2 = _make_sample_annual(
            2025, rev=1200.0, ni=130.0, ocf=160.0, cash_st=90.0, debt=800.0, equity=530.0,
            ca=300.0, cl=140.0, ta=1550.0, gp=540.0, da=60.0, int_exp=17.0, pretax=162.5, tax=32.5,
        )
        yr2["capex"] = 30.0  # CapEx/D&A = 0.50x < 0.70 -> underinvestment flag
        yr2["dividends_paid"] = -40.0
        yr2["buybacks"] = 60.0
        yr2["equity_issuance"] = 10.0

        refs = value_engine.reformulate_statements([yr1, yr2])
        val = value_engine.compute_valuation_anchor(
            yr2, refs[-1], {"val": 100.0, "source": "t"}, price=15.0, risk_free_rate=0.045,
        )
        # Mock 6M closes with a clear drawdown & negative skewness for quote tail risk
        closes = [100.0 + (i % 4) * 1.5 for i in range(25)] + [85.0, 82.0, 90.0, 88.0, 92.0]
        vols = [1_000_000.0] * len(closes)
        mock_json = {
            "chart": {
                "result": [
                    {
                        "meta": {"regularMarketPrice": 92.0, "fiftyTwoWeekHigh": 104.5, "fiftyTwoWeekLow": 82.0, "symbol": "TEST"},
                        "indicators": {"quote": [{"close": closes, "volume": vols}]},
                    }
                ]
            }
        }
        from unittest import mock
        import json
        with mock.patch.object(edgar_client, "_http_get_bytes", return_value=json.dumps(mock_json).encode("utf-8")):
            q_live = edgar_client.fetch_market_quote("TEST", use_cache=False)

        self.assertLess(q_live["max_drawdown_6m"], -0.15)
        self.assertIsNotNone(q_live["downside_vol_ann"])
        self.assertIsNotNone(q_live["daily_skewness"])
        self.assertLess(q_live["hist_cvar_95_daily"], 0.0)

        quant = value_engine.compute_quant_diagnostics([yr1, yr2], refs, val, q_live)
        self.assertGreaterEqual(quant["piotroski_f_score"]["score"], 8)
        self.assertAlmostEqual(quant["operating_financial_leverage"]["dol"], 1.0, places=3)
        self.assertTrue(quant["credit_and_refinancing"]["underinvestment_flag"])
        self.assertTrue(quant["credit_and_refinancing"]["refi_cliff_flag"])
        self.assertAlmostEqual(quant["shareholder_yield_and_justified"]["net_shareholder_yield"], (40.0 + 60.0 - 10.0) / 1500.0, places=4)
        self.assertEqual(quant["liquidity_and_erp"]["max_drawdown_6m"], q_live["max_drawdown_6m"])


if __name__ == "__main__":
    unittest.main()
