#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""macro_calendar.py — 未来 72h 重磅宏观数据日历（纯标准库 · 免 Key · best-effort）

定位：
  只负责把「未来 72 小时内未过期的重磅宏观事件」落盘为独立文件
  data/macro_calendar.json，供前端渲染层在 fed 卡「关键指标」区动态合并倒计时。
  绝不进入 LLM Prompt、绝不写入 data/events_daily.json，因此不会被周度指标规划的大模型重写覆盖。

数据源：
  FairEconomy / ForexFactory 本周日历 JSON（免 Key）
  https://nfs.faireconomy.media/ff_calendar_thisweek.json

筛选规则：
  1. 只要未来 72 小时内（ts_ms > now）且未过期的事件；
  2. 仅 USD + High；
  3. USD High 不足 2 条时，用 JPY/EUR/CNY 的 High 级别央行/CPI 事件补足；
  4. 最多 3 条，按时间升序。

容错：
  单请求超时 8 秒；HTML / "Request Denied" 限频页直接拦截；
  55 分钟内复用本地缓存；任何失败静默返回（不抛异常、不阻塞主流程）。

用法：
  python3 tools/macro_calendar.py            # 刷新 data/macro_calendar.json
  python3 tools/macro_calendar.py --print    # 同时打印 JSON
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
DEFAULT_TIMEOUT = 8.0
HORIZON_HOURS = 72
MAX_EVENTS = 3
CACHE_MAX_AGE_SEC = 55 * 60
BJ = timezone(timedelta(hours=8))

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

SUPPLEMENT_COUNTRIES = ("JPY", "EUR", "CNY")
# 补位只认「央行 / CPI（含通胀）」类事件，避免被 GDP/PMI 等噪音占位
SUPPLEMENT_RE = re.compile(
    r"(?i)(CPI|PCE|rate decision|interest rate|federal funds|BOJ|FOMC|"
    r"ECB|Fed Chair|Federal Reserve|central bank|monetary policy|policy rate|"
    r"cash rate|outlook report|press conference|PBoC|LPR|Loan Prime|央行|通胀)"
)

