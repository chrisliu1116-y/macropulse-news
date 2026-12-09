# -*- coding: utf-8 -*-
"""Part B 纯逻辑层（无网络 / 无 LLM / 无文件 IO），供单测直接 import。

包含五件事：
  1. 中文日期多格式匹配（用户意见 1：中文快讯不会写 2026-12-09）
  2. 候选过滤（互斥盘口每事件最多 2 个、<5% 边缘选项剔除、即将结算剔除）
  3. 指标校验（pred 只认 cand_id、fact 必须原文引用、countdown 日期必须在原文/上一轮出现）
  4. 转前端 metrics 结构（前端渲染层零改动）
  5. 触发判定（周一 / 角标变化 / 合约消失 / fact 过期 / 无方案）
"""

import re

TYPES = ('pred', 'asset', 'fact', 'countdown', 'since')
MAX_ITEMS = 6
DEFAULT_COLORS = {'pred': '#8ce99a', 'asset': '#63e6be', 'fact': '#91a7ff',
                  'countdown': '#ffd43b', 'since': '#b197fc'}


def _s(v):
    return str(v if v is not None else '').strip()


def _days_between(d1, d2):
    """两个 ISO 日期相差天数（d2 - d1），解析失败返回 0。"""
    try:
        a = [int(x) for x in d1.split('-')]
        b = [int(x) for x in d2.split('-')]
        import datetime
        return (datetime.date(*b) - datetime.date(*a)).days
    except Exception:
        return 0


def date_forms(iso):
    """把 ISO 日期展开成中文快讯常见写法，任一命中即视为原文出现过。"""
    m = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2})', _s(iso))
    if not m:
        return []
    y, mo, d = m.group(1), int(m.group(2)), int(m.group(3))
    return ['%s-%02d-%02d' % (y, mo, d), '%s/%d/%d' % (y, mo, d), '%s/%02d/%02d' % (y, mo, d),
            '%d月%d日' % (mo, d), '%02d月%02d日' % (mo, d),
            '%d-%d' % (mo, d), '%02d-%02d' % (mo, d), '%d/%d' % (mo, d)]


def date_in_corpus(iso, corpus):
    return any(f and f in (corpus or '') for f in date_forms(iso))


def filter_candidates(events, keywords, min_p=0.05, max_p=0.99, max_per_event=2,
                      max_per_card=12, min_days=1, min_market_vol=500):
    # 【v674 · 2026-12-09 用户口径】min_days 2→1：原先剩 <2 天的合约就剔除，
    # 导致 FOMC 当天（剩 0.7 天）的 12 月加息合约消失。用户明确「临近决策反而
    # 有变数，小于一天的时候再拿掉，除非合约本身不存在」——改为剩 >=1 天保留，
    # <1 天才剔除；closed=true（合约不存在/已结算）仍由下方第一道闸剔除。
    """Gamma 事件 → 候选清单（cand_id 就是给 LLM 选的编号）。

    选法（关键）：每个子市场优先取**肯定面（Yes）**的概率，代表「该事件发生」；
    非二元市场（候选人/比分等）则取概率最高的 1~2 个选项。
    这样不会出现「降息50bp = No 99.9%」这种毫无信息量的极端否定面
    （用户意见 3：互斥盘口不占坑、边缘选项不占位置）。
    """
    kwl = [k.lower() for k in (keywords or []) if k]
    picked = []
    for ev in (events or []):
        if not isinstance(ev, dict) or ev.get('closed'):
            continue
        days = ev.get('days_left')
        if days is not None and days < min_days:
            continue
        rows = []
        for m in (ev.get('markets') or []):
            if m.get('closed'):
                continue
            outs = []
            for o in (m.get('outcomes') or []):
                try:
                    p = float(o.get('price'))
                except (TypeError, ValueError):
                    continue
                outs.append({'name': str(o.get('name') or ''), 'price': p})
            if not outs:
                continue
            # v665【空盘口剔除】新建未交易的盘口 prices 恒为 0.5/0.5、volume=0、liquidity=0，
            # 当成真实概率会显示「50.0%」误导（2026-12-05 用户实录霍尔木兹 12-15 盘口）。
            if ('volume' in m) or ('liquidity' in m):   # 源没给成交量时不做空盘口判断（未知不拦）
                try:
                    _mv = float(m.get('volume') or 0) + float(m.get('liquidity') or 0)
                except (TypeError, ValueError):
                    _mv = 0.0
                if _mv < min_market_vol:
                    continue
            yes = [o for o in outs if o['name'].strip().lower() == 'yes']
            if yes:
                cands = yes[:1]                      # 二元市场：只取「发生」的概率
            else:
                cands = sorted(outs, key=lambda o: -o['price'])[:2]
            for o in cands:
                p = o['price']
                if p < min_p or p > max_p:           # 边缘/几近确定 → 不占位置
                    continue
                rows.append({'event': ev.get('event'), 'slug': ev.get('slug'),
                             'q': ev.get('q') or (keywords[0] if keywords else ''),
                             'market': m.get('question'), 'outcome': o['name'],
                             # v667【稳定身份】标题会变、含正则元字符；id/slug 不会。
                             # 前端优先按 market_id → market_slug 认盘口，从根上避免
                             # 「2027? 的 ? 让 7 可选 → 选到 2026」这类年份错配。
                             'market_id': m.get('id'), 'market_slug': m.get('slug'),
                             'p': round(p, 4), 'end_date': ev.get('end_date'),
                             'days_left': days, 'vol24h': ev.get('vol24h') or 0})
        rows.sort(key=lambda r: -r['p'])
        picked.extend(rows[:max_per_event])

    def score(r):
        t = (r.get('event') or '').lower()
        q = (r.get('market') or '').lower()
        return sum(2 for k in kwl if k in t) + sum(1 for k in kwl if k in q)

    # 只保留与该卡关键词真正相关的行：否则高成交池里的比特币/大选等会白占位置
    picked = [r for r in picked if score(r) > 0]
    picked.sort(key=lambda r: (-score(r), -(r.get('vol24h') or 0), -r['p']))
    out = []
    for i, r in enumerate(picked[:max_per_card], 1):
        r = dict(r)
        r['cand_id'] = 'c%d' % i
        out.append(r)
    return out


