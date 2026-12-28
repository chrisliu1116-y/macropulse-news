# -*- coding: utf-8 -*-
"""Phase 2 影子模式：Polymarket 主动雷达（只读，不写生产卡）

链路（用户 2026-11-21 拍板）：
  Gamma API 直连(24h成交额>=40万美元)
    → 四大财经白名单硬过滤(中英双语,剔除体育/娱乐/纯币价/纯股价押注)
    → CF __news 池 48h 交叉验证(含 B 级 >=2 条)
    → 语义复核走普通档降级链 chat()（v565b 用户拍板：与新卡判定同一规则）
    → 输出影子报告到 JSON + 日志，绝不写生产卡片/前端推送。

链路说明（v565b 变更）：
  · 语义复核改用 llm_pool.chat()：Groq qwen3.8-27b 主 → Gemini lite 兜底 → 智谱最后。
    之前只调 _zhipu() 单通道，智谱挂了复核就空转；现与新卡判定(场景③)同一套规则。
  · 影子模式不变：本脚本只写 --out 指定的报告文件，不改 events_daily.json
"""
import os, sys, json, time, re, argparse, urllib.request
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from llm_pool import chat                        # v565b: 普通档降级链 Groq主→Gemini→智谱

GAMMA = 'https://gamma-api.polymarket.com/events'
EDGE_NEWS = 'https://macropulse-api.pages.dev/__news'   # 复用 build_news_map.py 的链路
UA = {'User-Agent': 'mp-evolve', 'Accept': 'application/json'}      # CF __news 用
GAMMA_UA = {'User-Agent': 'mp-evolve'}   # Gamma API 对 Accept:application/json 会回 406（实测），只带 UA
VOL_THRESHOLD = 400000        # 用户拍板：40万美元宽初筛（45万的 Nvidia 事件不能被50万漏掉）
DISTANT_DAYS = 180            # 超半年=远期盘口标记；不硬切（huang 的 2028-01 endDate 也要保留），
                              # 只打 distant 标记交智谱复核「是否无近期催化」。
# CF 交叉验证的宽泛词停词表（v2 收紧）：这些词命中 CF 新闻池不算「国内真在关注该事件」
# ——如 president/election 会命中「萨尔瓦多总统/乌克兰总统」等完全无关新闻。
GENERIC_STOP = {
    'president', 'presidential', 'election', 'nominee', 'policy', 'tariff', 'trade',
    'war', 'conflict', 'strike', 'ceasefire', 'continues', 'through', 'signed',
    'decision', 'rate', 'interest', 'inflation', 'recession', 'treasury', 'dollar',
    'resign', 'appoint', 'merger', 'acquisition', 'antitrust', 'next', 'named',
    'before', 'will', 'end', 'price', 'above', 'this', 'that', 'what', 'who',
    'how', 'and', 'for', 'from', 'into', 'signed', 'law', 'act', 'december',
}
# 只保留「专名/具体实体」类白名单词用于 CF 匹配（机构/人名/地名/法案名），
# 不使用 election/president/war 等通用类别词。
ENTITY_WHITELIST = {
    'fomc', 'fed', 'powell', 'nvidia', 'tesla', 'openai', 'microsoft', 'apple', 'google',
    'iran', 'israel', 'ukraine', 'russia', 'taiwan', 'china', 'opec', 'hormuz',
    'clarity act', 'jensen', 'huang', 'musk', 'trump', 'putin', 'zelensky',
    'cuba', 'cuban', 'havana',
}

