"""Offline unit tests for zero-key, entity-disambiguated public Alt-Data connectors."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skills" / "edgar-xray" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import alt_data  # noqa: E402


class TestAltData(unittest.TestCase):
    def test_normalization_and_ambiguity_guard(self) -> None:
        self.assertEqual(alt_data.normalize_company_name("PALANTIR TECHNOLOGIES INC."), "Palantir Technologies")
        self.assertEqual(alt_data.normalize_company_name("Broadcom Inc."), "Broadcom")
        self.assertEqual(alt_data.normalize_company_name("JPMORGAN CHASE & CO"), "Jpmorgan Chase")
        self.assertTrue(alt_data.is_ambiguous_query("Apple"))
        self.assertTrue(alt_data.is_ambiguous_query("Block"))
        self.assertTrue(alt_data.is_ambiguous_query("Target"))
        self.assertFalse(alt_data.is_ambiguous_query("Palantir Technologies"))
        self.assertFalse(alt_data.is_ambiguous_query("Palo Alto Networks"))

    def test_usaspending_yoy_and_timeout_fallback(self) -> None:
        fake_resp = {
            "results": [
                {"time_period": {"fiscal_year": "2024"}, "aggregated_amount": 100_000_000.0},
                {"time_period": {"fiscal_year": "2025"}, "aggregated_amount": 60_000_000.0},
            ]
        }
        with mock.patch.object(alt_data, "_alt_http_json", return_value=fake_resp):
            res = alt_data.fetch_usaspending_contracts("PALANTIR TECHNOLOGIES INC.", 7372, use_cache=False)
        self.assertTrue(res["available"])
        self.assertAlmostEqual(res["yoy_pct"], -0.40, places=4)
        self.assertTrue(res["flag"])
        self.assertEqual(res["query"], "PALANTIR TECHNOLOGIES")

        # Out-of-scope SIC skipped cleanly
        sk = alt_data.fetch_usaspending_contracts("MCDONALDS CORP", 5812, use_cache=False)
        self.assertFalse(sk["available"])
        self.assertTrue(sk["skipped"])

        # Network timeout degrades gracefully
        with mock.patch.object(alt_data, "_alt_http_json", side_effect=TimeoutError("timed out")):
            err_res = alt_data.fetch_usaspending_contracts("PALANTIR TECHNOLOGIES INC.", 7372, use_cache=False)
        self.assertFalse(err_res["available"])
        self.assertIn("timed out", err_res["reason"])

    def test_wikipedia_verification_and_hn_collision_blocking(self) -> None:
        # 18 months of views: prior yr 3M avg = 100k, latest 3M avg = 60k -> -40% YoY flag
        items = [{"views": 100_000} for _ in range(12)] + [{"views": 60_000} for _ in range(6)]
        search_resp = {
            "query": {
                "search": [
                    {"title": "Duolingo", "snippet": "Duolingo, Inc. is an American educational technology company."}
                ]
            }
        }
        with mock.patch.object(alt_data, "_alt_http_json", side_effect=[search_resp, {"items": items}]):
            w_res = alt_data.fetch_wikipedia_attention("Duolingo, Inc.", "DUOL", use_cache=False)
        self.assertTrue(w_res["available"])
        self.assertEqual(w_res["article_title"], "Duolingo")
        self.assertAlmostEqual(w_res["yoy_pct"], -0.40, places=4)
        self.assertTrue(w_res["flag"])

        # Non-corporate unrelated wiki hit rejected
        bad_search = {"query": {"search": [{"title": "RandomFruit", "snippet": "Botanical tree species."}]}}
        with mock.patch.object(alt_data, "_alt_http_json", return_value=bad_search):
            w_bad = alt_data.fetch_wikipedia_attention("RandomFruit Corp", "RFRT", use_cache=False)
        self.assertFalse(w_bad["available"])

        # Generic single-word Apple Inc. skipped cleanly on HN Algolia
        hn_apple = alt_data.fetch_hn_developer_mindshare("Apple Inc.", "AAPL", 3571, use_cache=False)
        self.assertFalse(hn_apple["available"])
        self.assertTrue(hn_apple["skipped_ambiguous"])

        # Snowflake HN drop flagged cleanly
        with mock.patch.object(
            alt_data,
            "_alt_http_json",
            side_effect=[{"nbHits": 15, "hits": [{"title": "Snowflake update", "created_at": "2026-11-01"}]}, {"nbHits": 40, "hits": []}],
        ):
            hn_snow = alt_data.fetch_hn_developer_mindshare("SNOWFLAKE INC.", "SNOW", 7372, use_cache=False)
        self.assertTrue(hn_snow["available"])
        self.assertAlmostEqual(hn_snow["delta_pct"], -0.625, places=4)
        self.assertTrue(hn_snow["flag"])

    def test_cfpb_complaints_and_fda_clinical_trials(self) -> None:
        with mock.patch.object(
            alt_data,
            "_alt_http_json",
            side_effect=[{"hits": {"total": {"value": 300}}}, {"hits": {"total": {"value": 150}}}],
        ):
            cfpb = alt_data.fetch_cfpb_complaints("JPMORGAN CHASE & CO", 6021, use_cache=False)
        self.assertTrue(cfpb["available"])
        self.assertAlmostEqual(cfpb["half_over_half_pct"], 1.0, places=4)
        self.assertTrue(cfpb["flag"])

        # ClinicalTrials=45 + OpenFDA HTTP 404 (0 recalls cleanly handled)
        import urllib.error

        not_found = urllib.error.HTTPError("https://api.fda.gov/test", 404, "Not Found", {}, None)
        with mock.patch.object(
            alt_data,
            "_alt_http_json",
            side_effect=[{"totalCount": 45}, {"meta": {"results": {"total": 2}}}, not_found],
        ):
            med = alt_data.fetch_fda_and_trials("Eli Lilly & Co", 2834, use_cache=False)
        self.assertTrue(med["available"])
        self.assertEqual(med["recruiting_trials_count"], 45)
        self.assertEqual(med["fda_recalls_total"], 2)
        self.assertFalse(med["flag"])

    def test_sec_alt_summary_and_orchestrator(self) -> None:
        sec_events = {
            "ownership_alt_events": {"form144_90d": 6, "form144_prior_275d": 2, "form144_365d": 8, "form144_accel_flag": True, "form144_recent": [], "sc13d_365d": [{"date": "2026-10-01"}], "sc13g_365d_count": 3},
            "ipo_lockup": {"detected": True, "ipo_date": "2026-07-01", "days_since_ipo": 150, "est_lockup_expiry": "2026-12-28", "lockup_window_alert": True},
        }
        out = alt_data.collect_public_alt_data(
            {"ticker": "TEST", "name": "TEST CORP", "sic_int": 7372, "cik10": "0000000001"},
            sec_events,
            {"adtv_20d_usd": 12_000_000.0, "days_to_liquidate_10m": 8.3, "liquidity_tier": "Thin"},
            skip_external=True,
        )
        self.assertGreaterEqual(len(out["active_alt_flags"]), 3)


if __name__ == "__main__":
    unittest.main()