def _num_consistent(value, unit, quote):
    """数值必须与引用原文里的数字一致（防 18亿 被写成 1.8亿 这类单位错位）。
    规则：value 直接命中原文某个数字即通过；unit 为 % 时额外允许 ×100 / ÷100；
    引文里没有任何数字（如「达成协议」）则不校验。"""
    nums = []
    for x in re.findall(r'\d+(?:\.\d+)?', str(quote or '').replace(',', '')):
        try:
            nums.append(float(x))
        except ValueError:
            pass
    if not nums:
        return True
    cand = [float(value)]
    if '%' in str(unit or ''):
        cand += [float(value) * 100, float(value) / 100]
    for c in cand:
        for n in nums:
            if abs(n - c) < 1e-6:
                return True
    return False


def validate_items(items, cands, asset_wl, corpus, today, prev_plan=None):
    """逐项校验，任何一项不合规就丢那一项；全丢光返回 []（前端回落 events.js）。"""
    prev_items = (prev_plan or {}).get('items') or []
    prev_facts = [_s(i.get('src_quote')) for i in prev_items
                  if isinstance(i, dict) and i.get('type') == 'fact' and i.get('src_quote')]
    prev_dates = set()
    for i in prev_items:
        if isinstance(i, dict) and i.get('type') == 'countdown':
            for d in (i.get('dates') or []):
                if _s(d) >= _s(today):
                    prev_dates.add(_s(d))
    cmap = {}
    for c in (cands or []):
        if isinstance(c, dict) and c.get('cand_id'):
            cmap[c['cand_id']] = c
    awl = set(asset_wl or [])
    out = []
    for it in (items or [])[:MAX_ITEMS]:
        if not isinstance(it, dict):
            continue
        t = _s(it.get('type'))
        name = _s(it.get('name'))
        if t not in TYPES or not (2 <= len(name) <= 18):
            continue
        note = _s(it.get('note'))[:30]

        if t == 'pred':
            c = cmap.get(_s(it.get('cand_id')))
            if not c:
                continue                                  # 编造的编号 → 丢
            if c.get('days_left') is not None and c['days_left'] < 2:
                continue                                  # 用户意见 4：即将结算硬拦截
            _pred = {'q': c.get('q'), 'event': c.get('event'),
                     'market': c.get('market'), 'outcome': c.get('outcome'),
                     'slug': c.get('slug')}
            # v667：带上稳定身份，前端优先按 id/slug 认盘口（标题只作最后兜底）
            if c.get('market_id'):
                _pred['market_id'] = c.get('market_id')
            if c.get('market_slug'):
                _pred['market_slug'] = c.get('market_slug')
            out.append({'type': 'pred', 'name': name, 'note': note,
                        'pred': {k: v for k, v in _pred.items() if v}})

        elif t == 'asset':
            a = _s(it.get('asset'))
            if a not in awl:
                continue
            out.append({'type': 'asset', 'name': name, 'note': note, 'asset': a})

        elif t == 'fact':
            q = _s(it.get('src_quote'))
            if len(q) < 6:
                continue
            if not (q in (corpus or '') or q in prev_facts):
                continue                                  # 原文找不到且不是上一轮沿用 → 丢
            try:
                v = float(it.get('value'))
            except (TypeError, ValueError):
                continue
            if not _num_consistent(v, it.get('unit'), q):
                continue                              # 数值与原文不一致 → 丢（防单位错位）
            asof = _s(it.get('asof')) or _s(today)
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', asof) or asof > _s(today):
                continue
            try:
                ttl = int(it.get('ttl_days') or 14)
            except (TypeError, ValueError):
                ttl = 14
            ttl = max(3, min(60, ttl))
            mx = it.get('max')
            try:
                mx = float(mx) if mx is not None else None
            except (TypeError, ValueError):
                mx = None
            out.append({'type': 'fact', 'name': name, 'value': v,
                        'unit': _s(it.get('unit'))[:4], 'max': mx,
                        'src_quote': q, 'asof': asof, 'ttl_days': ttl,
                        'note': '截至 %s · %s' % (asof[5:], note) if note else '截至 %s' % asof[5:]})

        elif t == 'countdown':
            ds = []
            for d in (it.get('dates') or []):
                d = _s(d)
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d) or d < _s(today):
                    continue
                if date_in_corpus(d, corpus) or d in prev_dates:
                    ds.append(d)
            if not ds:
                continue
            out.append({'type': 'countdown', 'name': name, 'dates': sorted(set(ds)), 'note': note})

        elif t == 'since':
            d = _s(it.get('date'))
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d) or d > _s(today):
                continue
            try:
                mx = int(it.get('max') or 60)
            except (TypeError, ValueError):
                mx = 60
            out.append({'type': 'since', 'name': name, 'date': d, 'max': mx, 'note': note})
    return out