# 四大财经白名单（中英双语关键词）——事件驱动型盘口才放行
_WL = {
    'macro_central': [  # 宏观/央行
        'fed', 'fomc', 'rate decision', 'interest rate', 'inflation', 'cpi', 'powell',
        'recession', 'treasury', 'dollar', '央行', '加息', '降息', '利率', '通胀', '联储',
        '美联储', '货币政策', '经济衰退', '国债收益率',
    ],
    'geo_energy': [     # 地缘/能源
        'war', 'ceasefire', 'conflict', 'invasion', 'strike', 'sanction', 'blockade',
        'strait', 'oil', 'opec', 'iran', 'israel', 'russia', 'ukraine', 'china', 'taiwan',
        '战争', '停火', '冲突', '制裁', '封锁', '海峡', '能源', '原油', '石油', '地缘',
        '伊朗', '以色列', '俄乌', '台海', 'invade', 'invasion', 'cuba', 'cuban', '古巴',
    ],
    'tech_major': [     # 科技巨头重大变故
        'ceo', 'resign', 'step down', 'appoint', 'merger', 'acquisition', 'antitrust',
        'nvidia', 'tesla', 'apple', 'microsoft', 'openai', 'meta', 'google',
        'CEO', '辞职', '卸任', '接任', '任命', '并购', '收购', '反垄断',
        '英伟达', '特斯拉', '苹果', '微软', ' OpenAI', '谷歌',
    ],
    'policy': [         # 重大政经政策
        'election', 'president', 'policy', 'tariff', 'trade deal', 'legislation', 'bill',
        'government shutdown', 'clarity act', 'signed into law',
        '大选', '选举', '总统', '政策', '关税', '贸易', '法案', '签署', '政府停摆',
    ],
}
# 硬剔除：体育/娱乐/纯币价/纯股价押注
_BLACK = [
    r'\bvs\.?\b', r'\bv\.?s\.?\b', 'nba', 'wnba', 'nfl', 'mlb', 'nhl', 'soccer', 'football',
    'basketball', r'game \d', 'super bowl', 'world series',
    '体育', '篮球', '足球', '棒球', '比赛', '胜负',
    'oscar', 'grammy', 'emmy', 'movie', 'album', 'celebrity',
    '奥斯卡', '格莱美', '电影', '专辑', '明星', '娱乐',
    r'bitcoin (price|above|hit)', r'btc (price|above)', r'price will bitcoin',
    r'price of (bitcoin|eth)', r'ethereum price',
    # 「纯股价押注」指「某股涨到X美元」这类数字盘口，不是「某人回任CEO」事件
    r'(stock|shares?) (price|above|hit)', r'price will (nvda|tsla|aapl)',
    '比特币价格', '币价', '股价涨', '股价跌', '涨到', '跌到',
]
_BLACK_RE = [re.compile(x, re.I) for x in _BLACK]


# 已有卡的英文别名映射（中英双语去重）：Polymarket 盘口多为英文标题，
# 而卡 title/core_subject 是中文，必须先映射才能判重。
CARD_EN_ALIASES = {
    'fed':      ['fed', 'fomc', 'federal reserve', 'powell', 'interest rate', 'rate decision'],
    'iran':     ['iran', 'israel', 'hormuz', 'iranian', 'israeli', 'ceasefire'],
    'ukraine':  ['ukraine', 'russia', 'putin', 'zelensky', 'ukrainian', 'russian'],
    'apec':     ['apec', 'asia pacific', '领导人会议'],
    'huang':    ['huang', 'jensen', 'nvidia', 'rejoins nvidia'],
    'cuba':     ['cuba', 'cuban', 'havana', 'us cuba', 'us strike on cuba'],
}
# v673【中英实体别名·两层架构】
# 第一层：全量静态基础表 data/radar_en_cn_table.json（国家/地区/热点/组织/商品/科技AI/人物，
#   约 800+ 条英文词形 → 中文别名；零延迟零成本，覆盖 90%+ 场景）。
# 第二层：静态表未在 CF 48h 池命中时，走轻量 LLM 抽取 2-4 个中文核心实体词并持久化缓存
#   （data/radar_en_cn_cache.json，LRU 500），见下方 resolve_llm_keywords / apply_llm_fallback。
_LEGACY_EN_CN_ALIAS = {
    'cuba': ['古巴'], 'cuban': ['古巴'], 'havana': ['哈瓦那'],
}
TABLE_PATH = os.path.join(HERE, '..', 'data', 'radar_en_cn_table.json')
CACHE_PATH = os.environ.get('MP_RADAR_CACHE', '').strip() or os.path.join(
    HERE, '..', 'data', 'radar_en_cn_cache.json')


def load_static_alias_table(path=None):
    """读取静态基础表 + 内置兜底别名；失败返回内置字典（不抛异常）。"""
    out = {}
    p = path or TABLE_PATH
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
        al = d.get('aliases') if isinstance(d, dict) else None
        if isinstance(al, dict):
            for k, v in al.items():
                if not isinstance(k, str) or not k.strip():
                    continue
                if isinstance(v, str):
                    v = [v]
                if not isinstance(v, list):
                    continue
                cn = [str(x).strip() for x in v if str(x).strip()]
                if cn:
                    out[k.strip().lower()] = cn
    except Exception as e:
        print('[radar] 静态中英表加载失败，使用内置兜底: %s' % e)
    for k, v in _LEGACY_EN_CN_ALIAS.items():
        lst = out.setdefault(k, [])
        for x in v:
            if x not in lst:
                lst.append(x)
    return out


