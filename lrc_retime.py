# -*- coding: utf-8 -*-
"""基于用户选定歌词文本重打轴（一字不改歌词文本、不触发新 GPU ASR 转写）。
直接复用项目 lyrics.unified_lyric_align 的逐句人声锚点对齐与音频包络兜底，写入本地歌词缓存。

优化（wave7）：新增 reconcile_aligned_lines 纯函数，对对齐结果按文本内容做「顺序无关」回填：
- 候选行顺序与音频不一致（副歌重排/局部换序）时不会因贪心匹配失败丢句，按对齐后时间重排；
- 候选多出未唱句/字幕头尾行时剔除，不再连带整串时间偏移；
- 匹配严重不足时安全降级保留所选歌词原顺序/原时间轴并标记 timeline_suspect。

优化（wave9-D 现场/Live 版重锚）：
- 现场/改编版（视频标题或 match/source 含 Live/现场/演唱会/巡演/不插电等）必须按本曲真实人声逐句重锚：
  优先使用本地已缓存逐字 ASR 走 linewise DP 逐句锚定；否则用 smart_lyric.align_lrc_to_audio(live=True) 严格逐句吸附
  （禁用线性拟合 studio 时间兜底，仅保留确认句与紧邻小间隔插值，多唱少唱/延长间奏/变速/串场均按本曲真实唱段重排/剔除）；
- 未取得足够本曲人声锚点时拒绝把原版录音室时间轴当重打轴结果（不锁 manual_aligned、不写缓存、ok=False 提示），
  并保护已有的 manual_aligned / confirmed_by_user 正确缓存不被降级结果覆盖。
"""
import difflib
import json
import os
import re
import time

_LIVE_RT_RE = re.compile(
    r'(?<![A-Za-z])Live(?![A-Za-z])|现场|演唱会|巡演|音乐会|unplugged|不插电|(?<![A-Za-z])tour(?![A-Za-z])', re.I)


def is_live_text(item=None, text=''):
    """现场/改编版判定（item 标题/分P/简介 或 match/source 文本任一命中）。纯函数，可离线测试。"""
    t = ''
    if isinstance(item, dict):
        try:
            _pc = int(item.get('pages_count') or 0)
        except Exception:
            _pc = 0
        _keys = ('title', 'part', 'desc') if _pc > 1 else ('title', 'search_title', 'part', 'desc')
        t = ' '.join(str(item.get(k) or '') for k in _keys)
    elif isinstance(item, str):
        t = item
    return bool(_LIVE_RT_RE.search(t) or _LIVE_RT_RE.search(str(text or '')))


def _norm_retime_text(s):
    """重打轴回填用的文本归一化：仅保留字母数字（含中文/假名），小写。"""
    out = []
    for ch in str(s or '').lower():
        if ch.isalnum():
            out.append(ch)
    return ''.join(out)


def _is_credit_retime(txt):
    s = str(txt or '').strip()
    if not s:
        return True
    return bool(re.match(r'^(?:作词|作曲|编曲|词曲|制作|制作人|混音|母带|吉他|贝斯|鼓|键盘|词|曲|OP|SP)\b|^[^：:\s]{1,10}\s*[:：]', s))


def _text_overlap_ratio(a, b):
    """W21-L：两段歌词文本的字符 2-gram 重合率（0~1，按较短文本的 gram 集合归一化，兼容删/加句）。纯函数。"""
    na, nb = _norm_retime_text(a), _norm_retime_text(b)
    if not na or not nb:
        return 0.0

    def _grams(s):
        if len(s) < 2:
            return set(s)
        return {s[i:i + 2] for i in range(len(s) - 1)}

    ga, gb = _grams(na), _grams(nb)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / float(min(len(ga), len(gb)))


def _script_kind(s):
    """W21-L：粗判文本主脚本（cjk / latin / other），用于判断 ASR 与歌词是否同语种可比较。"""
    t = str(s or '')
    cjk = sum(1 for ch in t if '\u4e00' <= ch <= '\u9fff' or '\u3040' <= ch <= '\u30ff' or '\uac00' <= ch <= '\ud7af')
    lat = sum(1 for ch in t if ('a' <= ch <= 'z') or ('A' <= ch <= 'Z'))
    if cjk >= 2 and cjk >= lat * 0.6:
        return 'cjk'
    if lat >= 2 and lat >= cjk * 0.6:
        return 'latin'
    return 'other'


