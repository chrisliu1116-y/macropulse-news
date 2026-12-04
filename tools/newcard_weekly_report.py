# -*- coding: utf-8 -*-
"""v668 新卡周报：回答"LLM 有没有在筛新卡、筛到哪些、没筛出来的原因、谁差一点"。

零 LLM、零网络：只读 `data/_radar_shadow.json`（雷达每班产物），
把每次运行的紧凑快照追加进 `data/radar_history.json`（滚动保留 300 次 ≈ 100 天），
再按自然周聚合出 `docs/reports/新卡周报-YYYY-Www.md`。

用法：
    python tools/newcard_weekly_report.py            # 追加本次快照 + 重写本周报告
    python tools/newcard_weekly_report.py --no-append # 只用已有历史重写报告
"""
import argparse
import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SHADOW = os.path.join(ROOT, 'data', '_radar_shadow.json')
HIST = os.path.join(ROOT, 'data', 'radar_history.json')
OUTDIR = os.path.join(ROOT, 'docs', 'reports')
BJ = timezone(timedelta(hours=8))
KEEP = 300


def now_bj():
    return datetime.now(BJ)


def load_json(p, dflt):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return dflt


def save_json(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def iso_week(dt):
    y, w, _ = dt.isocalendar()
    return '%d-W%02d' % (y, w)


def snapshot(shadow):
    """把一次雷达报告压成紧凑快照，供周聚合。"""
    stats = dict(shadow.get('stats') or {})
    cands = shadow.get('candidates') or []
    cf_failed, dup, llm_reject = [], [], []
    for c in cands:
        title = (c.get('title') or '')[:90]
        vol = c.get('vol24h')
        cf = c.get('cf') or {}
        if not cf.get('pass'):
            cf_failed.append({'title': title, 'vol24h': vol, 'reason': str(cf.get('reason') or '')[:80]})
        if c.get('existing'):
            dup.append({'title': title, 'vol24h': vol, 'matched': str(c.get('matched_card') or '')[:60]})
        llm = c.get('llm') or {}
        if llm and llm.get('keep') is not True:
            llm_reject.append({'title': title, 'vol24h': vol,
                               'reason': str(llm.get('reason') or '')[:80],
                               'channel': str(llm.get('channel') or '')[:40]})
    return {
        'at': str(shadow.get('generated') or now_bj().strftime('%Y-%m-%d %H:%M')),
        'week': iso_week(now_bj()),
        'vol_threshold': shadow.get('vol_threshold'),
        'error': shadow.get('error') or '',
        'stats': stats,
        'llm_channels': shadow.get('llm_channels') or {},
        'cf_n_48h': (shadow.get('cf') or {}).get('n_48h'),
        'existing_cards': len(shadow.get('existing_cards') or []),
        'genuine_new': [{'title': (g.get('title') or '')[:90], 'vol24h': g.get('vol24h'),
                         'category': g.get('category'), 'days_left': g.get('days_left')}
                        for g in (shadow.get('genuine_new') or [])],
        'below_threshold': (shadow.get('below_threshold') or [])[:10],
        'whitelist_rejected': (shadow.get('whitelist_rejected') or [])[:12],
        'cf_failed': sorted(cf_failed, key=lambda x: -(x.get('vol24h') or 0))[:12],
        'dup': sorted(dup, key=lambda x: -(x.get('vol24h') or 0))[:12],
        'llm_reject': sorted(llm_reject, key=lambda x: -(x.get('vol24h') or 0))[:12],
    }


def week_records(hist, week):
    return [r for r in hist if r.get('week') == week]


def merge_unique(records, key, limit=10):
    seen, out = set(), []
    for r in records:
        for it in (r.get(key) or []):
            t = str(it.get('title') or '')
            if not t or t in seen:
                continue
            seen.add(t)
            out.append(it)
    out.sort(key=lambda x: -(x.get('vol24h') or 0))
    return out[:limit]


def fmt_money(v):
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        return '—'
    if v >= 1e6:
        return '$%.2fM' % (v / 1e6)
    if v >= 1e3:
        return '$%.0fK' % (v / 1e3)
    return '$%d' % v


def build_report(records, week, threshold):
    runs = len(records)
    errors = [r for r in records if r.get('error')]
    llm_records = sum(sum((r.get('llm_channels') or {}).values()) for r in records)
    stat_keys = ('poly_ge_threshold', 'after_whitelist', 'after_cf', 'llm_keep',
                 'existing_skipped', 'genuine_new')
    tot = {k: sum((r.get('stats') or {}).get(k) or 0 for r in records) for k in stat_keys}

    llm_fail = 0
    for r in records:
        for it in (r.get('llm_reject') or []):
            rs = str(it.get('reason') or '')
            if rs.startswith('解析失败') or rs.startswith('LLM复核失败'):
                llm_fail += 1
    channel_cnt = Counter()
    for r in records:
        for k, v in (r.get('llm_channels') or {}).items():
            channel_cnt[k] += v

    # —— 结论判定 ——
    if not runs:
        verdict = '⚠️ 本周没有雷达数据（产物未提交或 workflow 未跑）'
    elif tot['poly_ge_threshold'] == 0:
        verdict = '⚠️ 雷达跑了但 Gamma 一个盘口都没拿到，需查网络/字段'
    elif tot['after_cf'] > 0 and llm_records == 0:
        verdict = '❌ 有候选过了 CF，但 LLM 复核一次都没执行 → 查 LLM key / 复核函数'
    elif llm_fail:
        verdict = '⚠️ LLM 有 %d 次返回不可解析，其余正常工作' % llm_fail
    elif errors:
        verdict = '⚠️ 部分班次异常（%d/%d），其余正常' % (len(errors), runs)
    else:
        verdict = '✅ 雷达与 LLM 复核均正常'

    L = []
    A = L.append
    start = datetime.strptime(week + '-1', '%G-W%V-%u').date()
    end = start + timedelta(days=6)
    A('# 新卡周报 · %s（%s ~ %s）' % (week, start.strftime('%m-%d'), end.strftime('%m-%d')))
    A('')
    A('> 自动生成：`tools/newcard_weekly_report.py`｜数据源 `data/_radar_shadow.json` + `data/radar_history.json`｜本文件零 LLM')
    A('> 覆盖班次：**%d 次**（每天 3 班：07:35 / 15:30 / 20:50）｜门槛：24h 成交额 ≥ %s' % (runs, fmt_money(threshold)))
    A('')
    A('## 一、结论')
    A('')
    A('**%s**' % verdict)
    A('')
    A('| 检查项 | 结果 |')
    A('|---|---|')
    A('| 雷达运行次数 | %d（异常 %d）|' % (runs, len(errors)))
    A('| Gamma ≥门槛盘口 | %d |' % tot['poly_ge_threshold'])
    A('| 过白名单 | %d |' % tot['after_whitelist'])
    A('| 过 CF 交叉验证 | %d |' % tot['after_cf'])
    A('| LLM 复核执行 | %d 次（不可解析 %d）|' % (llm_records, llm_fail))
    A('| LLM 判定保留 | %d |' % tot['llm_keep'])
    A('| 判为已有卡（去重） | %d |' % tot['existing_skipped'])
    A('| **净新增候选** | **%d** |' % tot['genuine_new'])
    A('')
    if channel_cnt:
        A('LLM 通道分布：' + '，'.join('`%s`×%d' % (k, v) for k, v in channel_cnt.most_common()))
        A('')

    A('## 二、筛到的（净新增候选）')
    A('')
    news = merge_unique(records, 'genuine_new', 20)
    if news:
        A('| 事件 | 24h 成交额 | 品类 | 距结束 |')
        A('|---|---|---|---|')
        for g in news:
            A('| %s | %s | %s | %s |' % (g.get('title'), fmt_money(g.get('vol24h')),
                                         g.get('category') or '—',
                                         ('%d 天' % g['days_left']) if g.get('days_left') is not None else '—'))
    else:
        A('本周 **0 个**净新增。下面的「差一点」说明卡在哪一道。')
    A('')

    A('## 三、五道门拦截统计（本周累计）')
    A('')
    dropped_wl = max(0, tot['poly_ge_threshold'] - tot['after_whitelist'])
    dropped_cf = max(0, tot['after_whitelist'] - tot['after_cf'])
    dropped_llm = max(0, tot['after_cf'] - tot['llm_keep'])
    A('| 门 | 拦截数 | 含义 |')
    A('|---|---|---|')
    A('| ① 体量门 | 见下方 4.1 | 24h 成交额 < %s |' % fmt_money(threshold))
    A('| ② 白名单门 | %d | 标题不含四类事件词（地缘/央行/选举/科技）|' % dropped_wl)
    A('| ③ CF 交叉验证门 | %d | 48h 国内新闻里找不到足够实体佐证 |' % dropped_cf)
    A('| ④ 去重门 | %d | 已被现有卡覆盖 |' % tot['existing_skipped'])
    A('| ⑤ LLM 复核门 | %d | 判为重复/无近期催化/不可解析 |' % dropped_llm)
    A('')
    A('> 说明：五道门是串联的，后一道的分母是前一道的通过数；所以各项相加 ≠ 总数。')
    A('')

    A('## 四、差一点清单（按差距排序）')
    A('')
    A('### 4.1 体量差一点（距门槛最近）')
    A('')
    bt = merge_unique(records, 'below_threshold', 10)
    if bt:
        A('| 事件 | 24h 成交额 | 还差 |')
        A('|---|---|---|')
        for b in bt:
            gap = b.get('gap_usd')
            A('| %s | %s | %s |' % (b.get('title'), fmt_money(b.get('vol24h')),
                                    fmt_money(gap) if gap is not None else '—'))
    else:
        A('本周没有「半门槛以上但未达标」的盘口。')
    A('')
    A('### 4.2 白名单没命中（高成交、但品类词没匹配上）')
    A('')
    wl = merge_unique(records, 'whitelist_rejected', 10)
    if wl:
        A('| 事件 | 24h 成交额 |')
        A('|---|---|')
        for x in wl:
            A('| %s | %s |' % (x.get('title'), fmt_money(x.get('vol24h'))))
        A('')
        A('> 这类是**最值得看**的：体量和热度都够，只差一个品类词。若你认可是真事件，')
        A('> 在 `tools/polymarket_radar.py` 的 `_WL` 里补一个关键词即可（改完下一班生效）。')
    else:
        A('本周没有这类（或全部已被白名单覆盖）。')
    A('')
    A('### 4.3 CF 交叉验证没通过（国内新闻佐证不足）')
    A('')
    cf = merge_unique(records, 'cf_failed', 10)
    if cf:
        A('| 事件 | 24h 成交额 | 失败原因 |')
        A('|---|---|---|')
        for x in cf:
            A('| %s | %s | %s |' % (x.get('title'), fmt_money(x.get('vol24h')),
                                    (x.get('reason') or '—').replace('|', '/')))
    else:
        A('本周没有（或所有候选都过了 CF）。')
    A('')
    A('### 4.4 被 LLM 判重 / 驳回')
    A('')
    lr = merge_unique(records, 'llm_reject', 10)
    if lr:
        A('| 事件 | 24h 成交额 | 理由 | 通道 |')
        A('|---|---|---|---|')
        for x in lr:
            A('| %s | %s | %s | %s |' % (x.get('title'), fmt_money(x.get('vol24h')),
                                         (x.get('reason') or '—').replace('|', '/'),
                                         x.get('channel') or '—'))
    else:
        A('本周没有（或 LLM 全部判保留）。')
    A('')
    A('### 4.5 判为已有卡（不算漏，正常去重）')
    A('')
    dp = merge_unique(records, 'dup', 8)
    if dp:
        A('| 事件 | 24h 成交额 | 命中卡 |')
        A('|---|---|---|')
        for x in dp:
            A('| %s | %s | %s |' % (x.get('title'), fmt_money(x.get('vol24h')), x.get('matched') or '—'))
    else:
        A('无。')
    A('')

    A('## 五、下一步建议（自动生成）')
    A('')
    tips = []
    if not runs:
        tips.append('- 先确认 `data/_radar_shadow.json` 已提交（本文件依赖它）：看 workflow 是否有「新卡周报」步骤。')
    if tot['genuine_new'] == 0 and wl:
        tips.append('- 白名单漏词最可疑：本周有 %d 个高成交盘口因品类词未命中被丢，建议从中挑 1~2 个补进 `_WL`。' % len(wl))
    if tot['genuine_new'] == 0 and bt:
        tips.append('- 若白名单已覆盖而体量不够，可评估把 `VOL_THRESHOLD`（当前 %s）下调一档；先看 4.1 差多少再决定。' % fmt_money(threshold))
    if llm_fail:
        tips.append('- LLM 有 %d 次输出不可解析：查 `_llm_errs` / 通道，必要时收紧提示词要求短 JSON。' % llm_fail)
    if tot['genuine_new'] > 0:
        tips.append('- 有净新增候选：到 APP 铃铛里看「待审」，点「加入」后次日按常规卡自动更新。')
    if not tips:
        tips.append('- 本周无异常，无需调整。')
    L.extend(tips)
    A('')
    return '\n'.join(L) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--no-append', action='store_true')
    ap.add_argument('--shadow', default=SHADOW)
    ap.add_argument('--hist', default=HIST)
    ap.add_argument('--outdir', default=OUTDIR)
    a = ap.parse_args()

    hist = load_json(a.hist, [])
    if not isinstance(hist, list):
        hist = []
    if not a.no_append:
        shadow = load_json(a.shadow, None)
        if not shadow:
            print('[weekly] 无 %s（雷达未产出），仅用已有历史出报告' % a.shadow)
        else:
            snap = snapshot(shadow)
            hist.append(snap)
            hist = hist[-KEEP:]
            save_json(a.hist, hist)
            print('[weekly] 已追加快照 %s | 历史 %d 条' % (snap['at'], len(hist)))

    week = iso_week(now_bj())
    recs = week_records(hist, week)
    threshold = (recs[-1].get('vol_threshold') if recs else None) or 400000
    md = build_report(recs, week, threshold)
    os.makedirs(a.outdir, exist_ok=True)
    out = os.path.join(a.outdir, '新卡周报-%s.md' % week)
    with open(out, 'w', encoding='utf-8') as f:
        f.write(md)
    print('[weekly] 写入 %s（%d 次运行，%d 字）' % (out, len(recs), len(md)))
    print('[weekly] 结论: %s' % md.split('\n')[6][:80] if len(md.split('\n')) > 6 else '')


if __name__ == '__main__':
    main()