EN_CN_ALIAS = load_static_alias_table()
# 供短语/缩写扫描的英文 key（按长度倒序：多词短语优先；不含中文 key）
_SCAN_KEYS = sorted(
    [k for k in EN_CN_ALIAS if re.fullmatch(r"[a-z0-9 .'+\-]+", k) and len(k) >= 2],
    key=lambda x: (-len(x), x)
)


def load_existing_cards():
    """从 events_daily.json 读现有卡做去重。返回 [{id,title,keys}]。
    keys 含英文别名，确保英文盘口能判重。只标注不写回。
    v537 修复：删除失效的 load_h5_event_themes import（该函数早已从 event_incubator 移除，
    每班打印 ImportError）。events_daily.json 已含全部5张卡（含 huang），是完整卡池。"""
    cards = []
    # 动态卡池 events_daily.json（title / scope.core_subject / facts 主题）
    # v537：本仓库路径优先——原本地绝对路径是给 Windows 调试用的，会先命中主站旧4卡
    # （缺 huang）导致去重漏卡；GHA 上该路径不存在会 fallback，但顺序修正后更稳妥。
    for p in (os.path.join(HERE, '..', 'data', 'events_daily.json'),
              r'E:/WorkBuddy工作区/2026-11-03-23-29-44/data/events_daily.json'):
        try:
            with open(p, encoding='utf-8') as f:
                d = json.load(f)
            for cid, c in (d.get('cards') or {}).items():
                sc = c.get('scope') or {}
                keys = ([sc.get('core_subject', '')] if isinstance(sc, dict) else [])
                keys = [k for k in keys if k] + CARD_EN_ALIASES.get(cid, [])
                cards.append({'id': cid, 'title': c.get('title') or '', 'keys': keys})
            break
        except Exception:
            continue
    return cards


def match_existing(ev_title, entities, existing_cards):
    """判断候选盘口是否已被现有卡覆盖。用实体词双池匹配，返回 (bool, 匹配到的卡)。"""
    t = (ev_title or '').lower()
    for card in existing_cards:
        # 标题实体重合
        for w in entities:
            if len(w) >= 3 and w.lower() in t and w.lower() in (card.get('title') or '').lower():
                return True, card['id'] + ':' + card.get('title', '')[:20]
        # newsKeys 命中（events.js 的关键词，如 '英伟达'/'NVIDIA'/'Jensen'）
        for kw in (card.get('keys') or []):
            kw = str(kw).strip()
            if len(kw) >= 3 and (kw.lower() in t or any(kw.lower() in w.lower() for w in entities)):
                return True, card['id'] + ':' + kw[:20]
    return False, None


def bjnow():
    return datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')


def get_json(url, headers=UA, timeout=25, retries=3):
    """带重试：Gamma API 偶发 SSL EOF / RemoteDisconnected（Phase1 实测过）。
    失败时指数退避 1s/2s/4s，避免把偶发断连当成「无候选」。"""
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception as e:
            last = e
            if i < retries - 1:
                time.sleep(2 ** i)
    raise last


def whitelist(title):
    """返回命中的白名单类别；命中黑名单或不属于4类 → None"""
    t = title or ''
    for rx in _BLACK_RE:
        if rx.search(t):
            return None
    for cat, kws in _WL.items():
        for kw in kws:
            if kw.lower() in t.lower():
                return cat
    return None