def _loose_vocal_span(key, dur=0.0):
    """W21-L：只读本曲 ASR 缓存推算有效人声跨度 (first,last)，只剔除制作名单/占位/过短行，不做循环去重。"""
    try:
        import lyrics as _lm_span
        return _lm_span._cached_asr_span_loose(key, dur)
    except Exception:
        return None


def _retime_target_guard(key, clean, item=None, allow_text_change=False):
    """W21-L：重打轴串歌守卫。校验请求重打轴的歌词文本确实属于目标 key 的当前歌曲。

    触发条件（任一，返回 {'ok':False,'code':...,'error':...}；否则返回 None）：
      1) 目标 key 已有 >=4 句缓存歌词，而请求歌词文本与现有缓存文本 2-gram 重合率 < 0.12
         （典型：切歌后前端把上一首歌的歌词连同新歌 key 一起 POST 过来）；
      2) 目标 key 无可用缓存，但本曲已有 ASR 缓存且与请求歌词主脚本一致、字符重合率 < 0.05
         （典型：请求歌词既不是本曲缓存也不是本曲听写内容）。
    allow_text_change=True（用户显式「搜原词/改词重打轴」）时只保留日志标记不做拦截。
    """
    if allow_text_change:
        return None
    try:
        key = str(key or '')
        req_txt = '\n'.join(str(x[1]) for x in (clean or []) if x and len(x) >= 2)
        if not key or not req_txt:
            return None
        import lyrics as _lm_g
        cur = None
        try:
            cur = _lm_g._read_cache(key)
        except Exception:
            cur = None
        cur_lines = (cur or {}).get('lines') or []
        if len(cur_lines) >= 4:
            cur_txt = '\n'.join(str(x[1]) for x in cur_lines if isinstance(x, (list, tuple)) and len(x) >= 2)
            ov = _text_overlap_ratio(req_txt, cur_txt)
            sk_req, sk_cur = _script_kind(req_txt), _script_kind(cur_txt)
            script_conflict = bool(sk_req in ('cjk', 'latin') and sk_cur in ('cjk', 'latin') and sk_req != sk_cur)
            if (script_conflict or ov < 0.30) and len(_norm_retime_text(cur_txt)) >= 20:
                return {
                    'ok': False, 'key': key, 'source': 'retime_text',
                    'source_name': '按选定文本重打轴（已拦截串歌）',
                    'match': (cur or {}).get('match') or (item or {}).get('title') or key,
                    'lines': [[round(float(x[0]), 2), x[1]] for x in clean],
                    'has_time': False, 'time_ok': False, 'manual_aligned': False,
                    'live_detected': False, 'live_reanchored': False,
                    'retime_guard': {'reason': 'text_mismatch_with_current_cache', 'overlap': round(ov, 3),
                                     'current_lines': len(cur_lines), 'request_lines': len(clean)},
                    'manual_q': (cur or {}).get('manual_q'),
                    'error': '所选歌词与本曲当前缓存歌词不一致（疑似切歌后把上一首歌词带进来了），已拒绝重打轴以免串歌覆盖本曲歌词；请刷新为当前歌词后重试',
                    'align_note': '重打轴已拦截：提交的歌词文本不属于当前曲目（文本重合 %.0f%%）' % (ov * 100),
                    'elapsed_sec': 0.0,
                }
        # 缓存缺失/过短：用本曲 ASR 缓存做同语种内容一致性兜底
        try:
            span = _loose_vocal_span(key, float((item or {}).get('duration') or 0) or 180.0)
        except Exception:
            span = None
        if span:
            asr_txt = ''
            try:
                for suf in ('.linewise_asr.json', '.local_asr.json', '.asr.json'):
                    p = os.path.join(_lm_g.LYRIC_DIR, _lm_g._safe_key(key) + suf)
                    if os.path.isfile(p):
                        with open(p, 'r', encoding='utf-8') as f:
                            d = json.load(f)
                        asr_txt = '\n'.join(str(x[1]) for x in (d.get('lines') or []) if isinstance(x, (list, tuple)) and len(x) >= 2)
                        break
            except Exception:
                asr_txt = ''
            if asr_txt and _script_kind(req_txt) == _script_kind(asr_txt):
                ov2 = _text_overlap_ratio(req_txt, asr_txt)
                if ov2 < 0.05:
                    return {
                        'ok': False, 'key': key, 'source': 'retime_text',
                        'source_name': '按选定文本重打轴（已拦截串歌）',
                        'match': (item or {}).get('title') or key,
                        'lines': [[round(float(x[0]), 2), x[1]] for x in clean],
                        'has_time': False, 'time_ok': False, 'manual_aligned': False,
                        'live_detected': False, 'live_reanchored': False,
                        'retime_guard': {'reason': 'text_mismatch_with_cached_asr', 'overlap': round(ov2, 3),
                                         'request_lines': len(clean)},
                        'error': '所选歌词与本曲已缓存人声听写内容不一致（疑似其它歌曲的歌词），已拒绝重打轴以免串歌',
                        'align_note': '重打轴已拦截：提交的歌词与本曲人声听写文本几乎无重合（%.0f%%）' % (ov2 * 100),
                        'elapsed_sec': 0.0,
                    }
    except Exception:
        return None
    return None


