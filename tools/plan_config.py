# -*- coding: utf-8 -*-
"""Part B 单一配置源：每卡的指标规划参数。

为什么单独一个文件：
- `events.js` 不在 GHA 仓库，品种白名单/新闻关键词只能放后端；
- `evolve_events.py` 的 SCOPES 与 poly_candidates/plan_metrics 都要用，
  放在这里由 evolve_events 导入覆盖，避免两份漂移（test_plan_core 里有一致性断言）。

字段说明：
  poly_keywords   在 Polymarket Gamma 搜索用的英文词（用于候选召回）
  plan_enabled    该卡是否参与指标规划（灰度开关，默认只有 fed 开）
  plan_assets     允许 LLM 引用的行情品种（必须是前端 UNIVERSE 能解析的键）
  plan_news_keys  从 72h 滚动池里捞该卡新闻的关键词（任一命中即收）
  plan_news_must  必须再命中其一（防泛词误收；留空表示不启用）
  plan_news_excl  命中即排除（他国央行等）
"""

CARD_PLAN = {
    'iran': {
        'title': '美伊冲突 · 霍尔木兹海峡',
        'poly_keywords': ['iran', 'hormuz', 'strait of hormuz'],
        'plan_enabled': True,
        'plan_assets': ['BRENT', 'WTI', 'GOLD'],
        'plan_news_keys': ['伊朗', '霍尔木兹', '美伊', '胡塞', '中东', '原油', '油轮'],
        'plan_news_must': ['伊朗', '美伊', '霍尔木兹', '海峡', '胡塞', '油轮', '德黑兰', '革命卫队'],
        'plan_news_excl': [],
    },
    'fed': {
        'title': '美联储政策路径',
        'poly_keywords': ['fed decision', 'interest rate', 'fomc'],
        'plan_enabled': True,
        'plan_assets': ['US10Y', 'DXY', 'SPX', 'GOLD'],
        'plan_news_keys': ['美联储', '鲍威尔', 'FOMC', 'JOLTS', '非农', '美债', '美元指数'],
        'plan_news_must': ['美联储', '鲍威尔', 'FOMC', '联储', '美元指数', '美债', '非农', 'JOLTS'],
        'plan_news_excl': ['欧洲央行', '欧元区', 'ECB', '日本央行', '日银', '英国央行', '英央行'],
        # v662【固定置顶】FOMC 是官方确定性日程，不靠 LLM 从新闻里碰运气，
        # 永远排第一位、不参与淘汰（日期未全部过期前一直显示）。
        'pinned_metrics': [
            {'type': 'countdown', 'name': '距下次FOMC决策',
             'dates': ['2026-12-09', '2027-01-27'],
             'note': '{date} 02:00 北京时间公布 · 官方日历'},
        ],
    },
    'ukraine': {
        'title': '俄乌会谈',
        'poly_keywords': ['ukraine', 'russia ukraine', 'peace deal'],
        'plan_enabled': True,
        'plan_assets': ['BRENT', 'GOLD', 'EURUSD'],
        'plan_news_keys': ['俄乌', '乌克兰', '俄罗斯', '和谈', '停火', '阿布扎比', '威特科夫',
                           '俄美乌', '乌美俄', '三方会谈', '战俘', '库什纳', '梅金斯基', '乌梅罗夫',
                           '拉夫罗夫', '泽连斯基', '瑟比加', '安全保障机制'],
        'plan_news_must': ['俄乌', '乌克兰', '俄罗斯', '和谈', '停火', '阿布扎比', '威特科夫',
                           '俄美乌', '乌美俄', '三方会谈', '战俘', '库什纳', '梅金斯基', '乌梅罗夫',
                           '拉夫罗夫', '泽连斯基', '瑟比加', '安全保障机制'],
        'plan_news_excl': [],
    },
    'apec': {
        'title': 'APEC 领导人会议',
        'poly_keywords': ['apec'],
        'plan_enabled': False,
        'plan_assets': ['HS300', 'HSI', 'USDCNH'],
        'plan_news_keys': ['APEC', '亚太经合', '领导人会议', '深圳', '普京', '特朗普', '自贸区'],
        'plan_news_must': ['APEC', '亚太经合', '领导人会议', '中俄美', '自贸区', '深圳'],
        'plan_news_excl': ['APEC历史', '文旅', '安保管制'],
    },
    'huang': {
        'title': '黄仁勋事件跟踪',
        # 2026-12-08：用户复活该卡（Polymarket 离职概率上升），指标规划同步开启。
        # 归档期间为省额度曾置 False，复活后必须恢复 True，否则内容更新了指标仍为空。
        'poly_keywords': ['nvidia', 'jensen huang', 'nvidia ceo'],
        'plan_enabled': True,
        'plan_assets': ['NVDA', 'SOX'],
        'plan_news_keys': ['黄仁勋', '英伟达', 'NVIDIA', 'Jensen', 'CEO接任'],
        'plan_news_must': ['黄仁勋', '英伟达', 'NVIDIA', 'CEO接任'],
        'plan_news_excl': ['GPU发布', '显卡', '财报'],
    },
}


def plan_for(cid, card=None):
    """取该卡的规划配置；**未在 CARD_PLAN 里出现过的新卡**（含 event_incubator 建的 auto_ 卡）
    按 card 自带字段动态兜底，默认纳入规划，保证"新卡也走同一套程序"：
      · title / assets / newsKeys(match_keywords) 直接取自云端卡；
      · poly_keywords 为空 → 本轮不会产出 pred（需人工补英文检索词才能接 Polymarket）；
      · pinned_metrics 为空。
    """
    cfg = CARD_PLAN.get(cid)
    if cfg:
        return dict(cfg)
    card = card or {}
    own = card.get('newsKeys') or card.get('match_keywords') or []
    return {
        'title': card.get('title') or card.get('short') or cid,
        'poly_keywords': [y for y in dict.fromkeys(
            __import__('re').sub(r'\s+', ' ', __import__('re').sub(r'[^a-z0-9 ]+', '', str(x).lower())).strip()
            for x in (card.get('poly_keywords') or []) if isinstance(x, str))
            if y and 2 <= len(y) <= 40][:4],
        'plan_enabled': True,
        'plan_assets': [x for x in (card.get('assets') or []) if isinstance(x, str)],
        'plan_news_keys': [str(x) for x in own if x],
        'plan_news_must': [],
        'plan_news_excl': [],
        'pinned_metrics': [],
    }