def fetch_polymarket():
    # limit=60 实测触发 HTTP 406（Gamma 上限约 50），用 30（Phase1 已验证稳定）
    url = (GAMMA + '?closed=false&order=volume24hr&ascending=false'
           '&limit=30&select=id,title,slug,volume24hr,endDate,markets,closed')
    d = get_json(url, headers=GAMMA_UA)
    out, below = [], []
    for e in (d if isinstance(d, list) else []):
        try:
            v = float(e.get('volume24hr') or 0)
        except (TypeError, ValueError):
            v = 0.0
        if v < VOL_THRESHOLD:
            # v668【差一点清单】记录"体量差一点到门槛"的盘口（≥半门槛才记，避免噪声），
            # 周报里能直接说"只差 $X / 差 1.3 倍"，而不是一句"没筛出来"。
            if v >= VOL_THRESHOLD * 0.5:
                below.append({'title': e.get('title', ''), 'slug': e.get('slug', ''),
                              'vol24h': round(v), 'endDate': e.get('endDate', ''),
                              'gap_usd': round(VOL_THRESHOLD - v)})
            continue
        # 远期盘口标记（不硬过滤）：endDate 距今超半年 → distant=true，
        # 交智谱复核「是否有近期实质催化」；避免误杀 huang(2028-01 endDate 但持续有新闻)。
        ed = e.get('endDate', '')
        distant = False
        days_left = None
        try:
            edt = datetime.fromisoformat(ed.replace('Z', '+00:00'))
            days_left = (edt - datetime.now(timezone.utc)).days
            distant = days_left > DISTANT_DAYS
        except Exception:
            pass
        out.append({'id': e.get('id'), 'title': e.get('title', ''), 'slug': e.get('slug', ''),
                    'vol24h': round(v), 'endDate': ed, 'days_left': days_left, 'distant': distant,
                    'n_markets': len(e.get('markets') or [])})
    below.sort(key=lambda x: -x['vol24h'])
    return out, below[:10]


def fetch_cf_items(hours=48):
    """复用 CF /__news；MP_NEWS_POOL 环境变量可指向方案A合并池(CF+补抓)"""
    local = os.environ.get('MP_NEWS_POOL', '').strip()
    gen = ''
    if local:
        try:
            with open(local, encoding='utf-8') as f:
                dd = json.load(f)
            items = dd.get('items', []) or []
            gen = dd.get('generated', 'merged')
            print('[radar] 用合并池 %s (%d条)' % (local, len(items)))
        except Exception as e:
            print('[radar] 合并池读取失败，回退CF: %s' % e)
            dd = get_json(EDGE_NEWS); items = dd.get('items', []) or []; gen = dd.get('generated', '')
    else:
        dd = get_json(EDGE_NEWS)
        items = dd.get('items', []) or []
        gen = dd.get('generated', '')
    cutoff = time.time() * 1000 - hours * 3600 * 1000
    recent = []
    for it in items:
        ts = it.get('ts') or 0
        if isinstance(ts, str):
            try: ts = float(ts)
            except ValueError: continue
        if ts and ts >= cutoff:
            recent.append(it)
    return recent, gen


def _aliases_for(term):
    """英文词形 → 中文别名列表（静态表全量 + 兼容外部扩充 EN_CN_ALIAS）。"""
    t = str(term or '').strip().lower()
    if not t:
        return []
    vals = []
    for src in (EN_CN_ALIAS, globals().get('_EXTRA_CN_ALIAS') or {}):
        for x in (src.get(t) or []):
            if x and x not in vals:
                vals.append(x)
    return vals


def _extract_entities(ev_title):
    """从英文合约标题抽实体词：英文>=4字符/中文>=2字 + 静态表短语/缩写边界扫描。"""
    words = re.findall(r'[A-Za-z]{4,}|[\u4e00-\u9fff]{2,}', ev_title)
    words = [w for w in words if w.lower() not in GENERIC_STOP]
    low = (ev_title or '').lower()
    for k in _SCAN_KEYS:
        if k not in low:
            continue
        if len(k) <= 4 or ' ' in k or '-' in k:
            if not re.search(r'(?<![a-z0-9])' + re.escape(k) + r'(?![a-z0-9])', low):
                continue
        if k not in [w.lower() for w in words]:
            words.append(k)
    for kw in ENTITY_WHITELIST:
        if re.search(r'\b' + re.escape(kw) + r'\b', ev_title, re.I) and kw not in [w.lower() for w in words]:
            words.append(kw)
    return list(dict.fromkeys(words))[:20]