# 内置核心中文映射表（精确匹配 title_en；未命中走标题正则，再不中回退原文）
TITLE_ZH_MAP: Dict[str, str] = {
    # —— 美国通胀 / 增长 / 就业 ——
    "Core PCE Price Index m/m": "核心PCE物价指数(月率)",
    "Core PCE Price Index y/y": "核心PCE物价指数(年率)",
    "PCE Price Index m/m": "PCE物价指数(月率)",
    "Final GDP q/q": "美国GDP终值(季率)",
    "Prelim GDP q/q": "美国GDP初值(季率)",
    "Final GDP Price Index q/q": "美国GDP价格指数终值(季率)",
    "Prelim GDP Price Index q/q": "美国GDP价格指数初值(季率)",
    "GDP Price Index q/q": "美国GDP价格指数(季率)",
    "CPI m/m": "美国CPI(月率)",
    "CPI y/y": "美国CPI(年率)",
    "Core CPI m/m": "美国核心CPI(月率)",
    "Core CPI y/y": "美国核心CPI(年率)",
    "Non-Farm Employment Change": "美国非农就业",
    "Nonfarm Payrolls": "美国非农就业",
    "Unemployment Rate": "美国失业率",
    "Average Hourly Earnings m/m": "美国平均时薪(月率)",
    "ADP Non-Farm Employment Change": "美国ADP就业人数",
    "ADP Employment Change": "美国ADP就业人数",
    "JOLTS Job Openings": "美国JOLTS职位空缺",
    "PPI m/m": "美国PPI(月率)",
    "Core PPI m/m": "美国核心PPI(月率)",
    # —— 美国消费 / 景气 / 库存 / 楼市 ——
    "Retail Sales m/m": "美国零售销售(月率)",
    "Core Retail Sales m/m": "美国核心零售销售(月率)",
    "ISM Manufacturing PMI": "美国ISM制造业PMI",
    "ISM Services PMI": "美国ISM服务业PMI",
    "CB Consumer Confidence": "美国CB消费者信心指数",
    "Consumer Confidence": "美国消费者信心指数",
    "Durable Goods Orders m/m": "美国耐用品订单(月率)",
    "Core Durable Goods Orders m/m": "美国核心耐用品订单(月率)",
    "Trade Balance": "美国贸易帐",
    "Initial Jobless Claims": "美国初请失业金人数",
    "Continuing Jobless Claims": "美国续请失业金人数",
    "Crude Oil Inventories": "美国EIA原油库存",
    "Natural Gas Storage": "美国EIA天然气库存",
    "Existing Home Sales": "美国成屋销售",
    "New Home Sales": "美国新屋销售",
    "Pending Home Sales m/m": "美国成屋签约销售(月率)",
    "Housing Starts": "美国新屋开工",
    "Building Permits": "美国营建许可",
    "Empire State Manufacturing Index": "美国纽约联储制造业指数",
    "Philly Fed Manufacturing Index": "美国费城联储制造业指数",
    "Richmond Manufacturing Index": "美国里士满联储制造业指数",
    "Treasury Budget": "美国联邦预算",
    "10-y Bond Auction": "美国10年期国债拍卖",
    "30-y Bond Auction": "美国30年期国债拍卖",
    # —— 美联储 ——
    "Federal Funds Rate": "美联储联邦基金利率决议",
    "FOMC Statement": "美联储FOMC声明",
    "FOMC Economic Projections": "美联储FOMC经济预测",
    "FOMC Press Conference": "美联储FOMC新闻发布会",
    "Fed Chair Powell Speaks": "美联储主席鲍威尔讲话",
    # —— 日元 / 欧元 / 人民币：央行与 CPI ——
    "BOJ Policy Rate": "日本央行政策利率",
    "BOJ Outlook Report": "日本央行展望报告",
    "BOJ Press Conference": "日本央行新闻发布会",
    "BOJ Gov Ueda Speaks": "日本央行行长植田讲话",
    "National Core CPI y/y": "日本核心CPI(年率)",
    "Tokyo Core CPI y/y": "日本东京核心CPI(年率)",
    "ECB Rate Decision": "欧洲央行利率决议",
    "ECB Press Conference": "欧洲央行新闻发布会",
    "ECB President Lagarde Speaks": "欧洲央行行长拉加德讲话",
    "Main Refinancing Rate": "欧洲央行主要再融资利率",
    "CPI Flash Estimate y/y": "欧元区CPI初值(年率)",
    "Core CPI Flash Estimate y/y": "欧元区核心CPI初值(年率)",
    "PBoC Loan Prime Rate": "中国LPR报价",
    "CNY CPI y/y": "中国CPI(年率)",
}

# 动态标题（人名会变）的正则映射，按顺序命中即止
_TITLE_ZH_RE: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"^BOJ Gov .+ Speaks$"), "日本央行行长讲话"),
    (re.compile(r"^BOJ Policy Board Member .+ Speaks$"), "日本央行政策委员讲话"),
    (re.compile(r"^BOJ .+ Speaks$"), "日本央行官员讲话"),
    (re.compile(r"^Fed Chair .+ Speaks$"), "美联储主席讲话"),
    (re.compile(r"^FOMC Member .+ Speaks$"), "美联储官员讲话"),
    (re.compile(r"^ECB President .+ Speaks$"), "欧洲央行行长讲话"),
    (re.compile(r"^ECB .+ Speaks$"), "欧洲央行官员讲话"),
    (re.compile(r"^PBoC Gov .+ Speaks$"), "中国央行行长讲话"),
]