def reconcile_aligned_lines(clean, aligned, dur=0.0, min_sim=0.78, allow_degraded_fallback=True, interp_missing=True):
    """把对齐结果回填为「原文本、按音频时间排序」的歌词行（纯函数，可离线测）。

    clean: 用户选定歌词 [[t, text], ...]；aligned: 对齐后的 [[t, text], ...]（可能重排/增删行）。
    返回 dict: {'lines', 'matched', 'interpolated', 'dropped', 'reordered', 'degraded', 'total'}
    - 相同歌词多次出现（副歌重复）按顺序分配到不同的原句出现位置；
    - 相邻原句缺失但前后锚点间隔很小时按原相对位置插值保留；间隔大/首尾多出的未唱句剔除；
    - 有效匹配不足（<40% 或 <4 句）且 allow_degraded_fallback=True 时降级返回原始歌词与原时间轴；
      allow_degraded_fallback=False 时返回空 lines + degraded=True，由上层决定用对齐结果而非 studio 原时间轴。
    """
    clean_rows = []
    for x in (clean or []):
        try:
            t = float(x[0])
            txt = str(x[1] or '').strip()
        except Exception:
            continue
        if txt:
            clean_rows.append([round(max(0.0, t), 3), txt])
    al_rows = []
    for x in (aligned or []):
        try:
            t = float(x[0])
            txt = str(x[1] or '').strip()
        except Exception:
            continue
        if txt:
            al_rows.append([round(max(0.0, t), 3), txt])
    total = len(clean_rows)
    if total == 0:
        return {'lines': [], 'matched': 0, 'interpolated': 0, 'dropped': 0,
                'reordered': 0, 'degraded': True, 'total': 0}

    al_rows.sort(key=lambda r: r[0])
    norms = [_norm_retime_text(r[1]) for r in clean_rows]
    by_norm = {}
    for i, nn in enumerate(norms):
        if nn:
            by_norm.setdefault(nn, []).append(i)

    used = set()
    matched = []          # [time, clean_idx, sim]
    last_idx = -1
    unmatched_al = 0
    for t, txt in al_rows:
        rn = _norm_retime_text(txt)
        pick, pick_sim = -1, 0.0
        if rn:
            cands = [i for i in by_norm.get(rn, []) if i not in used]
            if cands:
                later = [i for i in cands if i > last_idx]
                pick = min(later) if later else min(cands)
                pick_sim = 1.0
            else:
                # 允许轻微文字差异（对齐环节清洗/截断）：在未使用原句里找最相似的一句
                best = -1.0
                for i, nn in enumerate(norms):
                    if i in used or not nn or not rn:
                        continue
                    la, lb = len(rn), len(nn)
                    if min(la, lb) / float(max(la, lb)) < 0.55:
                        continue
                    sm = difflib.SequenceMatcher(None, rn, nn, autojunk=False)
                    sim = sm.ratio()
                    if sim > best:
                        best, pick = sim, i
                if pick >= 0 and best >= min_sim:
                    pick_sim = best
                else:
                    pick, pick_sim = -1, 0.0
        if pick >= 0:
            used.add(pick)
            matched.append([round(float(t), 2), pick, round(pick_sim, 3)])
            if pick > last_idx:
                last_idx = pick
        else:
            unmatched_al += 1

    matched_n = len(matched)
    # 有效匹配不足 → 安全降级，原样保留所选歌词顺序与原时间轴（绝不整串偏移）
    if total >= 4 and (matched_n < max(4, int(total * 0.40)) or matched_n == 0):
        fallback = ([[round(float(r[0]), 2), r[1]] for r in clean_rows]
                    if allow_degraded_fallback else [])
        return {'lines': fallback, 'matched': matched_n, 'interpolated': 0,
                'dropped': unmatched_al, 'reordered': 0, 'degraded': True, 'total': total}

    matched_by_idx = {m[1]: m[0] for m in matched}
    rows = [[m[0], clean_rows[m[1]][1]] for m in matched]
    out_of_order = 0
    prev_idx = -1
    for m in matched:
        if m[1] < prev_idx:
            out_of_order += 1
        prev_idx = max(prev_idx, m[1])

    interp_n = 0
    dropped_n = unmatched_al
    for idx in range(total):
        if idx in matched_by_idx:
            continue
        txt = clean_rows[idx][1]
        nn = norms[idx]
        if (not interp_missing) or len(nn) < 2 or _is_credit_retime(txt):
            dropped_n += 1
            continue
        prevs = [i for i in matched_by_idx if i < idx]
        nexts = [i for i in matched_by_idx if i > idx]
        prev_i = max(prevs) if prevs else None
        next_i = min(nexts) if nexts else None
        if prev_i is not None and next_i is not None and (next_i - prev_i) <= 3:
            tp, tn = matched_by_idx[prev_i], matched_by_idx[next_i]
            if 0 <= tp < tn and (tn - tp) <= 30.0:
                lt_p, lt_n = clean_rows[prev_i][0], clean_rows[next_i][0]
                if lt_n - lt_p > 0.05:
                    frac = (clean_rows[idx][0] - lt_p) / (lt_n - lt_p)
                    frac = max(0.12, min(0.88, frac))
                else:
                    frac = 0.5
                t_in = tp + frac * (tn - tp)
                t_in = min(tn - 0.12, max(tp + 0.12, t_in))
                rows.append([round(t_in, 2), txt])
                interp_n += 1
                continue
        dropped_n += 1

    rows.sort(key=lambda r: r[0])
    # 强制时间严格递增，避免重复时间戳导致整串覆盖
    out_rows = []
    prev_t = -10.0
    try:
        dur_v = float(dur or 0)
    except Exception:
        dur_v = 0.0
    for t, txt in rows:
        t = round(max(0.0, float(t)), 2)
        if dur_v and t > dur_v + 2.0:
            dropped_n += 1
            continue
        if prev_t > -5 and t < prev_t + 0.22:
            t = round(prev_t + 0.22, 2)
        out_rows.append([t, txt])
        prev_t = t

    degraded = False
    if total >= 4 and len(out_rows) < 4:
        degraded = True
        out_rows = ([[round(float(r[0]), 2), r[1]] for r in clean_rows]
                    if allow_degraded_fallback else [])
    return {
        'lines': out_rows,
        'matched': matched_n,
        'interpolated': interp_n,
        'dropped': dropped_n,
        'reordered': out_of_order,
        'degraded': degraded,
        'total': total,
    }


