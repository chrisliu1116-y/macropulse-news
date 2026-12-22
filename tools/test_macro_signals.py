#!/usr/bin/env python3
"""
test_macro_signals.py — macro_signals.py 离线单元测试与降级回归测试
用法：
  python3 test_macro_signals.py          # 纯离线单测（不发网络请求）
  python3 test_macro_signals.py --live   # 附加一次真实外网冒烟测试
"""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timezone

import macro_signals as ms


class TestMacroSignalsOffline(unittest.TestCase):
    def test_normal_aggregation_and_prompt_format(self) -> None:
        now = datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)

        def mock_fetcher(url: str, timeout: float = 8.0):
            if "fredgraph.csv?id=T10Y2Y" in url:
                return 200, "text/csv", "observation_date,T10Y2Y\n2026-12-18,0.17\n2026-12-19,.\n2026-12-21,0.16\n"
            if "fredgraph.csv?id=BAMLH0A0HYM2" in url:
                return 200, "text/csv", "observation_date,BAMLH0A0HYM2\n2026-12-17,3.71\n2026-12-18,3.65\n"
            if "fredgraph.csv" in url:
                return 200, "text/csv", "observation_date,VAL\n2026-12-17,2.14\n2026-12-18,2.15\n"
            if "series_ticker=KXFEDDECISION" in url:
                return 200, "application/json", json.dumps(
                    {
                        "events": [
                            {
                                "event_ticker": "KXFEDDECISION-27JAN",
                                "title": "Fed decision in Jan 2027?",
                                "sub_title": "On Jan 27, 2027",
                                "markets": [
                                    {"ticker": "M1", "yes_sub_title": "Hike 25bps", "yes_bid_dollars": "0.83", "yes_ask_dollars": "0.84", "volume_fp": "1900000"},
                                    {"ticker": "M2", "yes_sub_title": "Hike 0bps", "yes_bid_dollars": "0.15", "yes_ask_dollars": "0.16", "volume_fp": "1400000"},
                                    {"ticker": "M3", "yes_sub_title": "Cut 25bps", "yes_bid_dollars": "0.00", "yes_ask_dollars": "0.005", "volume_fp": "100"},
                                ],
                            }
                        ]
                    }
                )
            if "series_ticker=KXRECSSNBER" in url:
                return 200, "application/json", json.dumps(
                    {
                        "events": [
                            {
                                "event_ticker": "KXRECSSNBER-27",
                                "title": "Recession in 2027?",
                                "markets": [{"yes_bid_dollars": "0.24", "yes_ask_dollars": "0.26"}],
                            }
                        ]
                    }
                )
            if "ff_calendar_thisweek.json" in url:
                return 200, "application/json", json.dumps(
                    [
                        {"title": "Core PCE Price Index m/m", "country": "USD", "date": "2026-12-23T08:30:00-05:00", "impact": "High", "forecast": "0.2%", "previous": "0.3%"},
                        {"title": "Minor AUD Data", "country": "AUD", "date": "2026-12-23T08:30:00-05:00", "impact": "High", "forecast": "1%", "previous": "1%"},
                    ]
                )
            if "alternative.me/fng" in url:
                return 200, "application/json", json.dumps(
                    {
                        "data": [
                            {"value": "12", "value_classification": "Extreme Fear"},
                            {"value": "14", "value_classification": "Extreme Fear"},
                            {"value": "25", "value_classification": "Extreme Fear"},
                        ]
                    }
                )
            raise RuntimeError(f"unexpected url: {url}")

        res = ms.collect_macro_signals(fetcher=mock_fetcher, now_utc=now)
        self.assertEqual(set(res["sources_ok"]), {"fred", "kalshi", "calendar", "crypto_fng"})
        self.assertEqual(res["sources_failed"], {})
        self.assertAlmostEqual(res["fred"]["items"]["T10Y2Y"]["value"], 0.16)
        self.assertAlmostEqual(res["fred"]["items"]["T10Y2Y"]["delta"], -0.01)
        self.assertEqual(res["kalshi"]["fed_decision"]["outcomes"][0]["prob_pct"], 83.5)
        self.assertEqual(len(res["calendar"]["events"]), 1)  # AUD filtered out
        self.assertEqual(res["sentiment"]["value"], 12)
        self.assertIn("美联储下一次议息定价", res["prompt_block"])
        self.assertIn("Core PCE Price Index m/m", res["prompt_block"])
        self.assertLess(len(res["prompt_block"]), 1200)

    def test_calendar_rate_limit_html_degrades_gracefully(self) -> None:
        now = datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)

        def mock_fetcher(url: str, timeout: float = 8.0):
            if "ff_calendar_thisweek.json" in url:
                return 200, "text/html", "<!DOCTYPE html><html><body>Request Denied</body></html>"
            raise TimeoutError("simulated timeout")

        res = ms.collect_macro_signals(fetcher=mock_fetcher, now_utc=now)
        self.assertEqual(res["sources_ok"], [])
        self.assertIn("calendar", res["sources_failed"])
        self.assertIn("calendar_rate_limited", res["sources_failed"]["calendar"])
        self.assertEqual(res["prompt_block"], "")


if __name__ == "__main__":
    live = "--live" in sys.argv
    if live:
        sys.argv.remove("--live")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestMacroSignalsOffline)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if not result.wasSuccessful():
        sys.exit(1)

    if live:
        print("\n=== LIVE SMOKE TEST ===")
        out = ms.collect_macro_signals(timeout=10.0)
        print("sources_ok:", out["sources_ok"])
        print("sources_failed:", out["sources_failed"])
        print("\n--- PROMPT BLOCK ---")
        print(out["prompt_block"])
        assert len(out["sources_ok"]) >= 3, f"Expected >=3 live sources ok, got {out['sources_ok']}"
        print("\n[LIVE SMOKE TEST PASSED]")