# -*- coding: utf-8 -*-
"""剪辑歌曲串烧工作流（W87）——对既有 `mashup_lyric.compose_mashup` 的接线层，不新写对齐引擎。

适用对象（由 medley_router 判定为 clip_medley）：
- 每首被剪短/变速/变调/重排的串烧：DJ 混音、remix、热单混音、100 首串烧、古风DJ串烧等；
- 不要求完整歌曲顺序，也不依赖整首原曲 LRC 的时间轴。

流程（全部复用既有能力）：
1. 人声证据：复用 long_mix_lyric 生产 deps 的 asr_read_cached（本地 ASR 缓存 → 平台 AI 字幕 → 全片 ASR）；
2. 原词候选：
   a) 证据采样句 → 网易云歌词正文搜索（与 compilation GMV 同思路）；
   b) 歌单/标题/分段解析出的歌名 → compilation._best_lyric_for_song；
3. 逐句归属：mashup_lyric.compose_mashup（ASR 逐句 DP 归属原词 + 逐字时间锚点 + 未归属行保留 ASR 原句）；
4. 输出：返回 lines/segments/stats，由 LongMixScheduler 的 clip 工作流分支落入既有缓存与状态机。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import long_mix_lyric as lm

_STRIP_RE = re.compile(r"[\s\u3000，。！？、,.!?\"'“”‘’（）()\-—~…·:：;；\[\]【】《》<>&]")
_JUNK_EV_RE = re.compile(
    r'zither|感谢|订阅|字幕志愿者|优优|明镜|点点栏目|Altyaz|thank\s*you|good\s*night|'
    r'请不吝|点赞|投币|收藏|转发|关注|欢迎|订阅', re.I)
_SECTION_RE = re.compile(r'▶|◀|▼|▲|►|^\s*TOP\s*\d|第\s*\d+\s*[-~—]\s*\d+\s*名|等级测试|统计规则|规则\s*[:：]?$', re.I)


def _norm(s):
    return _STRIP_RE.sub('', str(s or '')).lower()


def _lines_hash(lines):
    s = lm.norm_text(''.join(str(t) for _, t in (lines or [])[:40]))
    return hashlib.md5(s.encode('utf-8')).hexdigest()[:12]


def _clean_rows(ev_raw):
    """把任意来源的证据行归一为 [[t, text, t1], ...]，过滤空/噪声。"""
    rows = []
    for x in (ev_raw or []):
        try:
            if isinstance(x, dict):
                t = float(x.get('t', x.get('time', x.get('start', -1))))
                tx = str(x.get('text') or x.get('txt') or '')
                t1 = float(x.get('end', x.get('t1', 0)) or 0)
            elif isinstance(x, (list, tuple)) and len(x) >= 2 and isinstance(x[0], (int, float)):
                t = float(x[0]); tx = str(x[1])
                t1 = float(x[2]) if len(x) >= 3 and isinstance(x[2], (int, float)) else 0.0
            else:
                continue
        except Exception:
            continue
        tx = re.sub(r'\s{2,}', ' ', tx.replace('\xa0', ' ')).strip()
        nt = _norm(tx)
        if t < 0 or len(nt) < 2:
            continue
        if _JUNK_EV_RE.search(tx):
            continue
        if t1 <= t + 0.05:
            t1 = t + max(1.2, min(8.0, 0.35 * max(1, len(nt))))
        rows.append([round(t, 2), tx, round(t1, 2)])
    rows.sort(key=lambda r: r[0])
    return rows


def _name_ok(n):
    s = str(n or '').strip()
    if not s or lm._is_junk_track_name(s):
        return False
    if _SECTION_RE.search(s):
        return False
    nt = _norm(s)
    if not (2 <= len(nt) <= 30):
        return False
    if re.search(r'(听过|看过|刷到|笑死|路过|打卡|考古|泪目|爷青回|前排|沙发)$', s):
        return False
    return True


def _discover_names(item, deps):
    names = []
    def _add(x):
        x = str(x or '').strip()
        if x and _name_ok(x) and x not in names:
            names.append(x)
    # 显式
    for k in ('long_mix_names', 'tracklist'):
        v = item.get(k)
        if isinstance(v, (list, tuple)):
            for x in v:
                _add(x)
    timed = item.get('long_mix_timed') or item.get('tracklist_timed')
    if isinstance(timed, (list, tuple)):
        for x in timed:
            try:
                _add(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else None)
            except Exception:
                pass
    # 生产 discover（目录/评论/简介）
    try:
        if callable(deps.get('discover')):
            d = deps['discover'](item) or {}
            for x in (d.get('names') or []):
                _add(x)
            for x in (d.get('timed') or []):
                try:
                    _add(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else None)
                except Exception:
                    pass
    except Exception:
        pass
    # 标题歌单
    try:
        for x in lm.parse_title_tracklist(item.get('title') or ''):
            _add(x)
    except Exception:
        pass
    return names[:30]


def _snippet_candidates(rows, dur, deadline, max_windows=44, per_win=2):
    """按时间窗采样最 informative 的证据句，网易云歌词正文搜索 → 候选原词。"""
    import lyrics as lyr
    out = []
    if not rows:
        return out
    step = 35.0 if (dur or 0) <= 1500 else 60.0
    seen_q = set()
    picked = []
    t = 0.0
    end_t = dur or rows[-1][0]
    while t < end_t and len(picked) < max_windows:
        if time.time() > deadline:
            break
        cand_rows = [r for r in rows if t <= r[0] < t + step and 5 <= len(_norm(r[1])) <= 26]
        if cand_rows:
            cand_rows.sort(key=lambda r: -len(_norm(r[1])))
            for r in cand_rows[:1]:
                q = _norm(r[1])[:24]
                q = re.sub(r'[^\w\u4e00-\u9fff\u3040-\u30ff]', '', q)
                if len(q) >= 5 and q not in seen_q:
                    seen_q.add(q)
                    picked.append(q)
        t += step
    seen_ids = set()
    for q in picked:
        if time.time() > deadline:
            break
        try:
            found = lyr.ne_search(q, limit=per_win + 2, stype=1006) or []
        except Exception:
            found = []
        for sn in found[:per_win]:
            try:
                sid = str(sn.get('id') or '')
                if not sid or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                lines = lyr._cand_fetch('netease', sn) or []
                clean = [[float(x[0]), str(x[1])] for x in lines
                         if x and len(_norm(x[1])) >= 2 and float(x[0]) >= 0]
                if len(clean) < 6:
                    continue
                title = ''
                try:
                    title = lyr._cand_title(sn, 'netease')
                except Exception:
                    title = str(sn.get('name') or '')
                out.append({'title': str(title or sn.get('name') or ''), 'lines': clean, 'pid': 'netease'})
            except Exception:
                continue
    return out


def _named_candidates(names, deadline, max_names=24):
    import compilation as comp
    def one(n):
        if time.time() > deadline:
            return None
        try:
            lines, mt, pid = comp._best_lyric_for_song(n, 220.0)
            clean = [[float(t), str(x)] for t, x in (lines or []) if x and len(_norm(x)) >= 2]
            if len(clean) >= 6:
                return {'title': str(mt or n), 'lines': clean, 'pid': str(pid or 'netease')}
        except Exception:
            return None
        return None
    out = []
    names = list(names)[:max_names]
    if not names:
        return out
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for r in ex.map(one, names):
                if r:
                    out.append(r)
    except Exception:
        pass
    return out


def compute_clip(item, deps=None, emit=None, deadline_sec=150.0):
    """执行剪辑串烧工作流（纯计算，不写缓存）。成功返回 dict(ok=True, lines, segments, ...)。"""
    t0 = time.time()
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or lm._item_key(item))
    item['key'] = key
    dur = float(item.get('page_duration') or item.get('duration') or lm._duration_of(item) or 0.0)
    if deps is None:
        deps = lm.build_prod_deps(item, key=key)
    # 1) 人声证据
    ev_raw = None
    ev_src = ''
    try:
        ev = deps['asr_read_cached'](item)
        if isinstance(ev, dict) and ev.get('lines'):
            ev_raw = ev.get('lines')
            ev_src = str(ev.get('source') or 'asr_cached')
    except Exception as e:
        ev_raw = None
    rows = _clean_rows(ev_raw or [])
    if len(rows) < 3:
        return {'ok': False, 'error': '剪辑串烧工作流缺少人声证据（无本地 ASR/平台字幕）', 'evidence_source': ev_src}
    if emit:
        try:
            emit({'type': 'clip_medley_stage', 'stage': 'evidence', 'rows': len(rows), 'source': ev_src})
        except Exception:
            pass
    if not dur:
        dur = max(r[2] for r in rows)
    deadline = t0 + float(deadline_sec or 150.0)
    # 2) 原词候选：先采样反搜，再用歌单名补齐
    cands = []
    names = _discover_names(item, deps)
    try:
        snip = _snippet_candidates(rows, dur, t0 + min(55.0, deadline - t0))
        cands.extend(snip)
    except Exception:
        pass
    if len(cands) < 18 or len(names) >= 3:
        try:
            named = _named_candidates(names, t0 + min(110.0, max(55.0, deadline - t0)))
            cands.extend(named)
        except Exception:
            pass
    # 去重
    uniq, seen_t, seen_h = [], set(), set()
    for c in cands:
        h = _lines_hash(c.get('lines'))
        nt = _norm(c.get('title'))
        if h in seen_h:
            continue
        if nt and nt in seen_t:
            continue
        seen_h.add(h)
        if nt:
            seen_t.add(nt)
        uniq.append(c)
    uniq = uniq[:80]
    if not uniq:
        return {'ok': False, 'error': '剪辑串烧工作流未找到任何原词候选', 'evidence_source': ev_src}
    if emit:
        try:
            emit({'type': 'clip_medley_stage', 'stage': 'sources', 'candidates': len(uniq), 'names': len(names)})
        except Exception:
            pass
    # 3) 交给既有 mashup 引擎逐句归属
    import mashup_lyric as mm
    chosen = []
    for c in uniq:
        ttl = str(c.get('title') or '')
        if ' - ' in ttl:
            song, artist = ttl.split(' - ', 1)
        else:
            song, artist = ttl, ''
        chosen.append({
            'artist': artist.strip(), 'song': song.strip(), 'aliases': [song.strip()], 'lang': '',
            'cand': {'title': ttl, 'lines': c.get('lines') or [], 'source': c.get('pid') or 'netease',
                     'source_name': 'netease', 'duration': 0},
        })
    chars = []
    try:
        if isinstance(ev, dict):
            chars = ev.get('chars') or []
    except Exception:
        chars = []
    cfg = dict(mm.DEFAULT_CONFIG)
    cfg.update({'max_songs': 160, 'long_mix_min_duration': 1e9})
    # 显式多歌混剪标记：本工作流已由 medley_router 判为剪辑串烧，不再要求标题能解析出分隔结构
    sub_item = dict(item)
    sub_item['mashup'] = True
    sub_item['force_mashup'] = True
    try:
        res = mm.compose_mashup(sub_item, asr={'lines': rows, 'chars': chars}, chosen_sources=chosen,
                                ref=None, config=cfg)
    except Exception as e:
        return {'ok': False, 'error': '剪辑串烧合成异常：%s' % str(e)[:100], 'evidence_source': ev_src}
    if not isinstance(res, dict) or not res.get('ok') or not res.get('lines'):
        return {'ok': False, 'error': str((res or {}).get('error') or '剪辑串烧未产出可用歌词'),
                'evidence_source': ev_src}
    st = res.get('mashup_stats') or {}
    n_orig = int(st.get('orig_lines') or 0)
    n_fb = int(st.get('asr_fallback_lines') or 0)
    note = ('剪辑串烧工作流（多歌混剪引擎）：人声证据 %d 句（%s）→ 候选原词 %d 首；'
            '原词命中 %d 句 + 人声原句兜底 %d 句，共 %d 句；平均原词相似度 %.2f'
            % (len(rows), ev_src or 'asr', len(uniq), n_orig, n_fb, len(res.get('lines') or []),
               float(st.get('avg_sim') or 0.0)))
    segs = []
    for ms in (res.get('mashup_segments') or []):
        try:
            segs.append({
                'start': round(float(ms.get('start') or 0.0), 2),
                'end': round(float(ms.get('end') or 0.0), 2),
                'name': str(ms.get('song') or ms.get('title') or ''),
                'lines_count': int(ms.get('lines_count') or 0),
            })
        except Exception:
            continue
    out = {
        'ok': True,
        'lines': [[round(float(t), 2), str(x)] for t, x in res.get('lines') or []],
        'segments': segs,
        'align_note': note,
        'match_note': note,
        'evidence_source': ev_src,
        'candidates': len(uniq),
        'names': names[:20],
        'mashup_stats': {k: v for k, v in st.items() if k not in ('sources',)},
        'took_sec': round(time.time() - t0, 1),
    }
    return out
