#!/usr/bin/env python3
"""
macro_signals.py — MACRO-PULSE 低频公开宏观/情绪/预期信号采集模块

定位：
  为 evolve_events.py（GitHub Actions 定时任务）提供免 API Key、免登录、
  零第三方依赖（纯 Python 标准库）的宏观量化锚点，作为“可选增强源”
  （best-effort）：任一数据源超时、限频或改版均静默降级，绝不阻塞主流程。

数据源（2026-12 实测通过）：
  1. FRED St. Louis Fed 公开 CSV（T10Y2Y / BAMLH0A0HYM2 / T10YIE / VIXCLS / EFFR）
  2. Kalshi Public Trade API v2（KXFEDDECISION 美联储议息概率 / KXRECSSNBER 衰退概率）
     * 仅限个人私有看板参考使用，遵循其公开市场数据条款，不对外二次分发
  3. FairEconomy / ForexFactory 本周宏观日历 JSON（USD/CNY/EUR/JPY/GBP 高影响事件）
  4. Alternative.me Crypto Fear & Greed（高 Beta 流动性与风险偏好代理）

用法：
  python3 macro_signals.py --out data/macro_signals.json --print-prompt
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

DEFAULT_UA = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)

FRED_SERIES: List[Tuple[str, str, str]] = [
    ("T10Y2Y", "美债10Y-2Y利差", "%"),
    ("BAMLH0A0HYM2", "美高收益债信用利差OAS", "%"),
    ("T10YIE", "10Y通胀预期", "%"),
    ("VIXCLS", "VIX恐慌指数(收盘)", ""),
    ("EFFR", "有效联邦基金利率", "%"),
]

KALSHI_BASE = "https://external-api.kalshi.com/trade-api/v2"
KALSHI_FALLBACK_BASE = "https://api.elections.kalshi.com/trade-api/v2"
FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CRYPTO_FNG_URL = "https://api.alternative.me/fng/?limit=7"

MAJOR_CURRENCIES = {"USD", "CNY", "EUR", "JPY", "GBP"}


def _http_get(url: str, timeout: float = 8.0, ua: str = DEFAULT_UA) -> Tuple[int, str, str]:
    """发起轻量 GET 请求，返回 (status_code, content_type, body_text)。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": ua,
            "Accept": "application/json, text/csv, text/plain;q=0.9, */*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = resp.headers.get("Content-Type", "")
        body = resp.read().decode("utf-8", errors="replace")
        return resp.status, ctype, body