def _cached_asr_data(item, key, dur=0.0):
    """读取本曲已缓存逐字/逐句 ASR（只读本地文件，不启动子进程/GPU/不下载）。"""
    import lyrics as _lm
    paths = []
    try:
        paths.append(_lm._lw_asr_cache_path(key))
    except Exception:
        pass
    try:
        paths.append(_lm._fast_local_asr_path(key))
    except Exception:
        pass
    for p in paths:
        try:
            if not p or not os.path.isfile(p):
                continue
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if not isinstance(d, dict) or not d.get('ok'):
                continue
            chars = d.get('chars') or []
            lines = d.get('lines') or []
            if len(chars) >= 10 or len(lines) >= 4:
                return {'lines': lines, 'chars': chars, 'lang': d.get('asr_lang') or d.get('lang') or ''}
        except Exception:
            continue
    return None


def _lines_changed(a, b, eps=0.2):
    try:
        if len(a) != len(b):
            return True
        for x, y in zip(a, b):
            if abs(float(x[0]) - float(y[0])) > eps:
                return True
        return False
    except Exception:
        return True


def _strict_live_reanchor(clean, item, dur=0.0, asr_data=None):
    """现场/改编版严格重锚：用本曲真人声逐字时间戳对原词逐句吸附/重排/剔除未唱句（纯 CPU）。"""
    key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    if asr_data is None:
        asr_data = _cached_asr_data(item, key, dur)
    if not asr_data:
        return None
    try:
        import smart_lyric as _sm
        al = _sm.align_lrc_to_audio(clean, asr_data, item, dur or None,
                                    drop_unmatched=False, global_reorder=True,
                                    keep_interpolated=True, live=True)
        if isinstance(al, dict) and al.get('ok') and al.get('live_reanchored') and al.get('lines'):
            return al
    except Exception:
        return None
    return None


