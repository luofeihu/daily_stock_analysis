# -*- coding: utf-8 -*-
"""Deterministic sector research tests; all inputs are synthetic."""
import copy
import io
import json
import tempfile
from pathlib import Path
import subprocess
import sys
import unittest

from src.sector_research import analyze, member_from_daily_bar, ResearchUnavailable, import_standard_daily_bars

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "docs" / "examples" / "sector_research.synthetic.json"


class SectorResearchTests(unittest.TestCase):
    def setUp(self):
        self.payload = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_spend_and_revenue_bridge(self):
        scenario = analyze(self.payload)["scenarios"][0]
        self.assertEqual(scenario["status"], "estimated")
        self.assertEqual(scenario["baseline_spend"], 8_000_000)
        self.assertEqual(scenario["scenario_spend"], 12_150_000)
        self.assertEqual(scenario["incremental_spend"], 4_150_000)
        company = scenario["companies"][0]
        self.assertAlmostEqual(company["baseline_revenue"], 384_000)
        self.assertAlmostEqual(company["scenario_revenue"], 880_267.5)
        self.assertAlmostEqual(company["incremental_revenue"], 496_267.5)
        self.assertAlmostEqual(scenario["company_totals"][0]["incremental_revenue"], 496_267.5)

    def test_market_roles_and_etf_bridge(self):
        market = analyze(self.payload)["market"]
        self.assertEqual(market["stage"], "expansion_candidate")
        self.assertAlmostEqual(market["turnover_share_ratio"], (70 / 1200) / (40 / 1000))
        self.assertAlmostEqual(market["current"]["breadth"], 1.0)
        self.assertEqual(market["candidates"][0]["role"], "persistent_strength_candidate")
        self.assertEqual(market["candidates"][1]["role"], "relay_strength_candidate")
        etf = market["etfs"][0]
        self.assertAlmostEqual(etf["aum_change"], 80)
        self.assertAlmostEqual(etf["nav_effect"], 200)
        self.assertAlmostEqual(etf["share_effect_at_end_nav"], -120)
        self.assertLess(etf["share_change"], 0)

    def test_future_source_does_not_leak_value_or_description(self):
        self.payload["evidence"][5]["published_at"] = "2025-01-08T08:00:00+08:00"
        event = analyze(self.payload)["events"][0]
        self.assertEqual(event["status"], "missing")
        self.assertNotIn("description", event)
        self.assertNotIn("reported_stage", event)
        self.assertNotIn("source", event["evidence"])

    def test_future_market_publication_suppresses_stage(self):
        self.payload["evidence"][2]["published_at"] = "2025-01-08T08:00:00+08:00"
        report = analyze(self.payload)["market"]
        self.assertEqual(report["status"], "missing")
        self.assertNotIn("stage", report)

    def test_incomplete_cohort_is_not_zero(self):
        self.payload["market"]["current"]["members"].pop()
        self.assertEqual(analyze(self.payload)["market"]["status"], "missing")

    def test_cohort_announced_after_prior_close_is_not_valid(self):
        self.payload["evidence"][0]["published_at"] = "2025-01-07T08:00:00+08:00"
        self.assertNotIn("stage", analyze(self.payload)["market"])

    def test_partial_session_and_stale_session_rejected(self):
        other = copy.deepcopy(self.payload)
        self.payload["market"]["current"]["full_session"] = False
        self.assertNotIn("stage", analyze(self.payload)["market"])
        other["market"]["expected_current_close"] = "2025-01-08T15:00:00+08:00"
        self.assertEqual(analyze(other)["market"]["status"], "stale")

    def test_missing_etf_does_not_change_turnover_stage(self):
        self.payload["evidence"][-1]["status"] = "fetch_failed"
        market = analyze(self.payload)["market"]
        self.assertEqual(market["stage"], "expansion_candidate")
        self.assertEqual(market["etfs"][0]["status"], "fetch_failed")
        self.assertNotIn("aum_change", market["etfs"][0])

    def test_estimated_secondary_market_never_claims_primary(self):
        self.payload["evidence"][2]["source_type"] = "secondary"
        self.assertEqual(analyze(self.payload)["market"]["status"], "estimated")
        self.payload["evidence"][2]["source_type"] = "assumption"
        self.assertNotIn("stage", analyze(self.payload)["market"])

    def test_secondary_event_retains_claim_not_confirmation(self):
        self.payload["evidence"][5]["source_type"] = "secondary"
        event = analyze(self.payload)["events"][0]
        self.assertEqual(event["status"], "estimated")
        self.assertFalse(event["primary_supported"])

    def test_missing_scenario_evidence_does_not_invent_spend(self):
        self.payload["evidence"][4]["status"] = "stale"
        scenario = analyze(self.payload)["scenarios"][0]
        self.assertEqual(scenario["status"], "stale")
        self.assertNotIn("incremental_spend", scenario)

    def test_missing_company_evidence_keeps_industry_and_not_company_forecast(self):
        company = self.payload["scenarios"][0]["companies"][0]
        company["baseline_evidence_id"] = "unknown"
        scenario = analyze(self.payload)["scenarios"][0]
        self.assertEqual(scenario["incremental_spend"], 4_150_000)
        self.assertIsNone(scenario["company_totals"][0]["incremental_revenue"])

    def test_duplicate_projects_and_overallocation_fail_fast(self):
        other = copy.deepcopy(self.payload)
        project = self.payload["scenarios"][0]["projects"][0]
        self.payload["scenarios"][0]["projects"].append(project)
        with self.assertRaisesRegex(ValueError, "duplicated"):
            analyze(self.payload)
        company = other["scenarios"][0]["companies"][0]
        company["scenario_value_share"] = 1
        company["scenario_supplier_share"] = 1
        other["scenarios"][0]["companies"].append(dict(company, company_id="OTHER"))
        with self.assertRaisesRegex(ValueError, "exceed"):
            analyze(other)

    def test_invalid_numeric_and_basis_rejected(self):
        other = copy.deepcopy(self.payload)
        self.payload["market"]["current"]["market_turnover"] = float("nan")
        with self.assertRaises(ValueError):
            analyze(self.payload)
        other["market"]["current"]["universe"] = "different market"
        with self.assertRaisesRegex(ValueError, "snapshot universe"):
            analyze(other)

    def test_newer_primary_stage_can_regress_and_conflict(self):
        original = self.payload["events"][0]
        e = dict(self.payload["evidence"][5], id="later", observed_at="2025-01-06T12:00:00+08:00",
                 published_at="2025-01-06T12:00:00+08:00")
        self.payload["evidence"].append(e)
        self.payload["events"].append(dict(original, id="downgrade", commercial_stage="C1", evidence_id="later"))
        result = analyze(self.payload)["project_progress"][0]
        self.assertEqual(result["latest_primary_stage"], "C1")
        self.assertEqual(result["observed_event_count"], 2)
        self.payload["events"].append(dict(original, id="conflicting", commercial_stage="C3", evidence_id="later"))
        result = analyze(self.payload)["project_progress"][0]
        self.assertIsNone(result["latest_primary_stage"])
        self.assertEqual(result["status"], "partial")

    def test_standard_provider_daily_bar_conversion(self):
        entry = member_from_daily_bar(
            "DEMO", {"date": "2025-01-07", "amount": 5.5, "volume": 100, "pct_chg": 2},
            session_close="2025-01-07T15:00:00+08:00", amount_multiplier=10_000)
        self.assertEqual(entry, {"code": "DEMO", "turnover": 55_000, "return": 0.02})
        with self.assertRaises(ResearchUnavailable):
            member_from_daily_bar("DEMO", {"date": "2025-01-06", "amount": 1, "pct_chg": 2},
                                  session_close="2025-01-07T15:00:00+08:00", amount_multiplier=1)

    def standard_csv(self):
        header = "code,date,amount,pct_chg,amount_status,return_status,evidence_id"
        lines = [header]
        for key in ("prior", "current"):
            snap = self.payload["market"][key]
            for member in snap["members"]:
                lines.append(f'{member["code"]},{snap["session_close"][:10]},{member["turnover"]},'
                             f'{member["return"] * 100},available,available,{snap["evidence_id"]}')
        return "\n".join(lines) + "\n"

    def test_daily_csv_actual_amount_import(self):
        data = self.standard_csv()
        imported = import_standard_daily_bars(self.payload, io.StringIO(data), amount_multiplier=1)
        actual = analyze(imported)["market"]
        self.assertEqual(actual["daily_bar_import"]["imported_rows"], 6)
        self.assertEqual(actual["stage"], "expansion_candidate")
        self.assertAlmostEqual(actual["turnover_share_ratio"], analyze(self.payload)["market"]["turnover_share_ratio"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "daily.csv"
            path.write_text(data)
            run = subprocess.run([sys.executable, "main.py", "sector-research", str(FIXTURE),
                                  "--daily-bars", str(path), "--amount-multiplier", "1"],
                                 cwd=ROOT, check=True, capture_output=True, text=True)
            self.assertEqual(json.loads(run.stdout)["market"], actual)

    def test_daily_csv_excludes_imputed_and_untimed_bars(self):
        data = self.standard_csv().replace("available,available,current", "estimated,available,current", 1)
        imported = import_standard_daily_bars(self.payload, io.StringIO(data), amount_multiplier=1)
        actual = analyze(imported)["market"]
        self.assertEqual(actual["status"], "missing")
        self.assertNotIn("stage", actual)
        self.assertEqual(actual["daily_bar_import"]["imported_rows"], 5)
        self.assertEqual(actual["daily_bar_import"]["excluded"][0]["reason"], "amount or return not observed")
        data = self.standard_csv().replace("available,available,current", "available,available,wrong-batch", 1)
        actual = analyze(import_standard_daily_bars(self.payload, io.StringIO(data), amount_multiplier=1))["market"]
        self.assertEqual(actual["daily_bar_import"]["excluded"][0]["reason"], "evidence batch mismatch")

    def test_daily_csv_duplicate_rows_rejected(self):
        data = self.standard_csv()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            import_standard_daily_bars(self.payload, io.StringIO(data + data.splitlines()[1] + "\n"),
                                       amount_multiplier=1)

    def retrospective_payload(self):
        self.payload["market"]["cohort"]["selection_mode"] = "retrospective_sample"
        selection = self.payload["evidence"][0]
        selection["source_type"] = "assumption"
        selection["status"] = "estimated"
        selection["observed_at"] = self.payload["as_of"]
        selection["published_at"] = self.payload["as_of"]
        return self.payload

    def test_retrospective_sample_metrics_not_historical_signal(self):
        payload = self.retrospective_payload()
        market = analyze(payload)["market"]
        self.assertEqual(market["status"], "estimated")
        self.assertEqual(market["stage"], "retrospective_observation_only")
        self.assertEqual(market["cohort_selection_mode"], "retrospective_sample")
        self.assertEqual(market["current"]["turnover"], 70)
        self.assertTrue(all(row["role"] == "not_evaluated_retrospective_sample" for row in market["candidates"]))
        # An invalid or absent market observation is not repaired by the sample mode.
        payload["market"]["current"]["members"].pop()
        self.assertNotIn("stage", analyze(payload)["market"])

    def test_retrospective_requires_explicit_assumption(self):
        self.payload["market"]["cohort"]["selection_mode"] = "retrospective_sample"
        with self.assertRaisesRegex(ValueError, "assumption evidence"):
            analyze(self.payload)

    def test_strict_cli_health_exit_retains_diagnostic_json(self):
        good = subprocess.run([sys.executable, "main.py", "sector-research", str(FIXTURE),
                               "--require-point-in-time-market"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(good.returncode, 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "replay.json"
            path.write_text(json.dumps(self.retrospective_payload()))
            replay = subprocess.run([sys.executable, "main.py", "sector-research", str(path),
                                     "--require-point-in-time-market"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(replay.returncode, 3)
            self.assertEqual(json.loads(replay.stdout)["market"]["stage"], "retrospective_observation_only")
            self.payload["market"]["current"]["members"].pop()
            path.write_text(json.dumps(self.payload))
            missing = subprocess.run([sys.executable, "main.py", "sector-research", str(path),
                                      "--require-point-in-time-market"], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(missing.returncode, 3)
            self.assertEqual(json.loads(missing.stdout)["market"]["status"], "missing")

    def test_cli_entry_point(self):
        p = subprocess.run(
            [sys.executable, "-m", "src.sector_research", str(FIXTURE)],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(p.stdout), analyze(self.payload))
        entrypoint = subprocess.run(
            [sys.executable, "main.py", "sector-research", str(FIXTURE)],
            cwd=ROOT, check=True, capture_output=True, text=True,
        )
        self.assertEqual(json.loads(entrypoint.stdout), json.loads(p.stdout))


if __name__ == "__main__":
    unittest.main()
