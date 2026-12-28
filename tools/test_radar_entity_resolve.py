# -*- coding: utf-8 -*-
"""雷达中英实体分层解析回归测试（v673）
用例：
  ① 静态表覆盖：冷门国家/热点地名（Greenland / Panama / Venezuela / Hormuz 等）零 LLM 直接命中中文快讯；
  ② LLM 兜底 + 持久化缓存：静态表未收录的新人物/新法案 → mock LLM 提取中文词 → 命中 → 二次走缓存不再调 LLM；
  ③ LLM 异常降级：mock 超时/畸形输出 → 不抛异常、不阻断、静默降级仅静态表。
用法：python tools/test_radar_entity_resolve.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import polymarket_radar as R

pass_n = 0
fail_n = 0


def check(cond, msg):
    global pass_n, fail_n
    if cond:
        pass_n += 1
        print('OK  ' + msg)
    else:
        fail_n += 1
        print('FAIL ' + msg)


def mk_items(titles):
    return [{'title': t, 'level': 'A', 'ts': 1798450000000, 'src': '金十数据'} for t in titles]


def main():
    # ---------- ① 静态表规模与零 LLM 命中 ----------
    check(len(R.EN_CN_ALIAS) >= 500, '静态表规模 >= 500 条（实际 %d）' % len(R.EN_CN_ALIAS))
    check(R.EN_CN_ALIAS.get('greenland') and any('格陵兰' in x for x in R.EN_CN_ALIAS['greenland']),
          '静态表 Greenland → 格陵兰')
    check(R.EN_CN_ALIAS.get('panama') == ['巴拿马'], '静态表 Panama → 巴拿马')
    check(R.EN_CN_ALIAS.get('venezuelan') and '委内瑞拉' in R.EN_CN_ALIAS['venezuelan'],
          '静态表形容词 Venezuelan → 委内瑞拉')
    check(R.EN_CN_ALIAS.get('hormuz') and any('霍尔木兹' in x for x in R.EN_CN_ALIAS['hormuz']),
          '静态表 Hormuz → 霍尔木兹海峡')
    check(R.EN_CN_ALIAS.get('nvidia') == ['英伟达'], '静态表 Nvidia → 英伟达')

    cf_gl = mk_items([
        '美国官员称不排除军事行动 格陵兰岛再次成为焦点',
        '格陵兰岛自治政府回应美方表态 强调领土完整',
    ])
    cv = R.cross_validate('Will the US invade Greenland before 2027?', cf_gl, 'geo_energy')
    check(cv['pass'] and len(cv['hits']) >= 2, '① Greenland 静态表零 LLM 命中中文快讯（hits=%d）' % len(cv['hits']))

    cf_pa = mk_items([
        '巴拿马运河管理局回应美方船只通行费表态',
        '巴拿马总统称将就运河主权问题与美方交涉',
    ])
    cv = R.cross_validate('Will the US strike on Panama by March 31?', cf_pa, 'geo_energy')
    check(cv['pass'] and len(cv['hits']) >= 2, '① Panama 静态表零 LLM 命中中文快讯（hits=%d）' % len(cv['hits']))

    cf_ve = mk_items([
        '委内瑞拉总统马杜罗表示愿与美方对话',
        '美方在委内瑞拉近海加强军事部署',
    ])
    cv = R.cross_validate('Will the US take military action against Venezuela?', cf_ve, 'geo_energy')
    check(cv['pass'] and len(cv['hits']) >= 2, '① Venezuela 静态表零 LLM 命中中文快讯（hits=%d）' % len(cv['hits']))

    # 非目标国家（反例）：静态表不能把毫不相干的新闻乱匹配
    cf_other = mk_items(['日本央行维持利率不变', '欧盟委员会下调经济增长预期'])
    cv_neg = R.cross_validate('Will the US strike on Panama by March 31?', cf_other, 'geo_energy')
    check(not cv_neg['pass'], '① 反例：巴拿马合约在无关新闻池中仍 fail（hits=%d）' % len(cv_neg['hits']))

    # ---------- ② LLM 兜底 + 持久化缓存 ----------
    tmpdir = tempfile.mkdtemp(prefix='radar_cache_')
    cache_path = os.path.join(tmpdir, 'cache.json')
    calls = {'n': 0}

    def fake_llm(msgs):
        calls['n'] += 1
        # 校验确实是批量一次请求（prompt 中应包含标题）
        assert 'Veldoria' in msgs[0]['content']
        return json.dumps([{'title': 'Will Veldoria sign the Meridian Pact by June?',
                            'keywords': ['维尔多利亚', '梅里迪安条约']}], ensure_ascii=False), 'mock/chat'

    cf_new = mk_items([
        '维尔多利亚宣布启动加入梅里迪安条约谈判',
        '梅里迪安条约签署仪式定于下月举行 维尔多利亚出席',
    ])
    rec = {'title': 'Will Veldoria sign the Meridian Pact by June?', 'category': 'policy',
           'cf': R.cross_validate('Will Veldoria sign the Meridian Pact by June?', cf_new, 'policy')}
    check(len(rec['cf']['hits']) == 0 and not rec['cf']['pass'], '② 静态表未收录的新人物/法案，初始 CF 命中 0')

    warns = []
    st1 = R.apply_llm_fallback([rec], cf_new, cache_path=cache_path, llm_fn=fake_llm,
                               enable_llm=True, warn=warns.append)
    check(calls['n'] == 1 and st1['llm_batch_calls'] == 1, '② 首次触发一次批量 LLM 兜底（calls=%d）' % calls['n'])
    check(st1['applied'] == 1 and rec['cf']['pass'], '② LLM 中文关键词回填后二次交叉验证通过（hits=%d）' % len(rec['cf']['hits']))
    check(rec['cf'].get('llm_kw') == ['维尔多利亚', '梅里迪安条约'], '② 记录命中 LLM 关键词（%s）' % rec['cf'].get('llm_kw'))
    check(os.path.exists(cache_path), '② 持久化缓存已落盘')
    check(not warns, '② 正常兜底不产生降级 warning')

    # 第二次：同标题应直接走缓存，不调用 LLM
    def boom_llm(msgs):
        calls['n'] += 1
        raise AssertionError('第二次不应再调 LLM（应命中缓存）')

    rec2 = {'title': 'Will Veldoria sign the Meridian Pact by June?', 'category': 'policy',
            'cf': R.cross_validate('Will Veldoria sign the Meridian Pact by June?', cf_new, 'policy')}
    st2 = R.apply_llm_fallback([rec2], cf_new, cache_path=cache_path, llm_fn=boom_llm,
                               enable_llm=True, warn=warns.append)
    check(calls['n'] == 1 and st2['llm_batch_calls'] == 0 and st2['cache_hits'] == 1,
          '② 二次直接命中缓存不调 LLM（cache_hits=%d, llm_calls=%d）' % (st2['cache_hits'], st2['llm_batch_calls']))
    check(rec2['cf']['pass'], '② 缓存关键词同样能放行候选')

    # 已有静态命中的候选不应触发 LLM 兜底
    rec_hit = {'title': 'Will the US strike on Panama by March 31?', 'category': 'geo_energy',
               'cf': R.cross_validate('Will the US strike on Panama by March 31?', cf_pa, 'geo_energy')}
    st3 = R.apply_llm_fallback([rec_hit], cf_pa, cache_path=cache_path, llm_fn=boom_llm,
                               enable_llm=True, warn=warns.append)
    check(st3['targets'] == 0 and calls['n'] == 1, '② 静态表已命中候选不进入 LLM 兜底触发集')

    # LRU 上限测试
    ent = {}
    for i in range(5):
        ent['t%d' % i] = {'title': 'T%d' % i, 'keywords': ['词%d' % i], 'used_at': i}
    R.save_keyword_cache(ent, cache_path, limit=3)
    back = R.load_keyword_cache(cache_path)
    check(len(back) == 3 and 't4' in back and 't3' in back and 't2' in back and 't0' not in back,
          '② 缓存 LRU 上限生效（保留最近按 used_at 前 3 条）')

    # ---------- ③ LLM 异常降级 ----------
    cache_bad = os.path.join(tmpdir, 'cache_bad.json')
    cf_nobody = mk_items(['完全无关的新闻标题一', '完全无关的新闻标题二'])
    rec3 = {'title': 'Will Novexperson sign the Zorblax Act?', 'category': 'policy',
            'cf': R.cross_validate('Will Novexperson sign the Zorblax Act?', cf_nobody, 'policy')}
    warns3 = []

    def timeout_llm(msgs):
        raise TimeoutError('mock timeout')

    try:
        st4 = R.apply_llm_fallback([rec3], cf_nobody, cache_path=cache_bad, llm_fn=timeout_llm,
                                   enable_llm=True, warn=warns3.append)
        ok_exc = True
    except Exception:
        ok_exc = False
        st4 = {}
    check(ok_exc and st4.get('failed') is True, '③ LLM 超时不抛异常、静默降级（failed=%s）' % st4.get('failed'))
    check(any('降级' in w for w in warns3), '③ 降级时发出 warning 供 ::warning:: 记录')
    check(not rec3['cf']['pass'], '③ 降级后保持静态表结果（不误放行）')

    def garbage_llm(msgs):
        return '这不是JSON', 'mock/chat'

    rec4 = {'title': 'Will Anotherperson sign the Qwerty Act?', 'category': 'policy',
            'cf': R.cross_validate('Will Anotherperson sign the Qwerty Act?', cf_nobody, 'policy')}
    warns4 = []
    st5 = R.apply_llm_fallback([rec4], cf_nobody, cache_path=cache_bad, llm_fn=garbage_llm,
                               enable_llm=True, warn=warns4.append)
    check(st5.get('failed') is True and any('降级' in w for w in warns4),
          '③ LLM 畸形输出解析失败同样降级并告警')

    # --no-llm 路径：不触发兜底
    st6 = R.apply_llm_fallback([{'title': 'Will Anotherperson sign the Qwerty Act?', 'category': 'policy',
                                 'cf': R.cross_validate('Will Anotherperson sign the Qwerty Act?', cf_nobody, 'policy')}],
                               cf_nobody, cache_path=cache_bad, llm_fn=timeout_llm, enable_llm=False)
    check(st6.get('llm_batch_calls', 0) == 0 and st6.get('cache_hits', 0) == 0,
          '③ enable_llm=False（--no-llm）时跳过全部兜底调用')

    print('\n通过 %d / %d' % (pass_n, pass_n + fail_n))
    return 0 if fail_n == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
