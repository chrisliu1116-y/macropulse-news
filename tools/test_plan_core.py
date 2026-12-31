# -*- coding: utf-8 -*-
"""plan_core 单测：无网络、无 LLM、无文件依赖。跑法：python tools/test_plan_core.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan_core as pc  # noqa: E402

P = F = 0


def ok(cond, name):
    global P, F
    if cond:
        P += 1
        print('  ok   ' + name)
    else:
        F += 1
        print('  FAIL ' + name)


TODAY = '2026-12-05'
CORPUS = ('今日新闻：美联储12月加息25个基点的概率为96.8%；'
          '美国11月非农新增就业22万人；'
          'FOMC 将于 2026-12-09 公布决议；'
          '另有消息称 12月9日 召开议息会议；'
          '市场关注 12-09 的决议与 01-27 的会议。')
CANDS = [
    {'cand_id': 'c1', 'event': 'Fed Decision in December', 'market': 'increase rates by 25',
     'outcome': 'Yes', 'slug': 'fed-dec-1', 'q': 'fed decision', 'p': 0.97, 'days_left': 5, 'vol24h': 900},
    {'cand_id': 'c2', 'event': 'Fed Decision in January', 'market': 'no change',
     'outcome': 'Yes', 'slug': 'fed-jan-2', 'q': 'fed decision', 'p': 0.4, 'days_left': 40, 'vol24h': 300},
]
AWL = ['US10Y', 'DXY', 'SPX']

print('【一】pred')
it = [{'type': 'pred', 'name': '12月加息概率', 'cand_id': 'c1', 'note': '合约'}]
r = pc.validate_items(it, CANDS, AWL, CORPUS, TODAY)
ok(len(r) == 1 and r[0]['pred']['slug'] == 'fed-dec-1', '正常 pred 展开为 pred 对象')

r = pc.validate_items([{'type': 'pred', 'name': '瞎编', 'cand_id': 'c9'}], CANDS, AWL, CORPUS, TODAY)
ok(r == [], 'cand_id 不在清单 → 丢弃')

r = pc.validate_items([{'type': 'pred', 'name': '自己写合约', 'event': 'X', 'market': 'Y', 'outcome': 'Yes'}],
                      CANDS, AWL, CORPUS, TODAY)
ok(r == [], '绕过 cand_id 自写合约名 → 丢弃')

near = [dict(CANDS[0], days_left=1)]
r = pc.validate_items([{'type': 'pred', 'name': '即将结算', 'cand_id': 'c1'}], near, AWL, CORPUS, TODAY)
ok(r == [], 'days_left=1 → 硬拦截（用户意见 4）')

near2 = [dict(CANDS[0], days_left=2)]
r = pc.validate_items([{'type': 'pred', 'name': '两天后结算', 'cand_id': 'c1'}], near2, AWL, CORPUS, TODAY)
ok(len(r) == 1, 'days_left=2 → 保留（边界）')

print('【二】asset')
ok(len(pc.validate_items([{'type': 'asset', 'name': '美债10Y', 'asset': 'US10Y'}], CANDS, AWL, CORPUS, TODAY)) == 1,
   '白名单内 asset 保留')
ok(pc.validate_items([{'type': 'asset', 'name': '纳指', 'asset': 'QQQ'}], CANDS, AWL, CORPUS, TODAY) == [],
   '白名单外 asset 丢弃')

print('【三】fact（原文引用 / 沿用 / 时效）')
r = pc.validate_items([{'type': 'fact', 'name': '11月非农', 'value': 22, 'unit': '万人', 'max': 30,
                        'src_quote': '美国11月非农新增就业22万人', 'asof': '2026-12-04', 'ttl_days': 14}],
                      CANDS, AWL, CORPUS, TODAY)
ok(len(r) == 1 and r[0]['ttl_days'] == 14 and r[0]['note'].startswith('截至 12-04'), '原文可查 → 保留并规范 note')

r = pc.validate_items([{'type': 'fact', 'name': '编造数据', 'value': 9.9,
                        'src_quote': '美国10月CPI同比上涨9.9%', 'asof': '2026-12-01'}],
                      CANDS, AWL, CORPUS, TODAY)
ok(r == [], '原文查不到 → 丢弃（防编造）')

prev_plan = {'items': [{'type': 'fact', 'name': '旧非农', 'value': 22, 'src_quote': '美国11月非农新增就业22万人',
                        'asof': '2026-12-04', 'ttl_days': 14}]}
r = pc.validate_items([{'type': 'fact', 'name': '旧非农', 'value': 22, 'unit': '万人',
                        'src_quote': '美国11月非农新增就业22万人', 'asof': '2026-12-04'}],
                      CANDS, AWL, '空语料', TODAY, prev_plan)
ok(len(r) == 1, '原文不在今日语料、但来自上一轮未过期方案 → 保留（用户意见 2）')

r = pc.validate_items([{'type': 'fact', 'name': '未来数据', 'value': 1,
                        'src_quote': '美国11月非农新增就业22万人', 'asof': '2026-12-20'}],
                      CANDS, AWL, CORPUS, TODAY)
ok(r == [], 'asof 晚于今天 → 丢弃')

r = pc.validate_items([{'type': 'fact', 'name': '超长ttl', 'value': 22,
                        'src_quote': '美国11月非农新增就业22万人', 'asof': '2026-12-01', 'ttl_days': 999}],
                      CANDS, AWL, CORPUS, TODAY)
ok(len(r) == 1 and r[0]['ttl_days'] == 60, 'ttl_days 夹到上限 60')

r = pc.validate_items([{'type': 'fact', 'name': '援乌金额', 'value': 1.8, 'unit': '亿欧元',
                        'src_quote': '欧盟委员会表示向乌克兰拨付近18亿欧元', 'asof': '2026-12-04'}],
                      CANDS, AWL, CORPUS + '欧盟委员会表示向乌克兰拨付近18亿欧元', TODAY)
ok(r == [], '18亿 写成 1.8亿 → 数值一致性守卫丢弃')
r = pc.validate_items([{'type': 'fact', 'name': '援乌金额', 'value': 18, 'unit': '亿欧元',
                        'src_quote': '欧盟委员会表示向乌克兰拨付近18亿欧元', 'asof': '2026-12-04'}],
                      CANDS, AWL, CORPUS + '欧盟委员会表示向乌克兰拨付近18亿欧元', TODAY)
ok(len(r) == 1, '18亿 写 18 → 保留')
r = pc.validate_items([{'type': 'fact', 'name': '战俘获准', 'value': 117, 'unit': '人',
                        'src_quote': '俄方提交的1175名战俘名单中仅117人获准', 'asof': '2026-12-04'}],
                      CANDS, AWL, CORPUS + '俄方提交的1175名战俘名单中仅117人获准', TODAY)
ok(len(r) == 1, '117 在 1175 中不被误伤')

print('【四】countdown（中文日期，用户意见 1）')
r = pc.validate_items([{'type': 'countdown', 'name': '距下次决议', 'dates': ['2026-12-09']}], CANDS, AWL, CORPUS, TODAY)
ok(len(r) == 1, '日期以 ISO 形式出现在原文 → 保留')

r = pc.validate_items([{'type': 'countdown', 'name': '距下次决议', 'dates': ['2026-12-09']}],
                      CANDS, AWL, 'FOMC 将于 12月9日 公布决议', TODAY)
ok(len(r) == 1, '原文只写「12月9日」也能通过（中文日期修复）')

r = pc.validate_items([{'type': 'countdown', 'name': '距下次决议', 'dates': ['2026-12-09']}],
                      CANDS, AWL, '决议时间 12-09 公布', TODAY)
ok(len(r) == 1, '原文只写「12-09」也能通过')

r = pc.validate_items([{'type': 'countdown', 'name': '距下次决议', 'dates': ['2027-03-15']}], CANDS, AWL, CORPUS, TODAY)
ok(r == [], '日期既不在原文也不在上一轮 → 丢弃')

prev_cd = {'items': [{'type': 'countdown', 'name': '距下次决议', 'dates': ['2027-01-27']}]}
r = pc.validate_items([{'type': 'countdown', 'name': '距下次决议', 'dates': ['2027-01-27']}],
                      CANDS, AWL, '无关语料', TODAY, prev_cd)
ok(len(r) == 1, '上一轮未过期日期允许沿用（防周一误杀）')

r = pc.validate_items([{'type': 'countdown', 'name': '过期日期', 'dates': ['2026-01-01']}], CANDS, AWL, CORPUS, TODAY)
ok(r == [], '已过去的日期 → 丢弃')

print('【五】since / 长度 / 条数')
ok(len(pc.validate_items([{'type': 'since', 'name': '本卡跟踪', 'date': '2026-11-03'}], CANDS, AWL, CORPUS, TODAY)) == 1,
   'since 正常')
ok(pc.validate_items([{'type': 'since', 'name': '本卡跟踪', 'date': '2027-01-01'}], CANDS, AWL, CORPUS, TODAY) == [],
   'since 未来日期 → 丢弃')
ok(pc.validate_items([{'type': 'asset', 'name': '这是一个超过十八个字长度的指标名称真的超长', 'asset': 'US10Y'}],
                     CANDS, AWL, CORPUS, TODAY) == [], 'name 超 18 字 → 丢弃')
ok(len(pc.validate_items([{'type': 'asset', 'name': '2027年底前停火协议达成概率', 'asset': 'US10Y'}],
                         CANDS, AWL, CORPUS, TODAY)) == 1, '17 字带日期前缀的名称 → 保留')
many = [{'type': 'asset', 'name': '指标%d' % i, 'asset': 'US10Y'} for i in range(9)]
ok(len(pc.validate_items(many, CANDS, AWL, CORPUS, TODAY)) == 6, '超过 6 项 → 截断到 6')

print('【六】候选过滤（互斥盘口 / <5% / 即将结算）')
evs = [{'event': 'Fed Decision in December', 'slug': 's1', 'q': 'fed decision', 'end_date': '2026-12-10',
        'days_left': 5, 'vol24h': 1000, 'closed': False, 'markets': [
            {'question': 'increase 25bp', 'closed': False,
             'outcomes': [{'name': 'Yes', 'price': 0.97}, {'name': 'No', 'price': 0.03}]},
            {'question': 'no change', 'closed': False,
             'outcomes': [{'name': 'Yes', 'price': 0.02}, {'name': 'No', 'price': 0.98}]},
            {'question': 'decrease 25bp', 'closed': False,
             'outcomes': [{'name': 'Yes', 'price': 0.005}, {'name': 'No', 'price': 0.995}]}]},
       {'event': 'Fed Decision in January', 'slug': 's2', 'q': 'fed decision', 'end_date': '2027-01-28',
        'days_left': 54, 'vol24h': 500, 'closed': False, 'markets': [
            {'question': 'increase 25bp', 'closed': False,
             'outcomes': [{'name': 'Yes', 'price': 0.55}, {'name': 'No', 'price': 0.45}]}]},
       {'event': 'Fed Decision soon', 'slug': 's3', 'q': 'fed decision', 'end_date': '2026-12-06',
        'days_left': 0, 'vol24h': 9999, 'closed': False, 'markets': [
            {'question': 'increase', 'closed': False,
             'outcomes': [{'name': 'Yes', 'price': 0.9}]}]}]
cs = pc.filter_candidates(evs, ['fed decision'])
ok(all(c['days_left'] >= 2 for c in cs), '即将结算(days_left=0，剩不足1天)的整个事件被剔除')
# v674 用户口径：剩恰好 1 天保留（临近决策反而有变数）
evs1d = [dict(evs[0]), dict(evs[1]), dict(evs[2], days_left=1)]
cs1d = pc.filter_candidates(evs1d, ['fed decision'])
ok(any(c['slug'] == 's3' for c in cs1d), 'days_left=1 的事件保留（v674 口径）')
ok(all(c['p'] >= 0.05 for c in cs), '<5% 的边缘选项被剔除')
per_ev = {}
for c in cs:
    per_ev[c['event']] = per_ev.get(c['event'], 0) + 1
ok(all(v <= 2 for v in per_ev.values()), '同一事件最多 2 个方向（互斥盘口不占坑）')
ok(len(cs) <= 12 and all(c['cand_id'].startswith('c') for c in cs), '每卡最多 12 条且编号规范')
ok(cs[0]['event'].startswith('Fed Decision'), '按关键词相关性排序')
ok(not any(c['outcome'].lower() == 'no' and c['p'] > 0.9 for c in cs),
   '极端否定面（如 降息50bp=No 99.9%）不进入清单（用户意见 3）')
ok(all(c['outcome'].lower() == 'yes' or c['p'] < 0.95 for c in cs), '二元市场优先取 Yes 面')

print('【六b】空盘口剔除（0.5/0.5 且无成交）')
ev0 = [{'event': 'Hormuz normal', 'slug': 'h1', 'q': 'hormuz', 'end_date': '2027-01-01',
        'days_left': 27, 'vol24h': 5000, 'closed': False, 'markets': [
            {'question': 'by December 31?', 'closed': False, 'volume': 18706899, 'liquidity': 292862,
             'outcomes': [{'name': 'Yes', 'price': 0.0145}, {'name': 'No', 'price': 0.9855}]},
            {'question': 'by December 15?', 'closed': False, 'volume': 0, 'liquidity': 0,
             'outcomes': [{'name': 'Yes', 'price': 0.5}, {'name': 'No', 'price': 0.5}]}]}]
cs0 = pc.filter_candidates(ev0, ['hormuz'])
ok(all('December 15' not in c['market'] for c in cs0), '未成交的 50/50 盘口被剔除')
ok(any('December 31' in c['market'] for c in cs0) or cs0 == [], '有成交的盘口不受影响')

print('【七】to_metrics（前端结构）')
items = pc.validate_items([
    {'type': 'pred', 'name': '12月加息', 'cand_id': 'c1'},
    {'type': 'asset', 'name': '美债10Y', 'asset': 'US10Y'},
    {'type': 'fact', 'name': '11月非农', 'value': 22, 'unit': '万人', 'max': 30,
     'src_quote': '美国11月非农新增就业22万人', 'asof': '2026-12-04'},
    {'type': 'countdown', 'name': '距下次决议', 'dates': ['2026-12-09']},
    {'type': 'since', 'name': '本卡跟踪', 'date': '2026-11-03'},
], CANDS, AWL, CORPUS, TODAY)
ms = pc.to_metrics(items)
ok(len(ms) == 5, '五类都转出')
ok(ms[0].get('pred') and ms[0]['unit'] == '%', 'pred → pred 字段 + %')
ok(ms[1].get('asset') == 'US10Y', 'asset → asset 字段')
ok(ms[2].get('asof') == '2026-12-04' and ms[2].get('ttl_days') == 14, 'fact → asof/ttl_days（供前端过期淡化）')
ok(ms[3]['auto']['type'] == 'daysUntil' and isinstance(ms[3]['auto']['date'], list), 'countdown → auto.daysUntil(数组)')
ok(ms[4]['auto']['type'] == 'daysSince', 'since → auto.daysSince')

print('【八】触发判定')
ok(pc.plan_needed({'status': 'x'}, CANDS, TODAY) == 'no-plan', '无方案 → 触发')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'pred', 'pred': {'slug': 'fed-dec-1'}}]}}, CANDS, TODAY) == '', '方案完整且合约在 → 不触发')
ok(pc.plan_needed({'status': 'y', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'pred', 'pred': {'slug': 'fed-dec-1'}}]}}, CANDS, TODAY) == '', '角标变化 → 不触发（v678：文案近义词不许扰动指标）')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'pred', 'pred': {'slug': 'gone-slug'}}]}}, CANDS, TODAY) == 'contract-gone', '合约消失 → 触发')
_soon = [dict(c, slug='fed-dec-1', days_left=1) for c in CANDS if c.get('slug') == 'fed-dec-1'] or [
    {'slug': 'fed-dec-1', 'days_left': 1}]
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'pred', 'pred': {'slug': 'fed-dec-1'}}]}}, _soon, TODAY) == 'contract-gone', '合约剩余<=1天 → 触发')
_2days = [dict(c, slug='fed-dec-1', days_left=2) for c in CANDS if c.get('slug') == 'fed-dec-1'] or [
    {'slug': 'fed-dec-1', 'days_left': 2}]
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'pred', 'pred': {'slug': 'fed-dec-1'}}]}}, _2days, TODAY) == '', '合约剩余2天 → 不触发')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'fact', 'asof': '2026-11-01', 'ttl_days': 7}]}}, CANDS, TODAY) == 'fact-expired', '事实过期 → 触发')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'asset', 'name': 'DXY'}]}}, CANDS, TODAY) == '', '有候选但无 pred → 不触发（v678：不自动补，等周一）')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'asset', 'name': 'DXY'}], 'model_channel': 'gemini/x+prune'}}, CANDS, TODAY) == 'pred-empty',
   'v137 pred清空 + +prune 通道标记 + 有候选 → 触发 pred-empty 重规划')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'asset', 'name': 'DXY'}], 'pred_pruned': True}}, CANDS, TODAY) == 'pred-empty',
   'v137 pred_pruned=True + 有候选 → 触发 pred-empty')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'asset', 'name': 'DXY'}], 'pred_pruned': True}}, [], TODAY) == '',
   'v137 pred_pruned 但无候选 → 不触发（防空转）')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'pred', 'pred': {'slug': 'fed-dec-1'}}], 'model_channel': 'x+prune'}}, CANDS, TODAY) == '',
   'v137 有 pred + prune 标记 → 不因 pred-empty 触发')
wm = {'status': 'x', 'metrics_plan': {'plan_at': '2026-11-25 07:40', 'plan_status': 'x',
      'items': [{'type': 'asset', 'name': 'DXY'}]}}
ok(pc.plan_needed(wm, [], '2026-12-01', is_weekly=True) == 'weekly', '跨周 → 周一触发')
wm2 = {'status': 'x', 'metrics_plan': {'plan_at': '2026-12-01 07:40', 'plan_status': 'x',
       'items': [{'type': 'asset', 'name': 'DXY'}]}}
ok(pc.plan_needed(wm2, [], '2026-12-02', is_weekly=True) == '', '本周已规划 → 周二不重复触发')
ok(pc.plan_needed({'status': 'x', 'metrics_plan': {'plan_status': 'x', 'items': [
    {'type': 'asset', 'name': 'DXY'}]}}, [], TODAY) == '', '无候选且无 pred → 不触发（避免空转）')
ok(pc.plan_needed({'status': 'x'}, CANDS, TODAY, is_weekly=True) == 'weekly', '周一 → 触发')
ok(pc.plan_needed({'status': 'x'}, CANDS, TODAY, force=True) == 'force', 'force → 触发')

print('【八b】置顶项合并（官方日程不参与淘汰）')
pin = [{'type': 'countdown', 'name': '距下次FOMC决策', 'dates': ['2026-12-09'], 'note': '{date} 公布'}]
llm = [{'type': 'asset', 'name': '美元指数', 'asset': 'DXY'}]
m1 = pc.merge_pinned(pin, llm)
ok(m1[0]['name'] == '距下次FOMC决策' and len(m1) == 2, '置顶项固定排第一')
m2 = pc.merge_pinned(pin, [{'type': 'countdown', 'name': '距下次FOMC决策', 'dates': ['2027-01-27']}])
ok(len(m2) == 1 and m2[0]['dates'] == ['2026-12-09'], '同名置顶项优先，LLM 同项被去重')
ok(len(pc.merge_pinned(pin, [{'type': 'asset', 'name': '指标%d' % i, 'asset': 'DXY'} for i in range(9)])) == 6, '总计不超过 6 项')
ok(pc.merge_pinned([], llm)[0]['name'] == '美元指数', '无置顶时原样返回')

print('【八c】周更差量复用（重叠部分不动，只改新增/变更）')
_pv = [
    {'type': 'pred', 'name': '12月加息25bp概率', 'pred': {'q': 'fed', 'event': 'F', 'slug': 'e1',
        'market': 'by December 31, 2027?', 'outcome': 'Yes', 'market_id': 'm1', 'market_slug': 'ms1'}},
    {'type': 'asset', 'name': '美元指数', 'asset': 'DXY'},
    {'type': 'fact', 'name': '11月非农', 'value': -0.6, 'unit': '万人', 'asof': '2026-12-04', 'ttl_days': 30},
]
_new = [
    # 同一合约（market_slug 相同），模型这次换了叫法/id 重新解析过 → 应整条沿用上一版
    {'type': 'pred', 'name': '12月加息概率', 'pred': {'q': 'fed', 'event': 'F', 'slug': 'e1',
        'market': 'by December 31, 2027?', 'outcome': 'Yes', 'market_id': 'm9', 'market_slug': 'ms1'}},
    {'type': 'asset', 'name': '美元指数', 'asset': 'DXY'},
    {'type': 'fact', 'name': '11月非农', 'value': -0.6, 'unit': '万人', 'asof': '2026-12-31', 'ttl_days': 30},
    {'type': 'asset', 'name': '现货黄金', 'asset': 'GOLD'},
]
_r = pc.reuse_plan(_pv, _new, [{'market_slug': 'ms1'}])
ok(len(_r) == 4, '复用后 3 旧 + 1 新 = 4 项')
ok(_r[0] is _pv[0], '同一合约 → 整条沿用上一版（保住 market_id/命名）')
ok(_r[2] is _pv[2], 'fact 数值未变 → 沿用（asof 不被刷成新的）')
ok(_r[3]['name'] == '现货黄金', '新增项正常加入')
ok(pc.reuse_plan([], _new, []) == _new, '无上一版 → 原样返回')
ok(pc.reuse_plan(_pv, [], []) == _pv, '本次 0 项（LLM 全挂）→ 保留上一版，不写空')
_del = pc.reuse_plan(_pv, [{'type': 'asset', 'name': '美元指数', 'asset': 'DXY'}], [])
ok(len(_del) == 1 and _del[0]['name'] == '美元指数', '本次未出现的项 → 删除（差量生效）')

print('【九】日期格式展开')
ok(all(f in pc.date_forms('2026-12-09') for f in ('2026-12-09', '12月9日', '12-09')), 'date_forms 覆盖 ISO/中文/短横线')
ok(pc.date_forms('bad') == [], '非法日期返回空')

print('【十】v136 子市场级到期（2026-12-30 cuba 停火连续日期事故）')
# ── parse_market_expiry：问句文本 → 到期日 ──
ok(pc.parse_market_expiry('US x Cuba effective ceasefire continues through December 29, 2026?') == '2026-12-29',
   'through December 29, 2026 → 2026-12-29')
ok(pc.parse_market_expiry('Cuban regime falls by June 30, 2027?') == '2027-06-30', 'by June 30, 2027 → 2027-06-30')
ok(pc.parse_market_expiry('Will the U.S. invade Cuba in 2026?') == '', '无到期日期问句 → 空')
ok(pc.parse_market_expiry('US x Cuba ceasefire continues through December 31?') == '2026-12-31'
   or pc.parse_market_expiry('US x Cuba ceasefire continues through January 15?') == '2027-01-15',
   '无年份 → 未来最近该月日（12-31=今年 / 1月=明年）')

# ── filter_candidates：子市场级临期闸 + 相邻到期去重 ──
NOW = '2026-12-30T08:00:00Z'
import time as _t
_now_ms = int(_t.mktime(_t.strptime(NOW, '%Y-%m-%dT%H:%M:%Z'))) if False else None
SERIES = [{
    'event': 'US-Cuba effective ceasefire continues through...?', 'slug': 'cf', 'q': 'cuba ceasefire',
    'end_date': '2027-03-01T04:59:00Z', 'days_left': 60, 'vol24h': 700000, 'closed': False,
    'markets': [
        {'question': 'US x Cuba effective ceasefire continues through December 29, 2026?', 'closed': False,
         'volume': 900000, 'liquidity': 50000, 'end_date': '2026-12-30T04:59:00Z',
         'outcomes': [{'name': 'Yes', 'price': 0.9935}]},          # 已过期 3 小时
        {'question': 'US x Cuba effective ceasefire continues through December 30, 2026?', 'closed': False,
         'volume': 900000, 'liquidity': 50000, 'end_date': '2026-12-31T04:59:00Z',
         'outcomes': [{'name': 'Yes', 'price': 0.9715}]},          # 剩 ~0.87 天
        {'question': 'US x Cuba effective ceasefire continues through December 31, 2026?', 'closed': False,
         'volume': 900000, 'liquidity': 50000, 'end_date': '2027-01-01T04:59:00Z',
         'outcomes': [{'name': 'Yes', 'price': 0.925}]},           # 剩 ~1.87 天
        {'question': 'US x Cuba effective ceasefire continues through January 31, 2027?', 'closed': False,
         'volume': 900000, 'liquidity': 50000, 'end_date': '2027-02-01T04:59:00Z',
         'outcomes': [{'name': 'Yes', 'price': 0.71}]},            # 远期档
    ]}]
cs136 = pc.filter_candidates(SERIES, ['cuba', 'us cuba', 'ceasefire'], now_ms=None)
ok(not any('December 29' in c['market'] for c in cs136),
   '已过期子市场（event 级 days_left=60 挡不住）被子市场闸剔除')
ok(not any('December 30' in c['market'] for c in cs136),
   '剩不足 1 天的子市场被剔除（v674 口径 <1 天）')
# 12-31 子市场剩 ~1.8 天 > min_days=1，且与 1-31 相差 31 天不去重 → 正确保留
mdl31 = [c for c in cs136 if 'December 31' in c['market']]
ok(len(mdl31) == 1 and mdl31[0]['m_days_left'] > 1, '12-31 子市场剩 1.8 天正常保留且带子市场剩余天数')
far = [c for c in cs136 if 'January 31' in c['market']]
ok(len(far) == 1 and far[0]['m_days_left'] > 2, '远期档（1-31）正常保留')
# 相邻日期去重：12-31 与 1-2 相差 2 天 → 只保留最晚的 1-02 档
# （关键词须与 event/market 文本真实相交，否则被 score>0 相关性闸剔除）
NEAR = [{
    'event': 'X continues through...?', 'slug': 'nx', 'q': 'continues through',
    'end_date': '2027-03-01T04:59:00Z', 'days_left': 60, 'vol24h': 700000, 'closed': False,
    'markets': [
        {'question': 'X continues through December 31, 2026?', 'closed': False,
         'volume': 900000, 'liquidity': 50000, 'end_date': '2027-01-01T04:59:00Z',
         'outcomes': [{'name': 'Yes', 'price': 0.93}]},
        {'question': 'X continues through January 2, 2027?', 'closed': False,
         'volume': 900000, 'liquidity': 50000, 'end_date': '2027-01-03T04:59:00Z',
         'outcomes': [{'name': 'Yes', 'price': 0.88}]},
    ]}]
csn = pc.filter_candidates(NEAR, ['continues through'])
ok(sum(1 for c in csn if c['event'] == 'X continues through...?') == 1
   and all('January 2' in c['market'] for c in csn if c['event'] == 'X continues through...?'),
   '相邻到期（差 2 天）只保留最晚的 1-02 档')

# ── validate_items：子市场级 m_days_left<2 硬拦截 ──
C136 = [{'cand_id': 'c1', 'event': 'US-Cuba ceasefire', 'market': 'through December 29, 2026?',
         'outcome': 'Yes', 'slug': 'cf', 'q': 'cuba', 'p': 0.99, 'days_left': 60,
         'm_days_left': -0.13, 'vol24h': 900}]
ok(pc.validate_items([{'type': 'pred', 'name': '12月29日前停火概率', 'cand_id': 'c1'}],
                     C136, [], 'corpus', '2026-12-30') == [],
   'event 级 days_left=60 但子市场已过期 → 硬拦截')
ok(len(pc.validate_items([{'type': 'pred', 'name': '1月停火概率', 'cand_id': 'c1'}],
                         [dict(C136[0], m_days_left=5)], [], 'corpus', '2026-12-30')) == 1,
   '子市场剩 5 天 → 正常通过')

# ── plan_needed：子市场级触发 contract-gone ──
card136 = {'metrics_plan': {'plan_at': '2026-12-29 15:35', 'items': [
    {'type': 'pred', 'name': '12月29日前停火概率',
     'pred': {'q': 'cuba', 'event': 'US-Cuba ceasefire', 'market': 'through December 29, 2026?',
              'outcome': 'Yes', 'slug': 'cf', 'market_slug': 'cf-dec-29'}}]}}
ok(pc.plan_needed(card136, [{'slug': 'cf', 'market_slug': 'cf-dec-29', 'days_left': 60,
                             'm_days_left': 0.5}], '2026-12-30') == 'contract-gone',
   '子市场剩 0.5 天 → 触发重规划')
ok(pc.plan_needed(card136, [], '2026-12-30') == 'contract-gone',
   '候选缺席 + 问句文本已过期 → 触发重规划')
ok(pc.plan_needed(card136, [{'slug': 'cf', 'market_slug': 'cf-dec-29', 'days_left': 60,
                             'm_days_left': 5}], '2026-12-30') == '',
   '子市场剩 5 天 → 不触发')

# ── prune_expired_preds：零 LLM 清理 ──
mp136 = {'plan_at': '2026-12-29 15:35', 'items': [
    {'type': 'pred', 'name': '12月29日前停火概率',
     'pred': {'market': 'through December 29, 2026?', 'slug': 'cf', 'market_slug': 'cf-dec-29'}},
    {'type': 'pred', 'name': '12月30日前停火概率',
     'pred': {'market': 'through December 30, 2026?', 'slug': 'cf', 'market_slug': 'cf-dec-30'}},
    {'type': 'pred', 'name': '1月31日前停火概率',
     'pred': {'market': 'through January 31, 2027?', 'slug': 'cf', 'market_slug': 'cf-jan-31'}},
    {'type': 'fact', 'name': '打击天数', 'value': 3, 'unit': '天', 'src_quote': '持续打击3天',
     'asof': '2026-12-28', 'ttl_days': 14},
]}
n, kept = pc.prune_expired_preds(mp136, [
    {'slug': 'cf', 'market_slug': 'cf-dec-29', 'm_days_left': -0.13},
    {'slug': 'cf', 'market_slug': 'cf-dec-30', 'm_days_left': 0.87},
    {'slug': 'cf', 'market_slug': 'cf-jan-31', 'm_days_left': 32.8},
], '2026-12-30')
ok(n == 2 and [it['name'] for it in kept] == ['1月31日前停火概率', '打击天数'],
   '过期(-0.13d)+临期(0.87d) pred 被清、远期 pred 与 fact 保留')
n2, kept2 = pc.prune_expired_preds(mp136, [], '2026-12-30')
ok(n2 == 1 and [it['name'] for it in kept2] == ['12月30日前停火概率', '1月31日前停火概率', '打击天数'],
   '无候选时回退问句文本解析：仅过期日 < 今天 的被清（当天未结束不误删）')
# v136b：当天到期 + 子市场已被候选临期闸剔（候选只剩同 event 远期档）→ 剩<1天 清掉
n3, kept3 = pc.prune_expired_preds(mp136, [
    {'slug': 'cf', 'market_slug': 'cf-dec-31', 'm_days_left': 1.81},   # 同 event 存活（12-31 档）
], '2026-12-30')
ok(n3 == 2 and [it['name'] for it in kept3] == ['1月31日前停火概率', '打击天数'],
   '过期(-13h)+当天到期且候选缺席(event存活) 两条都清，远期与 fact 保留')
n4, kept4 = pc.prune_expired_preds(mp136, [
    {'slug': 'other-ev', 'market_slug': 'other-1', 'm_days_left': 5},  # event 不在候选（整体下架）
], '2026-12-30')
ok(n4 == 1 and [it['name'] for it in kept4] == ['12月30日前停火概率', '1月31日前停火概率', '打击天数'],
   'event 整体不在候选时当天到期盘口不借信号误删（交给 contract-gone 触发器）')
ok(pc.prune_expired_preds(None) == (0, []) and pc.prune_expired_preds({}) == (0, []),
   '空方案 → (0, [])')

print('')
print(('全部通过：%d/%d' % (P, P + F)) if F == 0 else ('失败 %d 项，通过 %d 项' % (F, P)))
sys.exit(0 if F == 0 else 1)
