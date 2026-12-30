# -*- coding: utf-8 -*-
"""Polymarket 候选清单：给 LLM 一份「只能从这里选」的真实未结算合约。

数据源（均实测可用，2026-12-05）：
  · 列表：/events?closed=false&order=volume24hr&limit=40   （limit 60 会 406，radar 也用 30）
  · 搜索：/public-search?q=<英文关键词>                      （返回 {events:[...]}，含 markets）

只读，不调 LLM，不写除 --out 以外的任何文件。
过滤规则全部在 plan_core.filter_candidates（已单测）：
  已结算/即将结算剔除、<5% 边缘选项剔除、同一事件最多 2 个方向、每卡最多 12 条。
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plan_config import CARD_PLAN, plan_for  # noqa: E402
import plan_core  # noqa: E402

GAMMA = 'https://gamma-api.polymarket.com'
UA = {'User-Agent': 'mp-evolve'}          # Gamma 对 Accept: application/json 会 406，只带 UA
TIMEOUT = 25
RETRIES = 3


def get_json(url):
    last = None
    for i in range(RETRIES):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception as e:              # SSL EOF / RemoteDisconnected 都重试
            last = e
            if i < RETRIES - 1:
                time.sleep(1.5 * (i + 1))
    raise last


def _dec(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def normalize(ev, q):
    """Gamma 事件 → plan_core 需要的结构。outcomes/outcomePrices 是 JSON 字符串。"""
    markets = []
    for m in (ev.get('markets') or []):
        try:
            names = json.loads(m.get('outcomes') or '[]')
            prices = json.loads(m.get('outcomePrices') or '[]')
        except Exception:
            continue
        outs = []
        for n, p in zip(names, prices):
            pv = _dec(p)
            if pv is None:
                continue
            outs.append({'name': str(n), 'price': pv})
        if outs:
            markets.append({'question': m.get('question') or '',
                            'closed': bool(m.get('closed')),
                            'volume': _dec(m.get('volume')) or 0,
                            'liquidity': _dec(m.get('liquidity')) or 0,
                            # v667 稳定身份：前端优先按 id/slug 认盘口（标题含 ? 等元字符）
                            'id': m.get('id') or '',
                            'slug': m.get('slug') or '',
                            # v136 子市场级到期（event 级 endDate 是系列最远档，挡不住过期子市场）
                            'end_date': str(m.get('endDate') or ''),
                            'outcomes': outs})
    days = None
    ed = ev.get('endDate') or ''
    try:
        edt = datetime.fromisoformat(ed.replace('Z', '+00:00'))
        days = (edt - datetime.now(timezone.utc)).days
    except Exception:
        pass
    return {'event': ev.get('title') or '', 'slug': ev.get('slug') or '',
            'q': q, 'end_date': ed, 'days_left': days,
            'vol24h': _dec(ev.get('volume24hr')) or 0,
            'closed': bool(ev.get('closed')), 'markets': markets}


def fetch_pool():
    url = '%s/events?closed=false&order=volume24hr&ascending=false&limit=40'\
          '&select=id,title,slug,volume24hr,endDate,markets,closed' % GAMMA
    d = get_json(url)
    return [normalize(e, (e.get('title') or '').lower()[:40]) for e in (d if isinstance(d, list) else [])]


def fetch_search(kw):
    url = '%s/public-search?q=%s' % (GAMMA, urllib.parse.quote(kw))
    d = get_json(url)
    evs = (d or {}).get('events') or []
    return [normalize(e, kw) for e in evs]


def build(only_cards=None, limit_per_card=12, events_path='data/events_daily.json'):
    out = {'at': datetime.now(timezone.utc).astimezone().strftime('%Y-%m-%d %H:%M'),
           'cards': {}, 'errors': {}}
    # 云端实际存在的卡（含 event_incubator 新建的 auto_ 卡）一起覆盖
    cloud = {}
    try:
        with open(events_path, encoding='utf-8') as f:
            cloud = (json.load(f) or {}).get('cards') or {}
    except Exception:
        cloud = {}
    try:
        pool = fetch_pool()
    except Exception as e:
        pool = []
        out['errors']['pool'] = str(e)[:160]

    all_ids = list(dict.fromkeys(list(CARD_PLAN) + list(cloud)))
    for cid in all_ids:
        if only_cards and cid not in only_cards:
            continue
        card = cloud.get(cid) or {}
        if card.get('archived') or card.get('dormant'):
            continue
        if str(cid).startswith('auto_') and not (card.get('confirmed_at') or card.get('_radar_pending') is False):
            continue   # 未审批新卡：不查 Gamma（省请求，也不给未审卡出方案）
        cfg = plan_for(cid, card)
        if not cfg.get('plan_enabled'):
            continue
        kws = cfg.get('poly_keywords') or []
        evs, seen = [], set()
        for e in pool:                      # 高成交池先入，保证主流合约在里面
            key = e.get('slug') or e.get('event')
            if key and key not in seen:
                seen.add(key)
                evs.append(e)
        for kw in kws:
            try:
                for e in fetch_search(kw):
                    key = e.get('slug') or e.get('event')
                    if key and key not in seen:
                        seen.add(key)
                        evs.append(e)
            except Exception as ex:
                out['errors']['%s:%s' % (cid, kw)] = str(ex)[:120]
            time.sleep(0.3)
        cands = plan_core.filter_candidates(evs, kws, max_per_card=limit_per_card)
        out['cards'][cid] = cands
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='data/poly_candidates.json')
    ap.add_argument('--cards', default='', help='逗号分隔，空=全部卡')
    ap.add_argument('--limit-per-card', type=int, default=12)
    a = ap.parse_args()
    only = [x.strip() for x in a.cards.split(',') if x.strip()] or None
    res = build(only, a.limit_per_card)
    os.makedirs(os.path.dirname(a.out) or '.', exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    for cid, cs in res['cards'].items():
        print('[%s] 候选 %d 条 | 事件数 %d | 首个 %s' % (
            cid, len(cs), len(set(c['event'] for c in cs)),
            (cs[0]['event'][:40] + ' / ' + cs[0]['market'][:34]) if cs else '无'))
    if res['errors']:
        print('errors:', json.dumps(res['errors'], ensure_ascii=False)[:300])
    print('已写', a.out)


if __name__ == '__main__':
    main()