def cross_validate(ev_title, cf_items, cat, extra_cn_keywords=None):
    """CF 池 48h 交叉验证 v3（分层实体匹配）：只用具体实体词匹配，含 B 级 >=2 条。

    v668（v2）：去掉白名单类别词补充（president/election 假阳性根因）；加 GENERIC_STOP；
    国家/地区大类词单独命中不算，须搭配至少一个具体实体。
    v673（v3）：实体抽取接入 data/radar_en_cn_table.json 静态表（短语/缩写/形容词/
    国家+热点+组织+商品+科技AI+人物），英文实体通过静态表映射中文别名命中中文快讯；
    extra_cn_keywords 为 LLM 兜底抽取的中文核心实体词（第二层），命中同样计为具体实体。
    """
    words = _extract_entities(ev_title)
    extra_cn = [str(x).strip() for x in (extra_cn_keywords or []) if str(x).strip() and str(x).strip() not in GENERIC_STOP]
    if not words and not extra_cn:
        return {'pass': False, 'reason': '无具体实体词(已排除宽泛词)', 'hits': [], 'entities': []}
    # 国家/地区大类词：单独命中不算数，需搭配具体实体
    broad = {'china', 'taiwan', 'russia', 'ukraine', 'israel', 'iran', 'american', 'french',
             'us', 'usa', 'united states', 'america', 'uk', 'britain', 'united kingdom',
             'europe', 'european union', 'eu'}
    specific = [w for w in words if w.lower() not in broad]
    hits = []
    for it in cf_items:
        title = str(it.get('title') or '')
        low = title.lower()
        if it.get('level') not in ('S', 'A', 'B'):
            continue
        matched = [w for w in words if w.lower() in low
                   or any(a in title for a in _aliases_for(w))]
        extra_hit = [k for k in extra_cn if k in title]
        if not matched and not extra_hit:
            continue
        # 若命中的全是 broad 大类词且没有任何 specific 实体（静态或 LLM 关键词）命中 → 假阳性跳过
        if not extra_hit and not any((w.lower() in low or any(a in title for a in _aliases_for(w))) for w in specific):
            continue
        hits.append({'level': it.get('level'), 'title': title[:80], 'ts': it.get('ts'),
                     'matched': (extra_hit or matched)[:3]})
    return {'pass': len(hits) >= 2, 'reason': 'CF48h具体实体命中%d条(需>=2)' % len(hits),
            'entities': words, 'hits': hits[:5]}


def zhipu_review(ev_title, cat, cf_summary, days_left=None):
    """语义复核——v565b 用户拍板：本质与新卡判定是同一件事，改走场景③普通档链
    chat()（Groq qwen3.8-27b 主 → Gemini lite 兜底 → 智谱最后）。
    全挂返回 keep=None（影子模式不阻断）。函数名保留 zhipu_review 仅作历史兼容。"""
    try:
        prompt = (
            '判断这条预测市场事件是否属于「值得宏观事件追踪卡持续跟踪的事件驱动型议题」。\n'
            '只回答 JSON: {"keep":true/false,"reason":"15字内"}\n'
            '放行：宏观/央行决策、地缘/能源冲突、科技巨头重大人事/并购/反垄断、重大政经政策。\n'
            '拒绝：体育赛事、娱乐、纯加密货币价格押注、纯股价涨跌押注、一次性数据点。\n'
            '特别拒绝【远期无催化】：距离落地超半年(如2028年大选/提名)且国内新闻佐证稀薄、'
            '无近期重磅催化的长周期议题；但若虽远期却持续有具体实体新闻(如某公司高管动向事件)则可放行。\n'
            '事件: ' + ev_title + '\n类别: ' + cat + '\n距落地天数: ' +
            ('未知' if days_left is None else str(days_left)) + '\n国内新闻佐证: ' + cf_summary[:300]
        )
        text, ch = chat([{'role': 'user', 'content': prompt}], max_tokens=120, timeout=40)
        m = re.search(r'\{[\s\S]*?\}', text)
        if m:
            try:
                out = json.loads(m.group(0))
                out['channel'] = ch   # v668修：成功也必须带通道，否则周报 llm_channels 恒0
                return out
            except Exception:
                return {'keep': None, 'reason': '解析失败:' + text[:60], 'channel': ch}
        return {'keep': None, 'reason': '解析失败:' + text[:60], 'channel': ch}
    except Exception as e:
        return {'keep': None, 'reason': 'LLM复核失败:' + type(e).__name__ + ':' + str(e)[:80]}


CACHE_LIMIT = 500
_CN_GENERIC_KW = {'总统', '选举', '政策', '协议', '决定', '市场', '价格', '事件',
                  '冲突', '战争', '大选', '是否', '会否', '今年', '明年', '法案',
                  '政府', '经济', '美元', '美股', '数据', '消息', '报道'}


def _cache_key(title):
    return re.sub(r'\s+', ' ', str(title or '').strip().lower())


