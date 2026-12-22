#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_macro_calendar.py — macro_calendar.py 离线单测 + 可选实网冒烟

用法：
  python3 tools/test_macro_calendar.py         # 纯离线单测（不发任何网络请求）
  python3 tools/test_macro_calendar.py --live  # 附加一次实网拉取 + 打印 data/macro_calendar.json
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import macro_calendar as mc  # noqa: E402

NOW = datetime(2026, 12, 22, 13, 0, 0, tzinfo=timezone.utc)


def _ev(title, country, impact, iso, forecast="", previous=""):
    return {"title": title, "country": country, "impact": impact,
            "date": iso, "forecast": forecast, "previous": previous}


def _fetcher_returning(rows, calls=None):
    def _f(url, timeout=8.0, ua=None):
        if calls is not None:
            calls.append((url, timeout))
        return 200, "application/json", json.dumps(rows)
    return _f


class MacroCalendarTest(unittest.TestCase):
    def test_constants_and_defaults(self):
        self.assertEqual(mc.FF_CALENDAR_URL,
                         "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
        self.assertEqual(mc.DEFAULT_TIMEOUT, 8.0)
        self.assertEqual(mc.HORIZON_HOURS, 72)
        self.assertEqual(mc.CACHE_MAX_AGE_SEC, 55 * 60)
        self.assertEqual(mc.MAX_EVENTS, 3)

    def test_title_zh_mapping(self):
        cases = {
            "Core PCE Price Index m/m": "核心PCE物价指数(月率)",
            "Final GDP q/q": "美国GDP终值(季率)",
            "CPI m/m": "美国CPI(月率)",
            "Non-Farm Employment Change": "美国非农就业",
            "Unemployment Rate": "美国失业率",
            "BOJ Gov Ueda Speaks": "日本央行行长植田讲话",
            "FOMC Statement": "美联储FOMC声明",
            "Federal Funds Rate": "美联储联邦基金利率决议",
            "BOJ Gov Someone Else Speaks": "日本央行行长讲话",
            "Fed Chair Anyone Speaks": "美联储主席讲话",
            "Totally Unknown Event": "Totally Unknown Event",
        }
        for en, zh in cases.items():
            self.assertEqual(mc.title_zh(en), zh, en)

    def test_usd_high_selection_window_sort_limit_and_fields(self):
        raw = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
            _ev("10-y Bond Auction", "USD", "High", "2026-12-23T18:00:00Z", "4.10%", "4.05%"),
            _ev("30-y Bond Auction", "USD", "High", "2026-12-24T18:00:00Z", "4.50%", "4.55%"),  # 第4条被截断
            _ev("CB Consumer Confidence", "USD", "Medium", "2026-12-22T15:00:00Z", "101.6", "103.3"),
            _ev("Expired High", "USD", "High", "2026-12-22T12:00:00Z"),  # 已过期
            _ev("Too Far High", "USD", "High", "2026-12-25T14:00:00Z"),  # 超出 72h
            _ev("BOJ Gov Ueda Speaks", "JPY", "High", "2026-12-24T01:05:00Z"),  # USD High>=2 不补位
        ]
        out = mc.select_events(raw, now_utc=NOW)
        self.assertEqual([x["title_en"] for x in out],
                         ["Core PCE Price Index m/m", "Final GDP q/q", "10-y Bond Auction"])
        first = out[0]
        self.assertEqual(set(first.keys()), {"title_en", "title_zh", "country", "impact",
                                             "ts_ms", "bjt_label", "forecast", "previous"})
        self.assertEqual(first["title_zh"], "核心PCE物价指数(月率)")
        self.assertEqual(first["bjt_label"], "12-23 21:30 北京时间")
        expect_ms = int(datetime(2026, 12, 23, 13, 30, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertEqual(first["ts_ms"], expect_ms)
        self.assertEqual(first["country"], "USD")
        self.assertEqual(first["impact"], "High")
        self.assertEqual(first["forecast"], "0.2%")
        self.assertEqual(first["previous"], "0.3%")
        # 时间升序
        self.assertEqual([x["ts_ms"] for x in out], sorted(x["ts_ms"] for x in out))

    def test_supplement_when_usd_high_less_than_two(self):
        raw = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP Price Index q/q", "USD", "Medium", "2026-12-23T13:30:00Z"),
            _ev("CPI Flash Estimate y/y", "EUR", "High", "2026-12-23T10:00:00Z", "2.1%", "2.0%"),
            _ev("German Final GDP q/q", "EUR", "High", "2026-12-23T07:00:00Z"),  # 非央行/CPI，不补
            _ev("BOJ Gov Ueda Speaks", "JPY", "High", "2026-12-24T01:05:00Z"),  # 央行，补
            _ev("Tokyo Core CPI y/y", "JPY", "Medium", "2026-12-24T23:30:00Z"),  # Medium，不补
            _ev("CNY CPI y/y", "CNY", "High", "2026-12-24T01:30:00Z", "0.5%", "0.2%"),  # CPI，但超上限
            _ev("ECB Rate Decision", "EUR", "High", "2026-12-25T14:00:00Z"),  # 超 72h
        ]
        out = mc.select_events(raw, now_utc=NOW)
        self.assertEqual([x["title_en"] for x in out],
                         ["CPI Flash Estimate y/y", "Core PCE Price Index m/m", "BOJ Gov Ueda Speaks"])
        self.assertEqual(out[0]["title_zh"], "欧元区CPI初值(年率)")
        self.assertEqual(out[2]["title_zh"], "日本央行行长植田讲话")
        self.assertEqual(out[2]["bjt_label"], "12-24 09:05 北京时间")

    def test_supplement_only_when_zero_or_one_usd(self):
        raw = [
            _ev("ECB Rate Decision", "EUR", "High", "2026-12-23T12:15:00Z"),
            _ev("CNY CPI y/y", "CNY", "High", "2026-12-23T01:30:00Z"),
            _ev("BOJ Policy Rate", "JPY", "High", "2026-12-24T03:00:00Z"),
            _ev("Some USD Medium", "USD", "Medium", "2026-12-23T14:00:00Z"),
        ]
        out = mc.select_events(raw, now_utc=NOW)
        self.assertEqual([x["title_en"] for x in out],
                         ["CNY CPI y/y", "ECB Rate Decision", "BOJ Policy Rate"])

    def test_html_rate_limit_intercept(self):
        def bad_fetcher(url, timeout=8.0, ua=None):
            return 200, "text/html", "\n  <html><body>Request Denied</body></html>"
        with self.assertRaises(RuntimeError) as cm:
            mc.fetch_raw_calendar(timeout=8.0, fetcher=bad_fetcher)
        self.assertIn("calendar_rate_limited", str(cm.exception))

        def denied_fetcher(url, timeout=8.0, ua=None):
            return 200, "text/plain", "Request Denied by upstream"
        with self.assertRaises(RuntimeError):
            mc.fetch_raw_calendar(timeout=8.0, fetcher=denied_fetcher)

        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            res = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                            fetcher=bad_fetcher, now_utc=NOW)
            self.assertEqual(res["events"], [])
            self.assertFalse(os.path.exists(out_path))

    def test_fetch_failure_is_silent(self):
        def boom(url, timeout=8.0, ua=None):
            raise OSError("network down")
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            res = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                            fetcher=boom, now_utc=NOW)
            self.assertEqual(res["events"], [])
            self.assertEqual(res["schema_version"], 1)

    def test_timeout_passed_to_fetcher_and_live_write(self):
        calls = []
        rows = [_ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
                _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%")]
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            res = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                            fetcher=_fetcher_returning(rows, calls), now_utc=NOW)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], mc.FF_CALENDAR_URL)
            self.assertEqual(calls[0][1], 8.0)
            self.assertEqual(len(res["events"]), 2)
            self.assertTrue(os.path.exists(out_path))
            with io.open(out_path, encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved, res)
            self.assertEqual(saved["generated_at"], "2026-12-22T13:00:00Z")

    def test_cache_reused_within_55min(self):
        rows = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
        ]
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            p1 = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                           fetcher=_fetcher_returning(rows), now_utc=NOW)
            self.assertEqual(len(p1["events"]), 2)

            def must_not_call(url, timeout=8.0, ua=None):
                raise AssertionError("55 分钟内复用了缓存，不应再发网络请求")
            p2 = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                           fetcher=must_not_call, now_utc=NOW + timedelta(minutes=30))
            self.assertEqual(p2["events"], p1["events"])
            self.assertEqual(p2["generated_at"], p1["generated_at"])

    def test_cache_expired_after_55min_refetches(self):
        rows_old = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
        ]
        rows_new = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
            _ev("10-y Bond Auction", "USD", "High", "2026-12-23T18:00:00Z"),
        ]
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                      fetcher=_fetcher_returning(rows_old), now_utc=NOW)
            old = time.time() - 56 * 60
            os.utime(out_path, (old, old))
            calls = []
            p2 = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                           fetcher=_fetcher_returning(rows_new, calls),
                                           now_utc=NOW + timedelta(minutes=56))
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(p2["events"]), 3)

    def test_cache_all_expired_triggers_fetch(self):
        rows = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
        ]
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                      fetcher=_fetcher_returning(rows), now_utc=NOW)
            calls = []
            later = NOW + timedelta(days=4)
            res = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                            fetcher=_fetcher_returning([], calls), now_utc=later)
            self.assertEqual(len(calls), 1)
            self.assertEqual(res["events"], [])

    def test_gha_fresh_mtime_does_not_fake_cache_freshness(self):
        """GHA checkout 会把文件 mtime 刷成现在，但 generated_at 是旧的 → 必须重新拉取。"""
        rows_new = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
        ]
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            stale_payload = {
                "schema_version": 1,
                "generated_at": "2026-12-22T10:00:00Z",  # 3 小时前
                "events": [{"title_en": "Old Cached", "title_zh": "旧缓存", "country": "USD",
                            "impact": "High", "ts_ms": 1798032600000,
                            "bjt_label": "12-23 21:30 北京时间", "forecast": "9", "previous": "9"}],
            }
            with io.open(out_path, "w", encoding="utf-8") as f:
                json.dump(stale_payload, f, ensure_ascii=False)
            # 模拟 checkout：文件 mtime = 现在（刚写入），但 payload.generated_at 已过期
            calls = []
            res = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                            fetcher=_fetcher_returning(rows_new, calls), now_utc=NOW)
            self.assertEqual(len(calls), 1, "必须忽略被 checkout 刷新的 mtime，按 generated_at 判龄")
            self.assertEqual([x["title_en"] for x in res["events"]],
                             ["Core PCE Price Index m/m", "Final GDP q/q"])

    def test_stale_cache_fallback_on_failure(self):
        rows = [
            _ev("Core PCE Price Index m/m", "USD", "High", "2026-12-23T13:30:00Z", "0.2%", "0.3%"),
            _ev("Final GDP q/q", "USD", "High", "2026-12-23T13:30:00Z", "4.3%", "4.3%"),
        ]
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "macro_calendar.json")
            p1 = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                           fetcher=_fetcher_returning(rows), now_utc=NOW)
            old = time.time() - 2 * 3600
            os.utime(out_path, (old, old))

            def boom(url, timeout=8.0, ua=None):
                raise OSError("down")
            res = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path,
                                            fetcher=boom, now_utc=NOW + timedelta(hours=3))
            self.assertEqual([x["title_en"] for x in res["events"]],
                             [x["title_en"] for x in p1["events"]])


def live_smoke() -> int:
    out_path = mc._default_out()
    payload = mc.collect_macro_calendar(timeout=8.0, cache_path=out_path)
    print("[live] out=%s events=%d" % (out_path, len(payload.get("events") or [])))
    if len(payload.get("events") or []) == 0:
        print("[live] WARN 实网返回 0 条（可能限频或本周无窗口内事件），已静默落盘")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if "--live" in sys.argv[1:]:
        sys.exit(live_smoke())
    unittest.main(verbosity=2)
