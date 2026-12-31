# -*- coding: utf-8 -*-
"""Existing-provider normalization integration (no network; synthetic OHLCV)."""
import io
import json
from pathlib import Path
import unittest

from src.sector_research import analyze, import_standard_daily_bars

try:
    import pandas as pd
    from data_provider.baostock_fetcher import BaostockFetcher
except ImportError:
    pd = None

FIXTURE = Path(__file__).resolve().parents[1] / "docs" / "examples" / "sector_research.synthetic.json"


@unittest.skipIf(pd is None, "DSA provider dependencies not installed")
class SectorResearchProviderImportTests(unittest.TestCase):
    def test_existing_baostock_normalizer_into_sector_csv(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        rows = []
        for code in payload["market"]["cohort"]["members"]:
            raw = []
            for key in ("prior", "current"):
                snapshot = payload["market"][key]
                member = next(r for r in snapshot["members"] if r["code"] == code)
                raw.append({"date": snapshot["session_close"][:10], "open": "10", "high": "11",
                            "low": "9", "close": "10", "volume": "100",
                            "amount": str(member["turnover"]), "pctChg": str(member["return"] * 100)})
            # Call the real existing normalization implementation, not a mock.
            standard = BaostockFetcher()._normalize_data(pd.DataFrame(raw), code)
            standard["amount_status"] = "available"
            standard["return_status"] = "available"
            standard["evidence_id"] = ["prior", "current"]
            rows.append(standard)
        csv_data = pd.concat(rows, ignore_index=True).to_csv(index=False)
        report = analyze(import_standard_daily_bars(payload, io.StringIO(csv_data), amount_multiplier=1))
        self.assertEqual(report["market"]["daily_bar_import"]["imported_rows"], 6)
        self.assertEqual(report["market"]["stage"], "expansion_candidate")
        self.assertAlmostEqual(report["market"]["current"]["turnover"], 70)
        self.assertAlmostEqual(report["market"]["current"]["breadth"], 1)