def load_keyword_cache(path=None):
    """读持久化缓存；结构 {'entries': {key: {'title','keywords','used_at'}}}。损坏→空。"""
    p = path or CACHE_PATH
    try:
        with open(p, encoding='utf-8') as f:
            d = json.load(f)
        ent = d.get('entries') if isinstance(d, dict) and isinstance(d.get('entries'), dict) else {}
        out = {}
        for k, v in ent.items():
            if isinstance(v, dict):
                kws = v.get('keywords') or []
                if isinstance(kws, list) and kws:
                    out[k] = {'title': v.get('title', ''), 'keywords': [str(x) for x in kws][:4],
                              'used_at': float(v.get('used_at') or 0)}
        return out
    except Exception:
        return {}


def save_keyword_cache(entries, path=None, limit=CACHE_LIMIT):
    """LRU 截断（按 used_at 倒序保留最近 limit 条）并落盘；失败静默不阻断。"""
    p = path or CACHE_PATH
    try:
        items = sorted(entries.items(), key=lambda kv: -(kv[1].get('used_at') or 0))[:max(1, int(limit))]
        out = {'version': 1, 'updated': bjnow(), 'entries': dict(items)}
        os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        return True
    except Exception:
        return False


def _clean_keywords(raw):
    out = []
    if isinstance(raw, str):
        raw = [x.strip() for x in re.split(r'[、,，;；\s]+', raw) if x.strip()]
    if not isinstance(raw, list):
        return []
    for x in raw:
        x = str(x).strip().strip('"\'。，,')
        if not x or len(x) > 16:
            continue
        if x in _CN_GENERIC_KW or x.lower() in GENERIC_STOP:
            continue
        if x not in out:
            out.append(x)
        if len(out) >= 4:
            break
    return out


def llm_extract_cn_keywords(titles, llm_fn=None):
    """一次批量轻量 LLM 请求：英文合约标题 → 2-4 个中文核心实体关键词。
    返回 {cache_key: [kw,...]}；调用/解析失败直接抛异常，由 resolve_llm_keywords 降级兜住。"""
    titles = [str(t).strip() for t in (titles or []) if str(t).strip()]
    if not titles:
        return {}
    fn = llm_fn or (lambda msgs: chat(msgs, max_tokens=700, timeout=35, verbose=False))
    lines = '\n'.join('%d. %s' % (i + 1, t[:160]) for i, t in enumerate(titles[:12]))
    prompt = (
        '你是中英文新闻实体对齐助手。下面是中国时间窗口内的 Polymarket 英文预测市场标题。\n'
        '请为每条标题提取 2-4 个最核心的中文实体关键词（国家/地名/人物/公司/机构/法案/事件简称），'
        '要求这些中文词能在中国财经快讯标题里直接按字面出现，便于中文快讯匹配。\n'
        '禁止输出泛词（总统/选举/政策/协议/市场/价格/冲突/战争/决定/法案/政府/经济等）或整句。\n'
        '严格只输出 JSON 数组，不要 markdown 代码块：\n'
        '[{"title":"原标题","keywords":["中文词1","中文词2"]}]\n'
        '标题列表：\n' + lines
    )
    res = fn([{'role': 'user', 'content': prompt}])
    if isinstance(res, (tuple, list)):
        res = res[0] if res else ''
    text = str(res or '')
    m = re.search(r'\[[\s\S]*\]', text)
    if not m:
        m2 = re.search(r'\{[\s\S]*\}', text)
        if m2:
            try:
                obj = json.loads(m2.group(0))
                arr = obj.get('items') if isinstance(obj, dict) else None
            except Exception:
                arr = None
        else:
            arr = None
    else:
        try:
            arr = json.loads(m.group(0))
        except Exception:
            arr = None
    out = {}
    if isinstance(arr, list):
        by_key = {_cache_key(t): t for t in titles}
        for it in arr:
            if not isinstance(it, dict):
                continue
            title = str(it.get('title') or '')
            k = _cache_key(title)
            if k not in by_key:
                # 模型可能改写/截断原标题：按前缀或序号兜底匹配
                for tk in by_key:
                    if tk and (tk in k or k in tk or tk[:24] == k[:24]):
                        k = tk
                        break
            if k not in by_key:
                continue
            kws = _clean_keywords(it.get('keywords') if it.get('keywords') is not None else it.get('keyword'))
            if kws:
                out[k] = kws
    if not out:
        raise ValueError('LLM返回无有效中文关键词: ' + text[:80].replace('\n', ' '))
    return out


