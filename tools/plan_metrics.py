# -*- coding: utf-8 -*-
"""事件卡「关键指标」LLM 规划（Part B）。

流程（每卡）：
  1. 触发判定 plan_core.plan_needed：无方案 / 周一 / 角标变化 / 合约消失 / 事实过期 / force
  2. 组装原文库：今日新闻映射 + 72h 滚动池（按卡关键词） + 昨日卡文字 + 上一轮未过期 fact.src_quote
  3. 读候选清单 poly_candidates.json（LLM 只能选 cand_id）
  4. 调 LLM（重型链，禁智谱）→ extract_json → plan_core.validate_items 逐项校验
  5. 写回 events_daily.json 的 card.metrics_plan（不写 events.js，前端数据驱动）
  6. 全项被丢弃时不覆盖旧方案（避免每班空跑烧额度）

用法：
  python tools/plan_metrics.py --no-llm                 # 只看触发原因，不调 LLM 不写盘
  python tools/plan_metrics.py --dry-run                # 调 LLM 但不写盘
  python tools/plan_metrics.py --from-json resp.json    # 用预先保存的模型输出走完整校验/写回（离线自测）
  python tools/plan_metrics.py --cards fed --force      # 只规划 fed 并强制触发
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plan_config import CARD_PLAN, plan_for  # noqa: E402
import plan_core  # noqa: E402
from plan_prompts import SYS_PLAN, RETRY_PLAN  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
POOL_HOURS = 72


def bj_now():
    return datetime.now(timezone(timedelta(hours=8)))


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def pool_titles(pool, cfg, now_ms):
    """72h 滚动池 → 该卡相关标题（keys 任一命中、must 再命中其一、excl 一票否决）。"""
    keys = [k for k in (cfg.get('plan_news_keys') or []) if k]
    must = [k for k in (cfg.get('plan_news_must') or []) if k]
    excl = [k for k in (cfg.get('plan_news_excl') or []) if k]
    since = now_ms - POOL_HOURS * 3600 * 1000
    out = []
    for it in ((pool or {}).get('items') or []):
        title = str(it.get('title') or '').strip()
        if not title:
            continue
        ts = it.get('ts') or 0
        if ts and ts < since:
            continue
        if excl and any(k in title for k in excl):
            continue
        if keys and not any(k in title for k in keys):
            continue
        if must and not any(k in title for k in must):
            continue
        if title not in out:
            out.append(title)
    return out[:40]


def build_corpus(card_id, news_map, pool, prev_card, today, now_ms):
    """返回 (展示用带编号文本, 校验用纯文本)。"""
    lines, plain = [], []
    cfg = CARD_PLAN.get(card_id, {})
    for t in (news_map.get(card_id) or [])[:30]:
        t = str(t).strip()
        if t:
            lines.append('- ' + t)
            plain.append(t)
    for t in pool_titles(pool, cfg, now_ms):
        if t not in plain:
            lines.append('- ' + t)
            plain.append(t)
    pc = prev_card or {}
    for k in ('summary', 'lead', 'rest', 'progress_line'):
        v = str(pc.get(k) or '').strip()
        if v:
            lines.append('- ' + v)
            plain.append(v)
    for f in (pc.get('facts') or []):
        v = str(f).strip()
        if v:
            lines.append('- ' + v)
            plain.append(v)
    # 上一轮未过期的 fact 原文：避免 LLM 沿用旧指标时被校验器误杀（用户意见 2）
    for it in (((pc.get('metrics_plan') or {}).get('items')) or []):
        if not isinstance(it, dict) or it.get('type') != 'fact':
            continue
        q = str(it.get('src_quote') or '').strip()
        asof = str(it.get('asof') or '')
        ttl = it.get('ttl_days') or 14
        try:
            ttl = int(ttl)
        except (TypeError, ValueError):
            ttl = 14
        if not q or q in plain:
            continue
        try:
            fresh = (datetime.strptime(today, '%Y-%m-%d') - datetime.strptime(asof, '%Y-%m-%d')).days <= ttl
        except Exception:
            fresh = False
        if fresh:
            lines.append('- ' + q)
            plain.append(q)
    return '\n'.join(lines) or '（无）', '\n'.join(plain)


def candidates_text(cands):
    if not cands:
        return '（当前无可用合约）'
    return '\n'.join('- cand_id=%s | %s | %s | %s | 剩 %s 天 | p=%.2f' % (
        c.get('cand_id'), c.get('event'), c.get('market'), c.get('outcome'),
        c.get('days_left'), c.get('p') or 0) for c in cands)


def yesterday_items(prev_card):
    items = (((prev_card or {}).get('metrics_plan') or {}).get('items')) or []
    if not items:
        return '（无，本轮为首次规划）'
    return '\n'.join('- ' + json.dumps(it, ensure_ascii=False) for it in items)


def build_user_prompt(tpl, today, title, status, prev_card, corpus_text, cands, assets):
    return tpl.format(today=today, title=title, status=status or '跟踪中',
                      yesterday_summary=str((prev_card or {}).get('summary') or '（无）'),
                      yesterday_items=yesterday_items(prev_card),
                      corpus=corpus_text, candidates=candidates_text(cands),
                      asset_list=', '.join(assets) if assets else '（无）')


# v680：指标规划是结构化选择题，不需要事件卡文案那种深度思考。
# Gemini 3.x 支持 thinkingLevel=low；只在这里传，事件卡文案调用不传（维持 high）。
PLAN_THINKING_CFG = {'thinkingLevel': 'low'}


def _groq_complete_retry(prompt):
    """截断兜底：只走 Groq 重型通道重跑一次，必须拿到**完整** JSON 才算成功。
    不经 Gemini（避免同一截断原因重演），不降级轻量模型；失败返回 None 由调用方抢救。"""
    from llm_pool import chat_groq_heavy
    try:
        text, ch = chat_groq_heavy(
            [{'role': 'system', 'content': SYS_PLAN},
             # RETRY_PLAN 内含示例 JSON 的花括号，不能用 .format（会 KeyError:"items"）
             {'role': 'user', 'content': RETRY_PLAN.replace('{original_user_prompt}', prompt)}],
            max_tokens=12000, timeout=180, temperature=0.1)
        obj = plan_core.extract_json(text)
        if obj and isinstance(obj.get('items'), list):
            return obj, ch
        print('[plan] Groq 重跑也未产出完整 JSON，回退抢救原输出')
    except Exception as e:
        print('[plan] Groq 重跑失败（%s），回退抢救原输出' % type(e).__name__)
    return None, ''


def call_llm(prompt):
    """惰性导入 llm_pool：离线测试（--from-json/--no-llm）不需要 key 与网络。"""
    from llm_pool import chat_heavy
    msgs = [{'role': 'system', 'content': SYS_PLAN}, {'role': 'user', 'content': prompt}]
    # v662：深度思考会吃掉输出额度，曾把 1500 提到 12000；v680 不再靠继续加额度硬抗
    # v680：改为把 Gemini 思考预算压到 low，
    #       且一旦解析失败立刻让 Groq 重型通道重跑（见 _groq_complete_retry）。
    text, ch = chat_heavy(msgs, max_tokens=12000, timeout=180, temperature=0.1,
                          allow_zhipu=False, groq_fallback=True, retry_total=180,
                          thinking_cfg=PLAN_THINKING_CFG)
    try:
        open(os.path.join(os.environ.get('TEMP', '/tmp'), 'plan_raw.txt'), 'w', encoding='utf-8').write(str(text or ''))
    except Exception:
        pass
    obj = plan_core.extract_json(text)
    if obj and isinstance(obj.get('items'), list):
        return obj, ch

    # 解析失败/截断：先抢救计数，再无条件让 Groq 重跑一次拿完整 JSON。
    _sv = plan_core.salvage_items(text)
    print('[plan] JSON 解析失败（抢救 %d 条完整项），触发 Groq 重型重跑' % len(_sv))
    gobj, gch = _groq_complete_retry(prompt)
    if gobj:
        return gobj, ch + '+' + gch + '(groq-retry-complete)'
    if _sv:
        return {'items': _sv}, ch + '(salvaged)'
    _t = str(text or '')
    print('[plan] 解析失败且无可用抢救项：len=%d 头部=%r 尾部=%r' % (len(_t), _t[:120], _t[-160:]))
    return None, ch + '(parse-failed)'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--events', default='data/events_daily.json')
    ap.add_argument('--news', default='data/events_news_today.json')
    ap.add_argument('--pool', default='data/news_merged.json')
    ap.add_argument('--cands', default='data/poly_candidates.json')
    ap.add_argument('--out', default='')
    ap.add_argument('--template', default=os.path.join(HERE, 'plan_user_template.txt'))
    ap.add_argument('--cards', default='')
    ap.add_argument('--today', default='')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--no-llm', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--from-json', default='', help='离线：{card_id:{"items":[...]}}，替代 LLM')
    ap.add_argument('--allow-stale', action='store_true',
                    help='允许基于过期数据写盘（默认拒绝，防把旧档整文件覆盖推上云）')
    ap.add_argument('--prune-only', action='store_true',
                    help='v136：只跑零 LLM 过期 pred 清理并写盘，不调 LLM')
    a = ap.parse_args()

    today = a.today or bj_now().strftime('%Y-%m-%d')
    is_weekly = (a.today and datetime.strptime(a.today, '%Y-%m-%d').weekday() == 0) or \
                (not a.today and bj_now().weekday() == 0)
    ev = load_json(a.events, {})
    # v663【防整档回退】2026-12-05 事故：本地 11-23 旧档加字段后整文件 push，
    # 把云端 12-04 21:49 的内容（含 apec/huang archived=true）一并回滚。
    # 这里做硬闸：events 的 generated 超过 72h 就拒绝写盘（GHA 每次 checkout 都是最新，不受影响）。
    try:
        from datetime import datetime as _dt
        _g = str(ev.get('generated') or '')
        _age = (_dt.strptime(today, '%Y-%m-%d') - _dt.strptime(_g[:10], '%Y-%m-%d')).days if len(_g) >= 10 else 999
        if _age > 3 and not a.allow_stale:
            print('[guard] events_daily.json generated=%s（%d 天前），疑似陈旧本地档；'
                  '拒绝写盘。先取云端最新版，或显式加 --allow-stale。' % (_g, _age))
            raise SystemExit(3)
    except SystemExit:
        raise
    except Exception:
        pass
    news_map = load_json(a.news, {})
    pool = load_json(a.pool, {})
    cands_all = (load_json(a.cands, {}) or {}).get('cards') or {}
    injected = load_json(a.from_json, {}) if a.from_json else {}
    tpl = open(a.template, encoding='utf-8').read()
    now_ms = int(time.time() * 1000)

    only = [x.strip() for x in a.cards.split(',') if x.strip()] or None
    cards = ev.get('cards') or {}
    touched = 0
    for cid, card in cards.items():
        if only and cid not in only:
            continue
        # v664【只规划已审批的卡】新卡由 event_incubator 建为 auto_ 并进 APP 待审队列；
        # 未审批的不烧 LLM、不出方案（approved 信号 = confirmed_at 或 _radar_pending=false）。
        if str(cid).startswith('auto_') and not (card.get('confirmed_at') or card.get('_radar_pending') is False):
            print('[%s] SKIP 未审批新卡（等 APP 批准后再纳入日常规划）' % cid)
            continue
        cfg = plan_for(cid, card)
        if not cfg.get('plan_enabled'):
            continue
        if card.get('archived') or card.get('dormant'):
            print('[%s] SKIP archived/dormant' % cid)
            continue
        # v136【零 LLM 过期清理 · 2026-12-30 用户拍板】先删已过期/剩不足 1 天的
        # pred 子市场（29 号停火盘口过期 4 小时还挂在卡上），再判是否需要重规划。
        # 纯规则、确定性、不烧 LLM；删完 items 空了自然触发 no-plan 重规划。
        _mp = card.get('metrics_plan') or {}
        _np, _kept = plan_core.prune_expired_preds(_mp, cands_all.get(cid) or [], today)
        _pred_gone = False
        if _np:
            _pred_gone = _np > 0 and not any(
                isinstance(it, dict) and it.get('type') == 'pred' for it in _kept)
            # v677 同款纪律：items 变了也必须刷新检查戳，否则前端角标停在旧通道
            _mp_new = dict(_mp, items=_kept,
                           plan_at=bj_now().strftime('%Y-%m-%d %H:%M'),
                           plan_status=str(card.get('status') or ''),
                           model_channel=str(_mp.get('model_channel') or '') + '+prune')
            # v137【pred 清空状态标记】pred 全被清空时落持久标记，供后续班次 plan_needed
            # 在「同轮没东西可删」时仍能识别 pred 空缺并触发 LLM 重规划（不依赖当轮事件）
            if _pred_gone:
                _mp_new['pred_pruned'] = True
            card['metrics_plan'] = _mp_new
            print('[%s] 零LLM清理过期/临期 pred %d 条（剩 %d 项）' % (cid, _np, len(_kept)))
            touched += 1
        cands = cands_all.get(cid) or []
        # pred 被清空后 plan_needed 对 asset/fact 不做候选校验、不会因「无 pred」
        # 触发 —— 这里显式补触发，让下一班 LLM 重新规划补上未过期的盘口
        why = plan_core.plan_needed(card, cands, today, is_weekly=is_weekly,
                                    force=a.force or _pred_gone)
        if _pred_gone and not why:
            why = 'contract-gone'
        if not why:
            print('[%s] 不触发（方案完整）' % cid)
            continue
        if a.prune_only:
            # v136：只做过期清理并写盘，不调 LLM（本地应急 / 单卡验证）
            continue
        corpus_text, plain = build_corpus(cid, news_map, pool, card, today, now_ms)
        prompt = build_user_prompt(tpl, today, cfg.get('title') or card.get('title') or cid,
                                   card.get('status'), card, corpus_text, cands,
                                   cfg.get('plan_assets') or [])
        print('[%s] 触发原因=%s | 语料 %d 字 | 候选 %d 条' % (cid, why, len(plain), len(cands)))
        if a.no_llm:
            continue
        if a.from_json:
            resp = injected.get(cid) or {}
            ch = 'injected'
        else:
            resp, ch = call_llm(prompt)
            time.sleep(60)                       # 卡间间隔，防 Gemini 429（与主流程一致）
            if not resp:
                print('[%s] LLM 未产出可用 JSON（%s），保留旧方案' % (cid, ch))
                continue
        items = plan_core.validate_items(resp.get('items'), cands, cfg.get('plan_assets') or [],
                                         plain, today, card.get('metrics_plan'))
        pinned = cfg.get('pinned_metrics') or []
        # v667【周更差量复用】同一合约/同名指标沿用上一版，只接受新增/变更/删除。
        # 用户口径：上周写进去的 Polymarket 这周又抓到同一个就复用，别整批换一遍。
        _prev_items = (card.get('metrics_plan') or {}).get('items') or []
        _reused = plan_core.reuse_plan(_prev_items, items, cands)
        merged = plan_core.merge_pinned(pinned, _reused)
        print('[%s] 校验 %d 项 + 复用 %d 项 + 置顶 %d 项 → 合计 %d 项 | channel=%s' % (
            cid, len(items), len(_reused), len(pinned), len(merged), ch))
        if not merged:
            print('[%s] 全部不合规，保留旧方案（不写空方案）' % cid)
            continue
        if _prev_items and merged == _prev_items:
            # v677【方案未变化也要刷新"检查戳"】items 保持不动（差量、不闪图），
            # 但 plan_at / plan_status / model_channel 必须更新 —— 否则前端会一直显示
            # 旧通道（ukraine 就卡在凌晨离线补录的 injected 标记上），用户无法判断机制有没有跑。
            # LLM 已经花了，这里不写等于白花；且这些字段变化不会改变图表内容。
            _old_mp = card.get('metrics_plan') or {}
            card['metrics_plan'] = {'plan_at': bj_now().strftime('%Y-%m-%d %H:%M'),
                                    'plan_status': str(card.get('status') or ''),
                                    'items': _old_mp.get('items') or merged,
                                    'model_channel': ch,
                                    'items_unchanged': True}
            print('[%s] 方案无变化，仅刷新检查戳（%s）' % (cid, ch))
            touched += 1
            continue
        card['metrics_plan'] = {'plan_at': bj_now().strftime('%Y-%m-%d %H:%M'),
                                'plan_status': str(card.get('status') or ''),
                                'items': merged, 'model_channel': ch}
        touched += 1

    if a.dry_run or a.no_llm or not touched:
        print('未写盘（dry-run/no-llm/无改动）')
        return
    out = a.out or a.events
    # v661【必须 bump generated】前端 applyCardData 以顶层 generated 做追新闸门
    # （gen <= 已加载值 直接 return），不 bump 则新方案永远不生效。
    ev['generated'] = bj_now().strftime('%Y-%m-%d %H:%M')
    with open(out, 'w', encoding='utf-8') as f:
        json.dump(ev, f, ensure_ascii=False, indent=2)
    print('已写 %s | 更新 %d 张卡' % (out, touched))


if __name__ == '__main__':
    main()