def _parse_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip()
    if not s or s == ".":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_fred(
    timeout: float = 8.0,
    lookback_days: int = 35,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """逐个拉取 FRED 单序列（避免混合频率触发 ZIP 打包），单条约 300 字节。

    v_key1：有 FRED_API_KEY（环境变量）时改走官方 key 化 JSON 端点
    api.stlouisfed.org——对数据中心/云出口 IP 友好（fredgraph.csv 反爬会拒
    Azure/GHA runner）；无 key 时保持原 fredgraph CSV 路径（行为不变）。
    两条路径产出完全相同的 rows 结构，下游解析与降级逻辑共用。
    """
    now = now_utc or datetime.now(timezone.utc)
    cosd = (now - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    results: Dict[str, Any] = {}
    errors: List[str] = []
    fred_key = (os.environ.get("FRED_API_KEY") or "").strip()
    # v_key1：api.stlouisfed.org 同样按 UA 风控——DEFAULT_UA(Google-Agent) 被 Akamai 403，
    # 浏览器 UA 实测 200。key 路径显式用浏览器 UA（无 key 的 fredgraph 路径行为不变）。
    FRED_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

    for series_id, label, unit in FRED_SERIES:
        if fred_key:
            url = (f"https://api.stlouisfed.org/fred/series/observations"
                   f"?series_id={series_id}&api_key={fred_key}&file_type=json"
                   f"&observation_start={cosd}")
        else:
            url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={cosd}"
        try:
            if fred_key:
                _, _, body = fetcher(url, timeout=timeout, ua=FRED_BROWSER_UA)
            else:
                _, _, body = fetcher(url, timeout=timeout)
            rows: List[Tuple[str, float]] = []
            if fred_key:
                for obs in (json.loads(body) or {}).get("observations", []):
                    v = _parse_float(obs.get("value"))
                    if v is not None:  # "." = 缺失值，跳过
                        rows.append((str(obs.get("date", "")).strip(), v))
            else:
                reader = csv.reader(io.StringIO(body))
                next(reader, None)  # skip header
                for row in reader:
                    if len(row) < 2:
                        continue
                    v = _parse_float(row[1])
                    if v is not None:
                        rows.append((row[0].strip(), v))
            if not rows:
                errors.append(f"{series_id}:empty")
                continue
            latest_date, latest_val = rows[-1]
            prev_val = rows[-2][1] if len(rows) >= 2 else None
            delta = round(latest_val - prev_val, 4) if prev_val is not None else None
            results[series_id] = {
                "label": label,
                "unit": unit,
                "date": latest_date,
                "value": latest_val,
                "prev": prev_val,
                "delta": delta,
            }
        except Exception as exc:
            errors.append(f"{series_id}{'(api)' if fred_key else ''}:{type(exc).__name__}")

    return {"items": results, "errors": errors}


def _kalshi_market_prob(market: Dict[str, Any]) -> Optional[float]:
    """计算 Kalshi 合约隐含概率（优先 bid/ask 中值，回退 last_price）。"""
    bid = _parse_float(market.get("yes_bid_dollars"))
    ask = _parse_float(market.get("yes_ask_dollars"))
    last = _parse_float(market.get("last_price_dollars"))
    if bid is not None and ask is not None and (bid > 0 or ask > 0):
        # 若价差过大（流动性极差），优先采用 last_price
        if ask - bid <= 0.15:
            return round((bid + ask) / 2.0, 4)
    if last is not None:
        return round(last, 4)
    if bid is not None and ask is not None:
        return round((bid + ask) / 2.0, 4)
    return None


def fetch_kalshi(
    timeout: float = 8.0,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
) -> Dict[str, Any]:
    """拉取 Kalshi 公开宏观系列：最近一次 FOMC 利率决议概率 + NBER 衰退概率。"""
    out: Dict[str, Any] = {"fed_decision": None, "recession": []}
    errors: List[str] = []

    def _get_json(path_query: str) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for base in (KALSHI_BASE, KALSHI_FALLBACK_BASE):
            try:
                _, _, body = fetcher(f"{base}{path_query}", timeout=timeout)
                return json.loads(body)
            except Exception as exc:
                last_err = exc
        raise last_err or RuntimeError("kalshi_fetch_failed")

    # 1. 最近一次 FOMC 议息决议概率分布
    try:
        data = _get_json("/events?limit=2&status=open&series_ticker=KXFEDDECISION&with_nested_markets=true")
        events = data.get("events") or []
        if events:
            ev = events[0]
            outcomes: List[Dict[str, Any]] = []
            for m in ev.get("markets") or []:
                prob = _kalshi_market_prob(m)
                if prob is None or prob < 0.01:
                    continue
                outcomes.append(
                    {
                        "label": m.get("yes_sub_title") or m.get("subtitle") or m.get("ticker"),
                        "prob_pct": round(prob * 100, 1),
                        "volume": _parse_float(m.get("volume_fp")) or 0.0,
                    }
                )
            outcomes.sort(key=lambda x: x["prob_pct"], reverse=True)
            out["fed_decision"] = {
                "event_ticker": ev.get("event_ticker"),
                "title": ev.get("title"),
                "sub_title": ev.get("sub_title"),
                "outcomes": outcomes[:4],
            }
    except Exception as exc:
        errors.append(f"KXFEDDECISION:{type(exc).__name__}")

    # 2. NBER 美国衰退概率
    try:
        data = _get_json("/events?limit=2&status=open&series_ticker=KXRECSSNBER&with_nested_markets=true")
        for ev in data.get("events") or []:
            markets = ev.get("markets") or []
            if not markets:
                continue
            prob = _kalshi_market_prob(markets[0])
            if prob is not None:
                out["recession"].append(
                    {
                        "event_ticker": ev.get("event_ticker"),
                        "title": ev.get("title"),
                        "prob_pct": round(prob * 100, 1),
                    }
                )
    except Exception as exc:
        errors.append(f"KXRECSSNBER:{type(exc).__name__}")

    out["errors"] = errors
    return out


def fetch_macro_calendar(
    timeout: float = 8.0,
    horizon_hours: int = 72,
    past_hours: int = 12,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """拉取 FairEconomy 本周宏观日历，过滤主要经济体高影响事件，并防范 HTML 限频页。"""
    now = now_utc or datetime.now(timezone.utc)
    window_start = now - timedelta(hours=past_hours)
    window_end = now + timedelta(hours=horizon_hours)

    _, ctype, body = fetcher(FF_CALENDAR_URL, timeout=timeout)
    stripped = body.lstrip()
    if stripped.startswith("<") or "Request Denied" in body[:300]:
        raise RuntimeError(f"calendar_rate_limited(ctype={ctype})")

    raw_events = json.loads(body)
    if not isinstance(raw_events, list):
        raise ValueError("calendar_unexpected_payload")

    selected: List[Dict[str, Any]] = []
    for ev in raw_events:
        country = (ev.get("country") or "").upper()
        impact = ev.get("impact") or ""
        if country not in MAJOR_CURRENCIES:
            continue
        if impact not in ("High", "Medium"):
            continue
        # 非美主要货币仅保留 High，减少噪音
        if country != "USD" and impact != "High":
            continue

        dt_str = ev.get("date") or ""
        try:
            dt = datetime.fromisoformat(dt_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_utc = dt.astimezone(timezone.utc)
        except ValueError:
            continue

        if not (window_start <= dt_utc <= window_end):
            continue

        selected.append(
            {
                "country": country,
                "impact": impact,
                "title": ev.get("title", "").strip(),
                "date_utc": dt_utc.strftime("%Y-%m-%d %H:%M UTC"),
                "forecast": (ev.get("forecast") or "").strip(),
                "previous": (ev.get("previous") or "").strip(),
            }
        )

    selected.sort(key=lambda x: (x["date_utc"], 0 if x["impact"] == "High" else 1))
    return {"events": selected[:10], "total_raw": len(raw_events)}


def fetch_crypto_fng(
    timeout: float = 8.0,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
) -> Dict[str, Any]:
    """拉取 Alternative.me 加密恐慌贪婪指数（高 Beta 风险偏好代理）。"""
    _, _, body = fetcher(CRYPTO_FNG_URL, timeout=timeout)
    data = json.loads(body).get("data") or []
    if not data:
        raise ValueError("crypto_fng_empty")

    latest = data[0]
    val_now = int(latest["value"])
    val_prev = int(data[1]["value"]) if len(data) >= 2 else None
    val_7d = int(data[-1]["value"]) if len(data) >= 3 else None

    return {
        "value": val_now,
        "classification": latest.get("value_classification", ""),
        "prev_1d": val_prev,
        "prev_7d": val_7d,
        "delta_1d": (val_now - val_prev) if val_prev is not None else None,
        "delta_7d": (val_now - val_7d) if val_7d is not None else None,
    }


def format_prompt_block(payload: Dict[str, Any]) -> str:
    """
    将结构化宏观信号压缩为紧凑文本块（约 200~350 tokens），
    直接拼入 evolve_events.py 发给 gemini-3-flash-preview 的上下文中。
    若所有源均失败则返回空字符串（零副作用）。
    """
    lines: List[str] = []

    # 1. FRED 利率与信用锚点
    fred_items = (payload.get("fred") or {}).get("items") or {}
    if fred_items:
        parts: List[str] = []
        for sid, _, _ in FRED_SERIES:
            it = fred_items.get(sid)
            if not it:
                continue
            unit = it["unit"]
            delta_s = ""
            if it["delta"] is not None:
                sign = "+" if it["delta"] >= 0 else ""
                delta_s = f"({sign}{it['delta']:.2f}{unit})"
            parts.append(f"{it['label']} {it['value']:.2f}{unit}{delta_s}[{it['date']}]")
        if parts:
            lines.append("- 美联储/信用锚(FRED): " + "；".join(parts))

    # 2. Kalshi 利率与衰退定价
    kalshi = payload.get("kalshi") or {}
    fed = kalshi.get("fed_decision")
    if fed and fed.get("outcomes"):
        dist = " / ".join(f"{o['label']} {o['prob_pct']}%" for o in fed["outcomes"][:3])
        lines.append(f"- 美联储下一次议息定价(Kalshi {fed.get('sub_title') or fed.get('event_ticker')}): {dist}")
    rec = kalshi.get("recession") or []
    if rec:
        rec_s = "；".join(f"{r['title']} {r['prob_pct']}%" for r in rec[:2])
        lines.append(f"- 美国衰退定价(Kalshi): {rec_s}")

    # 3. 高 Beta 风险偏好
    fng = payload.get("sentiment") or {}
    if fng.get("value") is not None:
        d1 = fng.get("delta_1d")
        d7 = fng.get("delta_7d")
        chg = []
        if d1 is not None:
            chg.append(f"较昨日{'+' if d1 >= 0 else ''}{d1}")
        if d7 is not None:
            chg.append(f"较7日前{'+' if d7 >= 0 else ''}{d7}")
        chg_s = f"（{', '.join(chg)}）" if chg else ""
        lines.append(f"- 高Beta风险偏好(Crypto F&G): {fng['value']}/100 [{fng.get('classification')}]{chg_s}")

    # 4. 未来72小时核心宏观日历
    cal_events = (payload.get("calendar") or {}).get("events") or []
    if cal_events:
        cal_parts: List[str] = []
        for e in cal_events[:6]:
            fp = []
            if e.get("forecast"):
                fp.append(f"预期{e['forecast']}")
            if e.get("previous"):
                fp.append(f"前值{e['previous']}")
            fp_s = f"({', '.join(fp)})" if fp else ""
            cal_parts.append(f"[{e['country']}|{e['impact']}] {e['title']}{fp_s} @ {e['date_utc']}")
        lines.append("- 近期重点宏观日历(未来72h): " + "；".join(cal_parts))

    if not lines:
        return ""

    header = f"【客观宏观量化锚点 | 生成于 {payload.get('generated_at', '')}，仅供交叉验证，勿编造未提及数据】"
    return header + "\n" + "\n".join(lines)


def _load_fresh_cache(cache_path: Optional[str], max_age_sec: int = 3300) -> Optional[Dict[str, Any]]:
    if not cache_path or not os.path.exists(cache_path):
        return None
    try:
        age = time.time() - os.path.getmtime(cache_path)
        if age <= max_age_sec:
            with open(cache_path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        return None
    return None


def collect_macro_signals(
    timeout: float = 8.0,
    cache_path: Optional[str] = None,
    fetcher: Callable[..., Tuple[int, str, str]] = _http_get,
    now_utc: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    一键采集全部 4 个宏观/情绪源。单源失败静默降级，永不抛未捕获异常阻塞主流程。
    若提供 cache_path 且上次采集在 55 分钟内（防止同 IP 重复触发 FairEconomy 限频），
    对日历源自动复用缓存。
    """
    now = now_utc or datetime.now(timezone.utc)
    cached = _load_fresh_cache(cache_path, max_age_sec=3300)

    payload: Dict[str, Any] = {
        "schema_version": 1,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources_ok": [],
        "sources_failed": {},
        "fred": None,
        "kalshi": None,
        "calendar": None,
        "sentiment": None,
    }

    # 1. FRED
    try:
        fred_res = fetch_fred(timeout=timeout, fetcher=fetcher, now_utc=now)
        if fred_res.get("items"):
            payload["fred"] = fred_res
            payload["sources_ok"].append("fred")
        else:
            payload["sources_failed"]["fred"] = ",".join(fred_res.get("errors") or ["empty"])
    except Exception as exc:
        payload["sources_failed"]["fred"] = f"{type(exc).__name__}: {exc}"

    # 2. Kalshi
    try:
        kalshi_res = fetch_kalshi(timeout=timeout, fetcher=fetcher)
        if kalshi_res.get("fed_decision") or kalshi_res.get("recession"):
            payload["kalshi"] = kalshi_res
            payload["sources_ok"].append("kalshi")
        else:
            payload["sources_failed"]["kalshi"] = ",".join(kalshi_res.get("errors") or ["empty"])
    except Exception as exc:
        payload["sources_failed"]["kalshi"] = f"{type(exc).__name__}: {exc}"

    # 3. FairEconomy Calendar (优先避免 1 小时内重复打限频)
    try:
        if cached and cached.get("calendar") and cached["calendar"].get("events"):
            payload["calendar"] = cached["calendar"]
            payload["sources_ok"].append("calendar(cached)")
        else:
            cal_res = fetch_macro_calendar(timeout=timeout, fetcher=fetcher, now_utc=now)
            payload["calendar"] = cal_res
            payload["sources_ok"].append("calendar")
    except Exception as exc:
        if cached and cached.get("calendar"):
            payload["calendar"] = cached["calendar"]
            payload["sources_ok"].append("calendar(stale_fallback)")
        else:
            payload["sources_failed"]["calendar"] = f"{type(exc).__name__}: {exc}"

    # 4. Alternative.me Crypto Fear & Greed
    try:
        fng_res = fetch_crypto_fng(timeout=timeout, fetcher=fetcher)
        payload["sentiment"] = fng_res
        payload["sources_ok"].append("crypto_fng")
    except Exception as exc:
        payload["sources_failed"]["crypto_fng"] = f"{type(exc).__name__}: {exc}"

    payload["prompt_block"] = format_prompt_block(payload)
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="MACRO-PULSE 宏观量化信号采集器")
    parser.add_argument("--out", default="", help="可选：写入 JSON 文件路径（如 data/macro_signals.json）")
    parser.add_argument("--timeout", type=float, default=8.0, help="单请求超时秒数（默认 8s）")
    parser.add_argument("--print-prompt", action="store_true", help="打印拼入 LLM 的紧凑文本块")
    args = parser.parse_args()

    res = collect_macro_signals(timeout=args.timeout, cache_path=args.out or None)

    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)

    if args.print_prompt:
        print(res.get("prompt_block") or "(empty)")
    else:
        print(
            json.dumps(
                {
                    "generated_at": res["generated_at"],
                    "sources_ok": res["sources_ok"],
                    "sources_failed": res["sources_failed"],
                    "prompt_chars": len(res.get("prompt_block", "")),
                },
                ensure_ascii=False,
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())