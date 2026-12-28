#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""事件卡提交前护栏修复器（v673，2026-12-28 15:30 fed 63字事故后重构）

旧设计缺陷（事故链）：
  workflow「提交结果（带护栏）」对所有卡跑一串 assert；2026-12-28 15:30 班
  fed 摘要只有 63 字（<80 活跃卡下限）→ `AssertionError: fed 字数异常 63`
  发生在 git add/commit 之前 → 整班 events_daily.json（含已正常更新的 huang、
  iran、ukraine 与指标规划）全部丢弃，APP 一直停在 07:3x 早班版本。

现行设计（卡级隔离 + 自动修复，不因单卡或新卡超限阻断整班提交）：
  1. 逐卡校验摘要字数（活跃 80~200 / 归档休眠 8~200）、首句<=48字、角标、
     指标条数/类型/静态事实原文引用（与原 assert 同口径）；
  2. 单卡不合规 → 回退为上一版（git HEAD）该卡内容并打 ::warning::；
     HEAD 中不存在的新卡不合规 → 丢弃本班候选；
  3. 活跃卡超过 6 张 → 只拒收「本班新增的活跃卡」（按加入时间倒序丢弃），
     不阻断任何已有卡的日常更新；已有卡超限仅告警，不删用户卡；
  4. 仅 JSON 损坏/读不到才非 0 退出。
"""
import argparse
import json
import subprocess
import sys

MAX_ACTIVE = 6
MIN_SUMMARY_ACTIVE = 80
MIN_SUMMARY_FROZEN = 8
MAX_SUMMARY = 200
MAX_FIRST_SENT = 48


def _first_len(s):
    if not s:
        return 0
    for sep in ('。', '！', '？'):
        if sep in s:
            s = s.split(sep)[0]
    return len(s.split('。')[0])


def card_problems(cid, c):
    """返回该卡全部不合规项（空列表=通过），口径与旧 workflow assert 一致。"""
    if not isinstance(c, dict):
        return ['非对象']
    probs = []
    s = str(c.get('summary', '') or '')
    frozen = bool(c.get('archived') or c.get('dormant'))
    minlen = MIN_SUMMARY_FROZEN if frozen else MIN_SUMMARY_ACTIVE
    if not (minlen <= len(s) <= MAX_SUMMARY):
        probs.append('摘要字数%d不在[%d,%d]' % (len(s), minlen, MAX_SUMMARY))
    if _first_len(s) > MAX_FIRST_SENT:
        probs.append('首句%d字>%d' % (_first_len(s), MAX_FIRST_SENT))
    if not str(c.get('status') or '').strip():
        probs.append('缺角标status')
    mp = c.get('metrics_plan') or {}
    its = mp.get('items') or []
    if len(its) > 6:
        probs.append('指标超6项(%d)' % len(its))
    for it in its:
        if it.get('type') not in ('pred', 'asset', 'fact', 'countdown', 'since'):
            probs.append('指标类型非法:%s' % it.get('type'))
        if it.get('type') == 'fact' and not it.get('src_quote'):
            probs.append('静态指标缺原文引用')
    if c.get('status_cls'):
        st = str(c.get('status') or '')
        if not (2 <= len(st) <= 6):
            probs.append('角标长度非法:%s' % st)
    return probs


def _load_base(path, base_file):
    if base_file:
        try:
            with open(base_file, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    try:
        out = subprocess.check_output(['git', 'show', 'HEAD:' + path], text=True)
        return json.loads(out)
    except Exception:
        return {}


def repair(doc, base, max_active=MAX_ACTIVE):
    """就地修复 doc（events_daily.json 结构），返回 (actions, notes)。"""
    cards = doc.get('cards')
    if not isinstance(cards, dict):
        cards = {}
        doc['cards'] = cards
    base_cards = (base or {}).get('cards') or {}
    actions, notes = [], []

    # 1) 单卡校验/回退（核心：单卡问题绝不拖累整班）
    for cid in list(cards.keys()):
        probs = card_problems(cid, cards[cid])
        if not probs:
            continue
        if cid in base_cards and not card_problems(cid, base_cards[cid]):
            cards[cid] = json.loads(json.dumps(base_cards[cid], ensure_ascii=False))
            actions.append({'card': cid, 'action': 'revert_to_prev', 'problems': probs})
        else:
            cards.pop(cid, None)
            actions.append({'card': cid, 'action': 'drop_invalid_new', 'problems': probs})

    # 2) 活跃卡上限：只拦「本班新增的活跃卡」，不动已有卡、不失败
    def _is_active(c):
        return isinstance(c, dict) and not c.get('archived') and not c.get('dormant')

    active = [cid for cid, c in cards.items() if _is_active(c)]
    if len(active) > max_active:
        base_active = set([cid for cid, c in base_cards.items() if _is_active(c)])
        newcomers = [cid for cid in active if cid not in base_active]
        # 未审批的 auto_ 新卡优先让位；其次按 newsKeys 少/后加入的顺序（倒序）
        newcomers.sort(key=lambda x: (0 if str(x).startswith('auto_') else 1, x), reverse=False)
        for cid in newcomers:
            if len(active) <= max_active:
                break
            cards.pop(cid, None)
            active.remove(cid)
            actions.append({'card': cid, 'action': 'drop_new_overflow', 'problems': ['活跃卡超上限%d，拒收本班新增卡' % max_active]})
        if len(active) > max_active:
            notes.append('已有活跃卡 %d 张超上限 %d（未删除存量卡，请人工归档）: %s' % (
                len(active), max_active, ','.join(active)))
    return actions, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('path', nargs='?', default='data/events_daily.json')
    ap.add_argument('--base', default='', help='基线 JSON 文件（默认 git show HEAD:<path>）')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    raw = open(a.path, 'rb').read().decode('utf-8')
    try:
        doc = json.loads(raw)
    except Exception as e:
        print('::error::events_daily.json 解析失败: %s' % e)
        return 2
    base = _load_base(a.path, a.base)
    changed_before = raw
    actions, notes = repair(doc, base)
    for x in actions:
        print('::warning::卡片[%s] 护栏修复(%s): %s' % (x['card'], x['action'], '；'.join(x['problems'])))
    for n in notes:
        print('::warning::' + n)

    if actions:
        txt = json.dumps(doc, ensure_ascii=False, indent=2)
        if '\r\n' in changed_before:
            txt = txt.replace('\n', '\r\n')
        if not a.dry_run:
            with open(a.path, 'wb') as f:
                f.write((txt + ('\r\n' if '\r\n' in changed_before else '\n')).encode('utf-8'))
        print('[card_guard_repair] 已修复 %d 项%s' % (len(actions), '（dry-run 未写盘）' if a.dry_run else ''))
    cards = doc.get('cards') or {}
    active = [cid for cid, c in cards.items() if isinstance(c, dict) and not c.get('archived') and not c.get('dormant')]
    bad = [cid for cid in cards if card_problems(cid, cards[cid])]
    if bad:
        print('::warning::修复后仍有不合规卡（基线本身不合规）: %s' % ','.join(bad))
    print('[card_guard_repair] 通过: 活跃%d张 / 总%d张' % (len(active), len(cards)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