def _refuse_live_note():
    return ('现场/改编版重打轴未取得足够本曲逐句真人声锚点，已拒绝沿用原版录音室时间轴；'
            '请先播放或点「生成字幕」让本曲完成人声识别后再重打轴，或手动校准后固化')


def retime_lines(item, lines, source='', match='', allow_text_change=False):
    t0 = time.time()
    if not isinstance(lines, list) or len(lines) < 4:
        return {'ok': False, 'error': '歌词行数太少，无法重打轴'}

    import lyrics as _lm

    clean = []
    for x in lines:
        try:
            if isinstance(x, dict):
                t, txt = float(x.get('t') or 0), str(x.get('text') or '').strip()
            else:
                t, txt = float(x[0]), str(x[1] or '').strip()
            if txt and t >= 0:
                clean.append([round(t, 3), txt])
        except Exception:
            continue
    if len(clean) < 4:
        return {'ok': False, 'error': '有效歌词文本不足 4 行'}

    key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    t_enter_rt = time.time()
    dur = float((item or {}).get('page_duration') or (item or {}).get('duration') or 0) or _lm._it_dur(item) or 180.0
    live = bool(is_live_text(item, str(source or '') + ' ' + str(match or '')))
    orig_lines = [[round(float(r[0]), 2), r[1]] for r in clean]

    # W21-L：串歌守卫——重打轴前先校验提交的歌词文本属于目标 key 当前歌曲，防止切歌后把上一首歌词写进本曲缓存
    _gr = _retime_target_guard(key, clean, item=item, allow_text_change=allow_text_change)
    if _gr is not None:
        _gr['elapsed_sec'] = round(time.time() - t0, 2)
        return _gr

    # ================= 现场/改编版：必须按本曲真人声逐句重锚，绝不沿用原版时间轴 =================
    if live:
        chosen = None
        mode = ''
        note_extra = ''
        scale_v, shift_v = 1.0, 0.0
        # 1) 优先严格逐句重锚（全局重排+剔除未唱句+紧邻小间隔插值，禁用线性拟合 studio 兜底）
        al = _strict_live_reanchor(clean, item, dur)
        if al is not None:
            chosen = [[round(float(x[0]), 2), str(x[1])] for x in (al.get('lines') or [])]
            mode = 'strict'
            scale_v = float(al.get('scale') or 1.0)
            shift_v = float(al.get('shift') or 0.0)
            note_extra = str(al.get('note') or '')
        # 2) 严格重锚不足时退到逐句 DP（复用缓存逐字 ASR，保留原文并逐句人声锚定）
        line_info = {'applied': False}
        if not chosen:
            nl_line, note_line = None, ''
            try:
                nl_line, note_line, line_info = _lm._align_lines_linewise(
                    clean, item, dur, allow_run=False, lock_wait=20, allow_multi=False)
            except Exception:
                nl_line, note_line, line_info = None, '', {'applied': False}
            if nl_line and line_info.get('applied') and int(line_info.get('anchors') or 0) >= 3:
                chosen = [[round(float(x[0]), 2), str(x[1])] for x in nl_line]
                mode = 'linewise'
                note_extra = note_line or ('已按本曲逐句人声锚点重锚（%d 个锚点）' % int(line_info.get('anchors') or 0))
        if not chosen:
            note = _refuse_live_note()
            return {
                'ok': False, 'key': key, 'source': source or 'retime_text',
                'source_name': '按选定文本重打轴（现场版未重锚）',
                'match': match or (item or {}).get('title') or key,
                'lines': orig_lines, 'has_time': True, 'time_ok': False, 'manual_aligned': False,
                'linewise_aligned': False, 'retimed_pure_text_keep': True, 'degraded': True,
                'live_detected': True, 'live_reanchored': False, 'timeline_suspect': True,
                'retime_unanchored': True, 'unaligned': True, 'error': note, 'align_note': note,
                'match_note': '现场/改编版重打轴：仅接受本曲真人声逐句锚点，不盲用原版录音室时间轴',
                'elapsed_sec': round(time.time() - t0, 2),
            }
        rec = reconcile_aligned_lines(clean, chosen, dur=dur, allow_degraded_fallback=False,
                                      interp_missing=(mode == 'linewise'))
        final_lines = rec.get('lines') or []
        if len(final_lines) < 4 and chosen:
            # 现场版有效唱句较少时直接用本曲人声实证行（仍不是 studio 时间轴）
            final_lines = chosen
        if len(final_lines) < 4:
            note = _refuse_live_note()
            return {
                'ok': False, 'key': key, 'source': source or 'retime_text',
                'source_name': '按选定文本重打轴（现场版未重锚）',
                'match': match or (item or {}).get('title') or key,
                'lines': orig_lines, 'has_time': True, 'time_ok': False, 'manual_aligned': False,
                'linewise_aligned': False, 'retimed_pure_text_keep': True, 'degraded': True,
                'live_detected': True, 'live_reanchored': False, 'timeline_suspect': True,
                'retime_unanchored': True, 'unaligned': True, 'error': note, 'align_note': note,
                'elapsed_sec': round(time.time() - t0, 2),
            }
        extra_note = '；现场/改编版已按本曲真人声逐句重锚（%s，%d 句）' % (
            '严格人声锚定' if mode == 'strict' else '逐句人声锚定', len(final_lines))
        if rec.get('reordered'):
            extra_note += '；检测到歌词顺序与音频不一致，已按本曲人声锚点重排 %d 句' % int(rec.get('reordered') or 0)
        if int(rec.get('dropped') or 0) > 0:
            extra_note += '；剔除/未采用未唱或无效句 %d 句' % int(rec.get('dropped') or 0)
        out = {
            'ok': True, 'key': key, 'source': source or 'retime_text',
            'source_name': '按选定文本重打轴（现场版重锚）',
            'match': match or (item or {}).get('title') or key,
            'lines': final_lines, 'has_time': True, 'time_ok': True,
            'manual_aligned': True, 'linewise_aligned': True, 'retimed_pure_text_keep': True,
            'degraded': False, 'live_detected': True, 'live_reanchored': True,
            'live_mode': mode, 'timeline_suspect': False, 'retime_unanchored': False,
            'reordered': int(rec.get('reordered') or 0),
            'reconcile': {'matched': int(rec.get('matched') or 0), 'interpolated': int(rec.get('interpolated') or 0),
                          'dropped': int(rec.get('dropped') or 0), 'total': int(rec.get('total') or len(clean))},
            'align_note': ('按选定文本重打轴（%d 句，原文未改）：%s%s'
                           % (len(final_lines), note_extra or ('偏移 %+.2fs' % float(shift_v or 0)), extra_note)).strip(),
            'match_note': '保留选定歌词原文，按本曲真人声逐句锚点重新对轴（未做新 ASR 文字识别，禁用原版时间轴兜底）',
            'applied_offset': float(shift_v or 0),
            'smart_scale': round(scale_v, 4), 'smart_shift': round(shift_v, 3),
            'elapsed_sec': round(time.time() - t0, 2),
        }
        try:
            out = _lm._finalize_and_cache(key, out, dur, write=True)
        except Exception as e:
            try:
                out.update(_lm._lines_time_info(out, dur))
                _lm._ensure_phonetics_synced(out)
            except Exception:
                pass
            out['cache_warn'] = str(e)[:80]
        out['elapsed_sec'] = round(time.time() - t0, 2)
        return out

    # ================= 非现场：原有统一对轴（人声锚点 -> 文本投票 -> 包络），但无证据时不锁定 =================
    nl, off, note, ok_v = _lm.unified_lyric_align(clean, item, dur, aggressive=False)
    note_s = str(note or '')
    changed = _lines_changed(clean, nl or [])
    evidence = bool(changed or ('真实人声' in note_s) or ('逐句打轴' in note_s))
    # 顺序无关回填：保留原歌词文字，按音频时间重排；多出未唱句剔除，匹配不足安全降级
    try:
        rec = reconcile_aligned_lines(clean, nl or [], dur=dur)
    except Exception:
        rec = {'lines': orig_lines, 'matched': 0,
               'interpolated': 0, 'dropped': 0, 'reordered': 0, 'degraded': True, 'total': len(clean)}
    final_lines = rec.get('lines') or []
    if len(final_lines) < 4:
        final_lines = orig_lines
        rec['degraded'] = True

    extra_note = ''
    if rec.get('degraded'):
        extra_note += '；重打轴匹配不足，已安全降级保留所选歌词原顺序/原时间轴'
    elif rec.get('reordered'):
        extra_note += '；检测到歌词顺序与音频不一致，已按本曲人声锚点重排 %d 句' % int(rec.get('reordered') or 0)
    if int(rec.get('dropped') or 0) > 0:
        extra_note += '；剔除/未采用未唱或无效句 %d 句' % int(rec.get('dropped') or 0)
    if not evidence:
        extra_note += '；未取得本曲人声证据，保持原时间轴且未锁定为手动校对（可先播放/生成字幕后再重打轴）'

    # W21-L：本曲人声覆盖体检——候选文本若只覆盖本曲真实人声的一段时间（短版/删段异版），
    # 不把它锁成手动校对并明确提示换完整版原词（避免「时间轴重打完但缺了一大段/末尾」仍被判为对）。
    _vspan, _vcov, _low_cov = None, None, False
    try:
        _vspan = _loose_vocal_span(key, dur)
        if _vspan and (float(_vspan[1]) - float(_vspan[0])) >= max(20.0, float(dur) * 0.25):
            _ts = [float(x[0]) for x in final_lines if x and len(x) >= 2 and not _is_credit_retime(x[1])]
            if _ts:
                _f, _l = min(_ts), max(_ts)
                _v0, _v1 = float(_vspan[0]), float(_vspan[1])
                _vcov = max(0.0, min(_l, _v1) - max(_f, _v0)) / max(1.0, _v1 - _v0)
                if _vcov < 0.80 and _l < _v1 - 10.0:
                    _low_cov = True
                    extra_note += ('；本曲有效人声约 %.0f~%.0fs，所选歌词仅覆盖约 %.0f%%（版本可能偏短/删段，'
                                   '建议用「歌词源」或「搜原词」换完整版后重打轴）' % (_v0, _v1, _vcov * 100.0))
    except Exception:
        _low_cov = False

    try:
        import lyric_task_manager as _ltm_rt
        if _ltm_rt.is_current_thread_cancelled(key) or _ltm_rt.is_key_invalidated_since(key, t_enter_rt):
            return {'ok': False, 'cancelled': True, 'key': key, 'lines': orig_lines,
                    'error': '重打轴已取消（切歌/新任务覆盖）', 'elapsed_sec': round(time.time() - t0, 2)}
    except Exception:
        pass

    out = {
        'ok': True,
        'key': key,
        'source': source or 'retime_text',
        'source_name': '按选定文本重打轴',
        'match': match or (item or {}).get('title') or key,
        'lines': final_lines,
        'has_time': True,
        'time_ok': bool(not rec.get('degraded') and not _low_cov),
        'manual_aligned': bool(evidence and not _low_cov),
        'linewise_aligned': bool(evidence),
        'retimed_pure_text_keep': True,
        'degraded': bool(rec.get('degraded')),
        'retime_unanchored': bool(not evidence),
        'live_detected': False,
        'reordered': int(rec.get('reordered') or 0),
        'reconcile': {'matched': int(rec.get('matched') or 0), 'interpolated': int(rec.get('interpolated') or 0),
                      'dropped': int(rec.get('dropped') or 0), 'total': int(rec.get('total') or len(clean))},
        'timeline_suspect': bool(rec.get('degraded') or not evidence or _low_cov),
        'low_vocal_coverage': bool(_low_cov),
        'vocal_span': list(_vspan) if _vspan else None,
        'vocal_coverage': round(float(_vcov), 3) if _vcov is not None else None,
        'align_note': ('按选定文本重打轴（%d 句，原文未改）：%s%s'
                       % (len(final_lines), note_s or ('偏移 %+.2fs' % float(off or 0)), extra_note)).strip(),
        'match_note': '保留选定歌词原文，按本曲人声锚点/音频包络重新对轴（未做新 ASR 文字识别）',
        'applied_offset': float(off or 0),
        'elapsed_sec': round(time.time() - t0, 2),
    }
    try:
        out = _lm._finalize_and_cache(key, out, dur, write=True)
    except Exception as e:
        try:
            out.update(_lm._lines_time_info(out, dur))
            _lm._ensure_phonetics_synced(out)
        except Exception:
            pass
        out['cache_warn'] = str(e)[:80]
    out['elapsed_sec'] = round(time.time() - t0, 2)
    return out
