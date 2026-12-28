# -*- coding: utf-8 -*-
"""W-COV 歌词覆盖度根因修复公共模块（纯函数 + 隔离缓存读写；无网络/无 GPU/无全局副作用）。

背景：前端常驻提示「⚠ 歌词覆盖不足，疑版本或多P时长不符 · 点此重新匹配」的根因是：
1) 多P分P拿不到 pagelist 时，item.duration 沿用合集总时长（如 34157s），歌词链路把它当本曲时长：
   常规单曲 65% 覆盖门槛因 dur>420 被整体跳过，38% 宽松逻辑又因「所有行都在时长内」放行，
   短版候选通过并被写入正式缓存；随后 app.py 用同一个总时长做末行 55% 终检判成 timeline_suspect；
2) 各层覆盖口径不一致（65% / 38% / 55%+45s），且事后可疑标记发生在写缓存之后，坏缓存会反复命中；
3) 终态没有「多源自动重试 → 部分覆盖安全降级」路径，直接把 timeline_suspect 结果丢给前端。

本模块统一时长解析、覆盖判定、partial 隔离缓存与多源备选择优；由 lyrics.py / lyric_orchestrator.py /
app.py 以最小钩子接入，player.html 同步改为一次性轻提示（不再常驻警告）。
"""
import json
import os
import re
import time

COVER_STRICT_RATIO = 0.65      # 常规单曲(60s<dur<=420s)末行覆盖门槛（保持原行为）
LONG_COVER_MIN_RATIO = 0.55    # 长单曲(dur>420s，非合集/串烧/纯音乐)末行覆盖门槛（与缓存体检/终检同口径）
COVER_LONG_DUR = 420.0
COVER_GAP_TOL = 45.0
PARTIAL_CACHE_MAX_AGE = 1800.0
MULTI_PAGE_TOTAL_HINT = 1800.0

_SPECIAL_TITLE_RE = re.compile(r'串烧|合集|连唱|组曲|medley|メドレー|盘点|大赏|多首|歌曲集|精选集|混剪', re.I)
# 以下来源的时间轴来自本视频音频/专门管线，不走曲库覆盖门槛，避免把长尾奏/渐弱误判成版本不符
_EXEMPT_SOURCES = (
    'instrumental', 'compilation', 'mashup', 'long_mix', 'bgm_rhythm_lyric',
    'asr', 'asr_local', 'smart_mix', 'bcut',
)
_TIME_GATE_MARKS = (
    '覆盖校验未过', '覆盖不足', '末行占比', '末行仅到', '疑似版本长短不匹配',
    '有效行数不足', '有效歌词字数过少', '大量歌词超出曲目时长',
    '首行延迟', '平均行间隔',
)


def _f(v):
    try:
        x = float(v)
        return x if x == x else 0.0
    except Exception:
        return 0.0


def _ff(v, d=0.0):
    try:
        return float(v)
    except Exception:
        return d


def is_special_title(title):
    return bool(_SPECIAL_TITLE_RE.search(str(title or '')))


def is_multi_page_item(item):
    """是否多P/分P条目（#pN、page>1、pages_count>1）。"""
    it = item if isinstance(item, dict) else {}
    if int(_f(it.get('page') or 0)) > 1:
        return True
    if int(_f(it.get('pages_count') or 0)) > 1:
        return True
    key = str(it.get('key') or it.get('bvid') or '')
    m = re.search(r'#p(\d+)', key, re.I)
    if m and int(m.group(1)) > 1:
        return True
    return False


def duration_looks_like_collection_total(item):
    """item.duration 是否其实是合集总时长（多P场景误用）。"""
    it = item if isinstance(item, dict) else {}
    dur = _f(it.get('duration') or it.get('dur'))
    if dur <= 0:
        return False
    tot = _f(it.get('total_duration') or it.get('collection_duration'))
    if tot > 0 and abs(dur - tot) <= max(5.0, tot * 0.02):
        return True
    if is_multi_page_item(it) and dur > MULTI_PAGE_TOTAL_HINT:
        return True
    return False


def page_duration_of(item):
    """当前分P有效时长：float；None=无任何时长线索（走旧解析）；0.0=线索不可信/未知（应跳过覆盖判定）。"""
    it = item if isinstance(item, dict) else {}
    pd = _f(it.get('page_duration') or it.get('part_duration'))
    if pd > 5.0:
        return pd
    dur = _f(it.get('duration') or it.get('dur'))
    if dur > 0:
        if duration_looks_like_collection_total(it):
            return 0.0
        return dur
    return None


def lines_last_time(lines):
    last = 0.0
    for x in (lines or []):
        if isinstance(x, (list, tuple)) and x:
            t = _f(x[0])
            if t > last:
                last = t
    return last


def is_time_gate_reason(why):
    s = str(why or '')
    return any(k in s for k in _TIME_GATE_MARKS)