def to_metrics(items, color_map=None):
    """校验后的 items → 前端 events.js 的 metrics 结构（渲染层零改动）。"""
    out = []
    for it in (items or []):
        t = it.get('type')
        name = it.get('name')
        note = it.get('note') or ''
        col = (color_map or {}).get(name) or DEFAULT_COLORS.get(t, '#91a7ff')
        if t == 'pred':
            out.append({'name': name, 'value': 0, 'unit': '%', 'note': note,
                        'color': col, 'pred': it.get('pred')})
        elif t == 'asset':
            out.append({'name': name, 'value': 0, 'note': note,
                        'color': col, 'asset': it.get('asset')})
        elif t == 'fact':
            m = {'name': name, 'value': it.get('value'), 'unit': it.get('unit') or '',
                 'note': note, 'color': col, 'asof': it.get('asof'),
                 'ttl_days': it.get('ttl_days', 14)}
            if it.get('max') is not None:
                m['max'] = it['max']
            out.append(m)
        elif t == 'countdown':
            out.append({'name': name, 'value': 0, 'unit': '天', 'note': note, 'color': col,
                        'auto': {'type': 'daysUntil', 'date': it.get('dates'), 'note': note}})
        elif t == 'since':
            out.append({'name': name, 'value': 0, 'unit': '天', 'note': note, 'color': col,
                        'max': it.get('max') or 60,
                        'auto': {'type': 'daysSince', 'date': it.get('date')}})
    return out


def _iso_week(s):
    """'YYYY-MM-DD HH:MM' → (ISO年, 周序)；解析失败返回 None。"""
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})', _s(s))
    if not m:
        return None
    import datetime as _dt
    try:
        y, w, _ = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isocalendar()
        return (y, w)
    except Exception:
        return None