def _http_get(url: str, timeout: float = DEFAULT_TIMEOUT, ua: str = DEFAULT_UA) -> Tuple[int, str, str]:
    """轻量 GET，返回 (status_code, content_type, body_text)。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": ua,
            "Accept": "application/json, text/plain;q=0.9, */*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "")
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, ctype, body


def _parse_event_dt(val: Any) -> Optional[datetime]:
    """解析 FairEconomy 的 date 字段为带时区的 UTC datetime；失败返回 None。"""
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    dt = None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                dt = None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def title_zh(title_en: str) -> str:
    """英文事件名 → 中文展示名；未命中映射表时回退英文原文。"""
    t = str(title_en or "").strip()
    if not t:
        return ""
    if t in TITLE_ZH_MAP:
        return TITLE_ZH_MAP[t]
    for pat, zh in _TITLE_ZH_RE:
        if pat.match(t):
            return zh
    return t


def bjt_label(dt_utc: datetime) -> str:
    """UTC 时间 → `MM-DD HH:MM 北京时间`。"""
    return dt_utc.astimezone(BJ).strftime("%m-%d %H:%M 北京时间")


def fetch_raw_calendar(
    timeout: float = DEFAULT_TIMEOUT,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
) -> List[Dict[str, Any]]:
    """拉取并校验 FairEconomy 本周日历原始数组；HTML/限频页抛异常由调用方静默处理。"""
    _, ctype, body = fetcher(FF_CALENDAR_URL, timeout=timeout)
    stripped = str(body or "").lstrip()
    if stripped.startswith("<") or "Request Denied" in str(body or "")[:300]:
        raise RuntimeError(f"calendar_rate_limited(ctype={ctype})")
    data = json.loads(body)
    if not isinstance(data, list):
        raise ValueError("calendar_unexpected_payload")
    return data


def _item_of(raw: Dict[str, Any], dt_utc: datetime) -> Dict[str, Any]:
    title_en = str(raw.get("title") or "").strip()
    return {
        "title_en": title_en,
        "title_zh": title_zh(title_en),
        "country": str(raw.get("country") or "").strip().upper(),
        "impact": str(raw.get("impact") or "").strip(),
        "ts_ms": int(dt_utc.timestamp() * 1000),
        "bjt_label": bjt_label(dt_utc),
        "forecast": str(raw.get("forecast") or "").strip(),
        "previous": str(raw.get("previous") or "").strip(),
    }


def select_events(raw_events: Any, now_utc: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """从原始日历数组筛出：未来 72h 内未过期的 USD High（不足 2 条补 JPY/EUR/CNY 央行/CPI），最多 3 条升序。"""
    now = now_utc or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    end_ms = now_ms + HORIZON_HOURS * 3600 * 1000

    parsed: List[Dict[str, Any]] = []
    if isinstance(raw_events, list):
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            dt_utc = _parse_event_dt(ev.get("date"))
            if dt_utc is None:
                continue
            item = _item_of(ev, dt_utc)
            if not item["country"] or not item["title_en"]:
                continue
            if not (now_ms < item["ts_ms"] <= end_ms):
                continue
            parsed.append(item)

    usd_high = sorted(
        [e for e in parsed if e["country"] == "USD" and e["impact"] == "High"],
        key=lambda e: e["ts_ms"],
    )
    chosen = usd_high[:MAX_EVENTS]
    used = {(e["ts_ms"], e["title_en"]) for e in chosen}

    if len(chosen) < 2:
        extra = [
            e for e in parsed
            if e["country"] in SUPPLEMENT_COUNTRIES
            and e["impact"] == "High"
            and SUPPLEMENT_RE.search(e["title_en"])
            and (e["ts_ms"], e["title_en"]) not in used
        ]
        extra.sort(key=lambda e: e["ts_ms"])
        for e in extra:
            if len(chosen) >= MAX_EVENTS:
                break
            chosen.append(e)
            used.add((e["ts_ms"], e["title_en"]))

    chosen.sort(key=lambda e: e["ts_ms"])
    return chosen[:MAX_EVENTS]


def _read_cache(cache_path: Optional[str], now: Optional[datetime] = None) -> Tuple[Optional[Dict[str, Any]], Optional[float]]:
    """读取本地缓存并计算年龄（秒）。

    年龄优先按 payload.generated_at 与当前时刻之差计算——不能用文件 mtime：
    GHA checkout 会把仓库文件的 mtime 刷成「刚刚」，按 mtime 会永远误判缓存新鲜、
    导致每班都复用旧日历而不再拉取；generated_at 是内容真实生成时间，可靠。
    """
    if not cache_path or not os.path.exists(cache_path):
        return None, None
    try:
        with io.open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("events"), list):
            return None, None
        cur = now or datetime.now(timezone.utc)
        gen = str(data.get("generated_at") or "").strip()
        if gen:
            try:
                gdt = datetime.fromisoformat(gen.replace("Z", "+00:00"))
                if gdt.tzinfo is None:
                    gdt = gdt.replace(tzinfo=timezone.utc)
                return data, max(0.0, (cur - gdt.astimezone(timezone.utc)).total_seconds())
            except Exception:
                pass
        age = time.time() - os.path.getmtime(cache_path)
        return data, max(0.0, age)
    except Exception:
        return None, None


def _write_payload(cache_path: Optional[str], payload: Dict[str, Any]) -> None:
    if not cache_path:
        return
    try:
        parent = os.path.dirname(os.path.abspath(cache_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = cache_path + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, cache_path)
    except Exception:
        pass


def _unexpired(events: Any, now_ms: int, end_ms: int) -> List[Dict[str, Any]]:
    out = []
    if isinstance(events, list):
        for e in events:
            if not isinstance(e, dict):
                continue
            try:
                ts = int(e.get("ts_ms"))
            except Exception:
                continue
            if now_ms < ts <= end_ms:
                out.append(e)
    out.sort(key=lambda e: int(e.get("ts_ms") or 0))
    return out[:MAX_EVENTS]


def collect_macro_calendar(
    timeout: float = DEFAULT_TIMEOUT,
    cache_path: Optional[str] = None,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """刷新并落盘 data/macro_calendar.json；任何异常静默返回，绝不抛出。"""
    now = now_utc or datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    end_ms = now_ms + HORIZON_HOURS * 3600 * 1000
    gen = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        cached, age = _read_cache(cache_path, now=now)

        # 1) 55 分钟内本地缓存优先复用（防同 IP 频繁触发限频）
        if cached is not None and age is not None and age <= CACHE_MAX_AGE_SEC:
            kept = _unexpired(cached.get("events"), now_ms, end_ms)
            if len(kept) == len(cached.get("events") or []) and kept:
                return cached
            if kept:
                payload = {"schema_version": 1, "generated_at": gen, "events": kept}
                _write_payload(cache_path, payload)
                return payload
            # 缓存内条目已全部过期 → 继续走实时拉取

        # 2) 实时拉取（失败静默）
        try:
            raw = fetch_raw_calendar(timeout=timeout, fetcher=fetcher)
            events = select_events(raw, now_utc=now)
            payload = {"schema_version": 1, "generated_at": gen, "events": events}
            _write_payload(cache_path, payload)
            return payload
        except Exception:
            if cached is not None:
                kept = _unexpired(cached.get("events"), now_ms, end_ms)
                if kept:
                    return {"schema_version": 1,
                            "generated_at": str(cached.get("generated_at") or ""),
                            "events": kept}
            return {"schema_version": 1, "generated_at": gen, "events": []}
    except Exception:
        return {"schema_version": 1, "generated_at": gen, "events": []}


def _default_out() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "data", "macro_calendar.json")


def main() -> int:
    ap = argparse.ArgumentParser(description="未来 72h 重磅宏观日历（独立 JSON，供前端动态合并）")
    ap.add_argument("--out", default=_default_out(), help="输出 JSON 路径（默认 data/macro_calendar.json）")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    ap.add_argument("--print", action="store_true", help="同时打印生成的 JSON")
    a = ap.parse_args()
    payload = collect_macro_calendar(timeout=a.timeout, cache_path=a.out)
    if a.print:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