def resolve_llm_keywords(titles, cache_path=None, llm_fn=None, enable_llm=True, warn=None, limit=CACHE_LIMIT):
    """第二层解析：先查持久化缓存 → 未命中批量调一次轻量 LLM → 写回 LRU 缓存。
    任何异常（超时/报错/解析失败）静默降级为仅第一层静态表 + warn，不阻断流程。"""
    entries = load_keyword_cache(cache_path)
    now = time.time()
    uniq, seen = [], set()
    for t in (titles or []):
        k = _cache_key(t)
        if k and k not in seen:
            seen.add(k)
            uniq.append((k, str(t)))
    kw_out = {}
    cache_hits = 0
    missing = []
    for k, t in uniq:
        e = entries.get(k)
        if e and e.get('keywords'):
            kw_out[k] = e['keywords']
            e['used_at'] = now
            cache_hits += 1
        else:
            missing.append((k, t))
    stats = {'targets': len(uniq), 'cache_hits': cache_hits, 'missing': len(missing),
             'llm_batch_calls': 0, 'llm_hits': 0, 'failed': False}
    if missing and enable_llm:
        try:
            got = llm_extract_cn_keywords([t for _, t in missing], llm_fn=llm_fn)
            stats['llm_batch_calls'] = 1
            for k, t in missing:
                kws = got.get(k)
                if kws:
                    kw_out[k] = kws
                    entries[k] = {'title': t, 'keywords': kws, 'used_at': now}
                    stats['llm_hits'] += 1
        except Exception as e:
            stats['failed'] = True
            msg = 'radar LLM 中英实体兜底失败，降级为仅静态表: %s: %s' % (
                type(e).__name__, str(e)[:120])
            if warn:
                warn(msg)
    if stats['llm_hits'] > 0:
        save_keyword_cache(entries, cache_path, limit)
    return {'kw': kw_out, 'stats': stats}