def plan_needed(card, cands, today, is_weekly=False, force=False):
    """返回触发原因字符串；空串表示本轮不规划（零 LLM）。

    v678【只保留 4 条硬触发】用户 2026-12-05 拍板：
      文案一天三班，LLM 偶尔换个近义词（"升温"→"强化"）就改角标；
      若把角标变化当触发条件，指标会被迫按天重规划，违背"低频更新"初衷。
      因此**删掉 status-changed**，也删掉 pred-missing（同上，属于可自愈的小缺）。
      自动触发只剩：
        1. 周一早班（每周一次，ISO 周判重）
        2. Polymarket 合约下架 / 剩余 <=1 天
        3. 静态事实过期
        4. 首次无方案
      force=True 是手动显式入口（APP 更新按钮 / --force），不算自动触发，保留。
    """
    if force:
        return 'force'
    mp = (card or {}).get('metrics_plan') or {}
    items = mp.get('items') or []

    # ① 周一早班：每周只跑一次（本周已有 plan_at 就不再因"周一"重复触发）
    if is_weekly:
        if not items or _iso_week(mp.get('plan_at')) != _iso_week(_s(today)):
            return 'weekly'

    # ④ 首次无方案（放在合约/事实之前：连方案都没有就没得检查）
    if not items:
        return 'no-plan'

    # ② 合约下架 或 剩余 <=1 天
    cmap = {}
    for c in (cands or []):
        if isinstance(c, dict) and c.get('slug'):
            cmap[c['slug']] = c
    for it in items:
        if isinstance(it, dict) and it.get('type') == 'pred':
            sl = ((it.get('pred') or {}).get('slug'))
            if not sl:
                continue
            c = cmap.get(sl)
            if c is None:                       # 下架 / 已结算 / 不再在候选清单
                return 'contract-gone'
            dl = c.get('days_left')
            if dl is not None:
                try:
                    if int(dl) <= 1:            # 剩余 <=1 天，即将结算
                        return 'contract-gone'
                except (TypeError, ValueError):
                    pass

    # ③ 静态事实过期
    for it in items:
        if isinstance(it, dict) and it.get('type') == 'fact':
            asof = _s(it.get('asof'))
            ttl = it.get('ttl_days') or 14
            try:
                ttl = int(ttl)
            except (TypeError, ValueError):
                ttl = 14
            if asof and _days_between(asof, _s(today)) > ttl:
                return 'fact-expired'

    return ''


def _pred_key(it):
    p = (it or {}).get('pred') or {}
    return '|'.join([_s(p.get('market_slug')), _s(p.get('slug')),
                     _s(p.get('market')), _s(p.get('outcome'))])


def reuse_plan(prev_items, new_items, cands=None, max_items=MAX_ITEMS):
    """v667b【差量生效】同键沿用、新键新增、旧键缺席即删除。

    用户口径（2026-12-05）：「重叠的部分就不需要去改……如果有新加入的或者要删掉的，
    再去做变更就好了」。所以这里**不做"补回"**——上一版有、这次没有 = 用户/模型要删的，
    就该删（典型：过时的 9月JOLTS 不要因为模型这次没提就被强留下来）。

    唯一例外：本次一个合格项都没有（LLM 全挂 / 全被校验丢弃）→ 返回上一版，
    绝不用空方案覆盖（否则一次失败就把图表清空）。

    复用键：
      · pred：market_slug / slug / market+outcome —— 同一合约整条沿用
        （保住 market_id、保住命名，避免模型每周换叫法/换年份导致图表跳变）
      · 其它：type + name —— 同名沿用；fact 数值变了才用新值
    """
    prev = [x for x in (prev_items or []) if isinstance(x, dict)]
    new = [x for x in (new_items or []) if isinstance(x, dict)]
    if not new:
        return prev[:max_items]
    idx_pred, idx_name = {}, {}
    for it in prev:
        if it.get('type') == 'pred':
            idx_pred[_pred_key(it)] = it
        else:
            idx_name[(it.get('type'), _s(it.get('name')))] = it
    out = []
    for it in new:
        t = it.get('type')
        if t == 'pred':
            old = idx_pred.get(_pred_key(it))
            out.append(old if old else it)            # 同合约沿用；新合约才新增
            continue
        k2 = (t, _s(it.get('name')))
        old = idx_name.get(k2)
        if not old:
            out.append(it)                            # 新指标
        elif t == 'fact' and _s(old.get('value')) != _s(it.get('value')):
            out.append(it)                            # 数值变了 → 更新
        else:
            out.append(old)                           # 同名同值 → 沿用
    return out[:max_items]