def coverage_verdict(lines, duration, item=None, source='', subset_extracted=False,
                     manual=False, instrumental=False, title=''):
    """统一覆盖判定（纯函数）。返回 dict: ok/suspect/partial/ratio/threshold/reason/last_t/duration。

    - 手动固化/manual_aligned、纯音乐、翻唱裁剪子集(subset_extracted)、合集/混剪/长混剪、ASR/B站云字幕等豁免；
    - 60s<dur<=420s 常规单曲：末行覆盖 <65%-2% 判可疑；
    - dur>420s 的非合集/串烧长单曲：末行覆盖 <55%-2% 判可疑（不再整体豁免，堵住短版混过漏洞）；
    - 时长未知(<=5s) 不判可疑（避免多P总时长误用/拿不到时长时误伤）。
    """
    dur = _f(duration)
    out = {'ok': True, 'suspect': False, 'partial': False, 'ratio': 0.0,
           'threshold': 0.0, 'reason': '', 'last_t': 0.0, 'duration': round(dur, 1)}
    if not lines or dur <= 5.0:
        return out
    last_t = lines_last_time(lines)
    out['last_t'] = round(last_t, 2)
    out['ratio'] = round(last_t / dur, 3) if dur > 0 else 0.0
    if manual or instrumental:
        return out
    if str(source or '') in _EXEMPT_SOURCES:
        return out
    if subset_extracted and len(lines) >= 4:
        return out
    ttl = str(title or '')
    if not ttl and isinstance(item, dict):
        ttl = str(item.get('title') or item.get('main_title') or '')
    if is_special_title(ttl):
        return out
    if dur <= 60.0:
        return out
    threshold = COVER_STRICT_RATIO if dur <= COVER_LONG_DUR else LONG_COVER_MIN_RATIO
    out['threshold'] = threshold
    if out['ratio'] < threshold - 0.02:
        out['ok'] = False
        out['suspect'] = True
        out['partial'] = True
        out['reason'] = ('歌词时长覆盖不足（末行 %.1fs / 有效时长 %.1fs = %.0f%% < 门槛 %.0f%%），疑似短版/翻唱片段或多P时长不符'
                         % (last_t, dur, out['ratio'] * 100.0, threshold * 100.0))
    return out


def mark_partial(res, note=''):
    """把结果标为部分覆盖（安全降级）：不再携带 timeline_suspect，前端不会感知为「需用户点重新匹配」。"""
    out = dict(res or {})
    out['coverage'] = 'partial'
    out['coverage_partial'] = True
    out['partial'] = True
    out['time_ok'] = False
    out.pop('timeline_suspect', None)
    if note:
        note_s = str(note)[:200]
        out['coverage_note'] = note_s
        mn = str(out.get('match_note') or '')
        if note_s[:20] not in mn:
            out['match_note'] = (mn + '；' + note_s).strip('；')[:400]
    return out


def is_partial(res):
    if not isinstance(res, dict):
        return False
    return bool(res.get('coverage_partial') or res.get('coverage') == 'partial')


def note_partial(partial_box, pid, res, dur):
    """登记一个时间轴/覆盖门未过但歌名版本合格的备选，供 run_auto_pipeline 终态降级择优。"""
    if not isinstance(partial_box, dict) or not isinstance(res, dict) or not res.get('lines'):
        return
    lst = partial_box.setdefault('list', [])
    dur_f = _f(dur)
    ratio = (lines_last_time(res.get('lines')) / dur_f) if dur_f > 0 else 0.0
    try:
        own = float(res.get('_orch_name_ns', res.get('name_ns') or 0) or 0)
    except Exception:
        own = 0.0
    try:
        lines = [[float(x[0]), str(x[1])] for x in res.get('lines')
                 if isinstance(x, (list, tuple)) and len(x) >= 2]
    except Exception:
        return
    if not lines:
        return
    item = dict(res)
    item['lines'] = lines
    item['source'] = str(res.get('source') or pid or '')
    item['coverage_ratio'] = round(ratio, 3)
    item['_partial_rank'] = (round(ratio, 3), own, len(lines))
    lst.append(item)


def best_partial(partial_box):
    if not isinstance(partial_box, dict):
        return None
    lst = partial_box.get('list') or []
    if not lst:
        return None
    best = sorted(lst, key=lambda x: x.get('_partial_rank') or (0, 0, 0), reverse=True)[0]
    out = dict(best)
    out.pop('_partial_rank', None)
    return out


def _pt(lyr, key):
    return str(lyr._cache_path(key)) + '.partial.json'


def write_partial(lyr, key, data):
    """把部分覆盖结果写入带标记的隔离缓存（<key>.partial.json），绝不污染正式缓存。"""
    try:
        p = _pt(lyr, key)
        d = mark_partial(data)
        d['partial_cache'] = True
        d['ts'] = time.time()
        d['key'] = key
        d['cached'] = False
        tmp = p + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def read_partial(lyr, key, max_age=PARTIAL_CACHE_MAX_AGE):
    try:
        p = _pt(lyr, key)
        if not os.path.isfile(p):
            return None
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if not isinstance(d, dict) or not d.get('lines'):
            return None
        age = time.time() - _ff(d.get('ts'), 0.0)
        if age > float(max_age or PARTIAL_CACHE_MAX_AGE):
            return None
        d['coverage'] = 'partial'
        d['coverage_partial'] = True
        d['partial_cache'] = True
        d.pop('timeline_suspect', None)
        return d
    except Exception:
        return None


def clear_partial(lyr, key):
    try:
        p = _pt(lyr, key)
        if os.path.isfile(p):
            os.remove(p)
        return True
    except Exception:
        return False