def apply_llm_fallback(records, cf_items, cache_path=None, llm_fn=None, enable_llm=True,
                       warn=None, limit=CACHE_LIMIT):
    """对「已通过成交量+白名单、且第一层静态表命中 CF 池 0 条」的候选做 LLM 兜底。
    records: main() 的候选列表（dict 含 title/category/cf）。就地更新 rec['cf']。
    返回统计 dict（写进 shadow report 便于周报可观测）。"""
    targets = [r for r in (records or [])
               if isinstance(r.get('cf'), dict) and not r['cf'].get('pass')
               and len(r['cf'].get('hits') or []) == 0]
    if not targets or not enable_llm:
        return {'targets': len(targets), 'enabled': bool(enable_llm), 'cache_hits': 0,
                'llm_batch_calls': 0, 'llm_hits': 0, 'applied': 0, 'failed': False}
    res = resolve_llm_keywords([r['title'] for r in targets], cache_path=cache_path,
                               llm_fn=llm_fn, enable_llm=enable_llm, warn=warn, limit=limit)
    applied = 0
    for r in targets:
        kws = res['kw'].get(_cache_key(r['title']))
        if not kws:
            continue
        ncv = cross_validate(r['title'], cf_items, r.get('category', ''), extra_cn_keywords=kws)
        ncv['llm_kw'] = kws
        ncv['llm_fallback'] = True
        r['cf'] = ncv
        applied += 1
    st = dict(res['stats'])
    st['applied'] = applied
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.join(HERE, 'polymarket_radar_shadow.json'))
    ap.add_argument('--no-llm', action='store_true', help='跳过LLM语义复核(纯规则影子)')
    a = ap.parse_args()

    report = {'generated': bjnow(), 'mode': 'SHADOW(不写生产)', 'vol_threshold': VOL_THRESHOLD}
    print('[radar] 拉 Polymarket Top30 ...', flush=True)
    below = []
    try:
        poly, below = fetch_polymarket()
    except Exception as e:
        report['error'] = 'Gamma失败:' + type(e).__name__ + ':' + str(e)[:120]
        poly = []
    print('[radar] >=40万美元盘口', len(poly), flush=True)
    if not poly and 'error' not in report:
        report['error'] = 'Gamma 返回但0个>=40万盘口(疑似字段/排序异常，需排查)'

    print('[radar] 拉 CF __news ...', flush=True)
    try:
        cf_items, cf_gen = fetch_cf_items(48)
    except Exception as e:
        cf_items, cf_gen = [], 'fail:' + type(e).__name__
    print('[radar] CF 48h条目', len(cf_items), 'generated', cf_gen, flush=True)
    report['cf'] = {'n_48h': len(cf_items), 'generated': cf_gen}

    existing_cards = load_existing_cards()
    print('[radar] 双池已有卡', len(existing_cards), '张', flush=True)

    candidates, wl_rejected = [], []
    for e in poly:
        cat = whitelist(e['title'])
        if not cat:
            # v668：白名单没命中的高成交盘口也记下来（标题+体量），周报里让用户看到
            # "这些大事件因为品类词不在白名单被丢掉"，而不是永远只有一句 0 个候选。
            wl_rejected.append({'title': e['title'], 'vol24h': e['vol24h'],
                                'days_left': e.get('days_left'), 'slug': e.get('slug', '')})
            continue
        cv = cross_validate(e['title'], cf_items, cat)
        rec = dict(e, category=cat, cf=cv)
        # 双池去重：标注是否已被现有卡覆盖（影子模式只标注，不改卡）
        dup, matched = match_existing(e['title'], cv.get('entities') or [], existing_cards)
        rec['existing'] = dup
        rec['matched_card'] = matched
        if not a.no_llm and cv['pass']:
            rec['llm'] = zhipu_review(e['title'], cat, ' / '.join(h['title'] for h in cv['hits']),
                                      e.get('days_left'))
        candidates.append(rec)
    # v673【第二层：LLM 中文实体兜底 + 持久化缓存】仅对已过成交量+白名单、静态表 CF 命中 0 的候选触发
    if not a.no_llm:
        try:
            fb_stats = apply_llm_fallback(
                candidates, cf_items, cache_path=CACHE_PATH,
                warn=lambda m: print('::warning::' + str(m)), enable_llm=True)
            report['llm_fallback'] = fb_stats
            print('[radar] LLM兜底:', fb_stats, flush=True)
        except Exception as e:
            report['llm_fallback'] = {'failed': True, 'error': type(e).__name__ + ':' + str(e)[:100]}
            print('::warning::radar LLM 兜底异常，静默降级为静态表: %s' % e, flush=True)
    candidates.sort(key=lambda x: -x['vol24h'])
    report['candidates'] = candidates
    report['existing_cards'] = [{'id': c['id'], 'title': c.get('title', '')} for c in existing_cards]
    # v668【可观测】把"差一点"的两类也落盘，供周报归因
    report['below_threshold'] = below
    report['whitelist_rejected'] = sorted(wl_rejected, key=lambda x: -x['vol24h'])[:12]
    report['llm_channels'] = {}
    for c in candidates:
        ch = (c.get('llm') or {}).get('channel')
        if ch:
            report['llm_channels'][ch] = report['llm_channels'].get(ch, 0) + 1
    # 拆分「已有卡跳过」和「真正净新增」——方便观察新卡净产出率
    genuine_new = [c for c in candidates
                   if not c['existing'] and c['cf']['pass'] and c.get('llm', {}).get('keep') is True]
    report['genuine_new'] = [{'title': c['title'], 'vol24h': c['vol24h'], 'category': c['category'],
                              'days_left': c.get('days_left'), 'entities': c['cf'].get('entities')}
                             for c in genuine_new]
    report['stats'] = {
        'poly_ge_threshold': len(poly),
        'after_whitelist': len(candidates),
        'after_cf': sum(1 for c in candidates if c['cf']['pass']),
        'distant_flagged': sum(1 for c in candidates if c.get('distant')),
        'llm_keep': sum(1 for c in candidates if c.get('llm', {}).get('keep') is True),
        'existing_skipped': sum(1 for c in candidates if c['existing']),
        'genuine_new': len(genuine_new),      # 净新增候选（去重+CF+智谱全过）
    }
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print('[radar] stats', report['stats'], flush=True)
    for c in candidates:
        flags = []
        if c.get('distant'): flags.append('远期%d天' % (c.get('days_left') or 0))
        if c['existing']: flags.append('已有卡:' + str(c['matched_card']))
        print('  [%s] $%-9d %s | CF:%s %s%s' %
              (c['category'], c['vol24h'], c['title'][:52],
               'PASS' if c['cf']['pass'] else 'fail', c['cf']['reason'],
               (' | ' + ' '.join(flags)) if flags else ''), flush=True)
    print('[radar] 净新增候选', len(genuine_new), '个:',
          [c['title'][:40] for c in genuine_new], flush=True)
    print('[radar] wrote', a.out, flush=True)


if __name__ == '__main__':
    main()