# 【v672 · 2026-12-08 用户拍板指标顺序】
# 展示规则：**实时行情最前 → 预测市场(Polymarket)次之 → 静态事实 → 倒计时/计时**，
# 官方置顶项（pinned，如 FOMC 倒计时）恒排第一，不参与排序。
# 事故：huang 卡 asset/asset/fact/fact/pred，Polymarket 被两条静态事实挤到最末，
# 用户明确要求"实时数据在前面、Polymarket 别太靠后"，并要求以后指标更新都遵循。
TYPE_RANK = {'asset': 0, 'pred': 1, 'fact': 2, 'countdown': 3, 'since': 4}


# 【v674 存量方案兜底】pinned 标记是 v672 才写入的，存量 metrics_plan
# （如 fed 2026-12-08 15:34 那份）没有该字段 → order_items 把官方置顶的
# 「距下次FOMC决策」当普通 countdown 排到末尾（用户 12-09 截图实测）。
# 这里按**已知官方置顶项名称**兜底识别（与 plan_config.pinned_metrics 对齐），
# 不依赖新标记；新增置顶项时同步在此登记即可。
PINNED_NAMES = ('距下次FOMC决策',)


def _is_pinned(x):
    if not isinstance(x, dict):
        return False
    if x.get('pinned'):
        return True
    return str(x.get('name') or '') in PINNED_NAMES


def order_items(items):
    """稳定排序：pinned 恒在前，其余按 TYPE_RANK（同类型保持原相对顺序）。
    兼容存量方案：无 pinned 标记时按 PINNED_NAMES 名称兜底。"""
    items = list(items or [])
    pinned = [x for x in items if _is_pinned(x)]
    rest = [x for x in items if not _is_pinned(x)]
    rest.sort(key=lambda x: TYPE_RANK.get(str((x or {}).get('type') or ''), 9))
    return pinned + rest


def merge_pinned(pinned, items, max_items=MAX_ITEMS):
    """固定置顶项（官方日程）优先，不参与 LLM 淘汰；再拼 LLM 项，按 name 去重，总计 <= max_items。
    v672：pinned 项打 `pinned: True` 标记，供 order_items 恒置顶。"""
    out, names = [], set()
    for it in (pinned or []):
        if isinstance(it, dict) and _s(it.get('name')):
            n = _s(it.get('name'))
            if n in names:
                continue
            _d = dict(it); _d['pinned'] = True
            out.append(_d); names.add(n)
    for it in (items or []):
        if len(out) >= max_items:
            break
        n = _s((it or {}).get('name'))
        if not n or n in names:
            continue
        out.append(it); names.add(n)
    return order_items(out[:max_items])


def salvage_items(text):
    """从被截断的 JSON 里抢救「完整对象」：逐个扫描 items 数组中的 {...}，
    能独立解析的保留，尾部残缺的丢弃（绝不猜测/补全内容）。"""
    import json as _json
    t = str(text or '')
    t = re.sub(r'\u003cthink\u003e[\s\S]*?\u003c/think\u003e', '', t, flags=re.I)
    t = t.replace('```json', '').replace('```JSON', '').replace('```', '')
    i = t.find('"items"')
    if i < 0:
        return []
    a = t.find('[', i)
    if a < 0:
        return []
    out, depth, start, in_str, esc = [], 0, None, False, False
    for idx in range(a + 1, len(t)):
        ch = t[idx]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            if depth == 0:
                start = idx
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0 and start is not None:
                try:
                    obj = _json.loads(t[start:idx + 1])
                    if isinstance(obj, dict):
                        out.append(obj)
                except Exception:
                    pass
                start = None
        elif ch == ']' and depth == 0:
            break
    return out


def extract_json(text):
    """从模型输出里取第一个合法 JSON 对象（剥 think 标签与代码围栏，括号配对解析）。"""
    import json as _json
    if not text:
        return None
    t = str(text)
    t = re.sub(r'<think>[\s\S]*?</think>', '', t, flags=re.I)
    t = re.sub(r'<think>[\s\S]*$', '', t, flags=re.I)
    t = t.replace('```json', '').replace('```JSON', '').replace('```', '')
    dec = _json.JSONDecoder()
    for m in re.finditer(r'\{', t):
        try:
            obj, _ = dec.raw_decode(t[m.start():])
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None
