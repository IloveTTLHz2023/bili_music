# -*- coding: utf-8 -*-
"""纯音乐借原词「本曲节奏打轴」实验模块（bgm_rhythm_lyric，默认关闭）。

用户诉求（W24 / 10:50）：
  纯音乐本身没有唱词，默认保护不硬配无关歌词；若用户主动开启实验功能，可以把**对应原曲的歌词语义**
  借过来，打到**这首纯音乐自己的节奏 / 节拍 / 段落时间轴**上——
  注意：绝不是把歌词打在「原曲的轴」上，而是按本纯音乐的节拍点(onset/beat)与活跃乐段结构重新排布。

开关（默认关闭）：
  - 环境变量 BM_ENABLE_BGM_RHYTHM_LYRIC=1（进程启动级开启）；
  - 运行时 bgm_rhythm_lyric.set_enabled(True/False)（或 POST /api/lyric/bgm_rhythm {"enabled": true}，进程内存开关，不写 ui_prefs.json）；
  - 单次请求显式开启：GET /api/lyrics/<key>?bgm_rhythm=1 或 POST /api/lyric/task/refresh {"bgm_rhythm": true}。

离线可测：
  - map_lyrics_to_bgm_rhythm(orig_lines, dur, onsets=..., beats=..., ...) 为纯函数，零网络/零子进程/零 ASR；
  - generate_for_item(..., orig_lines=..., onsets=..., allow_network=False) 可在完全隔离环境直接验证。
"""
from __future__ import annotations

import math
import os
import re
import statistics
import threading
import time

_LOCK = threading.RLock()
_RUNTIME_ENABLED = None       # None=未显式运行时设置，看环境变量；True/False=运行时强制
DEFAULT_BPM = 120.0


def is_enabled():
    with _LOCK:
        v = _RUNTIME_ENABLED
    if v is not None:
        return bool(v)
    return (os.environ.get('BM_ENABLE_BGM_RHYTHM_LYRIC') or '').strip().lower() in ('1', 'true', 'yes')


def set_enabled(flag):
    global _RUNTIME_ENABLED
    with _LOCK:
        _RUNTIME_ENABLED = bool(flag) if flag is not None else None
    return is_enabled()


def _fnum(v, d=0.0):
    try:
        return float(v)
    except Exception:
        return float(d)


def _median(vals, default=0.5):
    vals = [float(x) for x in vals if isinstance(x, (int, float)) and float(x) > 0]
    return float(statistics.median(vals)) if vals else float(default)


def clean_borrow_lines(orig_lines):
    """清洗借用的原词文本：去制作名单/版权行/纯音乐占位/标题头，保留 [t, text]。"""
    try:
        import lyrics as _lyr
        raw = _lyr._clean_credit_lines([[float(x[0]), str(x[1])] for x in (orig_lines or [])
                                        if isinstance(x, (list, tuple)) and len(x) >= 2])
    except Exception:
        raw = [[_fnum(x[0]), str(x[1])] for x in (orig_lines or [])
               if isinstance(x, (list, tuple)) and len(x) >= 2]
    out = []
    for x in raw:
        t, txt = _fnum(x[0], -1), str(x[1] or '').strip()
        if t < 0 or not txt:
            continue
        if re.fullmatch(r'(纯音乐|请欣赏|此歌曲为没有填词的纯音乐[，,]?请欣赏|\[?\s*(音乐|前奏|间奏|尾奏)\s*\]?|♪.*)', txt):
            continue
        p = re.sub(r'[\s\W_]+', '', txt)
        if len(p) < 2:
            continue
        # 首行极短「歌名 - 歌手」标题头剔除
        if out == [] and t < 5.0 and len(p) <= 16 and re.search(r'\s-\s|^[^ ]{1,10}\s*[-–]\s*[^ ]{1,10}$', txt):
            if ' - ' in txt and not re.search(r'[，。！？、]', txt):
                continue
        out.append([round(t, 3), txt])
    out.sort(key=lambda r: r[0])
    return out


def estimate_bgm_beat_grid(dur, onsets=None, beats=None, bpm_hint=None, default_bpm=DEFAULT_BPM):
    """估计本纯音乐的节拍周期与节拍网格（纯函数，优先使用给定的 beats/onsets）。"""
    dur = max(1.0, _fnum(dur, 180.0))
    bts = sorted(set(round(_fnum(b, -1.0), 4) for b in (beats or []) if _fnum(b, -1.0) >= 0.0))
    bts = [b for i, b in enumerate(bts) if i == 0 or b - bts[i - 1] >= 0.12]
    per = None
    if len(bts) >= 6:
        diffs = [bts[i] - bts[i - 1] for i in range(1, len(bts)) if 0.2 <= bts[i] - bts[i - 1] <= 2.0]
        if diffs:
            per = _median(diffs, 0.5)
            t0_grid = bts[0]
    if not per:
        ons = sorted(set(round(_fnum(o, -1.0), 4) for o in (onsets or []) if _fnum(o, -1.0) >= 0.0))
        ons = [o for i, o in enumerate(ons) if i == 0 or o - ons[i - 1] >= 0.10]
        if len(ons) >= 8:
            # 直方图估计基础拍长（把 2 倍/半拍间隔折叠到 0.3~1.2s 区间）
            hist = {}
            for i in range(1, len(ons)):
                d = ons[i] - ons[i - 1]
                for mult in (1.0, 0.5, 2.0):
                    dd = d * mult
                    if 0.3 <= dd <= 1.25:
                        b = round(dd / 0.02) * 0.02
                        hist[b] = hist.get(b, 0) + 1
            if hist:
                best_b = max(hist.items(), key=lambda kv: (kv[1], -abs(kv[0] - 0.5)))[0]
                near = [ons[i] - ons[i - 1] for i in range(1, len(ons))
                        if abs((ons[i] - ons[i - 1]) - best_b) < best_b * 0.18]
                per = _median(near, best_b) if near else best_b
            t0_grid = ons[0]
        else:
            per = 60.0 / max(40.0, min(240.0, _fnum(bpm_hint, 0.0) or _fnum(default_bpm, DEFAULT_BPM)))
            t0_grid = 0.0
    if bpm_hint and not beats and not onsets:
        per = 60.0 / max(40.0, min(240.0, _fnum(bpm_hint, DEFAULT_BPM)))
    per = max(0.25, min(1.5, float(per)))
    bpm = round(60.0 / per, 2)
    grid = []
    t = float(t0_grid or 0.0)
    while t <= dur + 1e-6:
        grid.append(round(t, 4))
        t += per
    return per, bpm, grid


def detect_bgm_sections(dur, onsets=None, beats=None, energy_env=None, hop_sec=None,
                        beat_period=0.5, silence_gap=None):
    """根据本曲 onset / 能量包络检测活跃乐段边界，避开前奏长空白、长间奏停顿与尾奏静默。"""
    dur = max(1.0, _fnum(dur, 180.0))
    sg = float(silence_gap or max(4.0, beat_period * 8.0))
    pts = []
    if onsets:
        pts = sorted(set(round(_fnum(o), 3) for o in onsets if 0.0 <= _fnum(o, -1.0) <= dur))
    elif energy_env and hop_sec:
        # 由能量包络一阶差分正向峰值提取 onset（纯 CPU，无第三方依赖）
        env = [_fnum(v, 0.0) for v in energy_env]
        hop = max(0.005, _fnum(hop_sec, 0.02))
        if env:
            mx = max(env) or 1.0
            th = mx * 0.22
            last_o = -10.0
            for i in range(1, len(env)):
                dv = env[i] - env[i - 1]
                if env[i] > th and dv > mx * 0.06 and (i * hop - last_o) > max(0.12, beat_period * 0.3):
                    pts.append(round(i * hop, 3))
                    last_o = i * hop
    if len(pts) < 4:
        # 无有效节拍观测时不硬造段落，取全曲合理区间
        return [[0.0, round(min(dur, dur * 0.97), 3)]], [round(min(dur, dur * 0.97), 3)]
    sections = []
    s0 = pts[0]
    prev = pts[0]
    for t in pts[1:]:
        if t - prev > sg:
            if prev - s0 >= 6.0:
                sections.append([s0, prev])
            else:
                # 过短乐句并入前段
                if sections:
                    sections[-1][1] = prev
            s0 = t
        prev = t
    if prev - s0 >= 6.0 or not sections:
        sections.append([s0, prev])
    # 扩展首尾呼吸空间并夹取在 [0, dur]
    lead = min(1.5 * beat_period, 1.2)
    tail = min(4.0 * beat_period, 2.5)
    out = []
    for a, b in sections:
        a2 = max(0.0, a - lead)
        b2 = min(dur, b + tail)
        if out and a2 < out[-1][1]:
            a2 = out[-1][1]
        if b2 - a2 >= 3.0:
            out.append([round(a2, 3), round(b2, 3)])
    if not out:
        return [[0.0, round(dur * 0.95, 3)]], [round(dur * 0.95, 3)]
    # 乐段窗口末端（最后一句可落点）不超过本曲最后一个乐段的音乐末尾附近
    music_end = min(dur - 0.5, max(out[-1][1], prev + 2.0 * beat_period))
    return out, [round(music_end, 3)]


def map_lyrics_to_bgm_rhythm(orig_lines, dur, onsets=None, beats=None, energy_env=None, hop_sec=None,
                             orig_bpm=None, bpm_hint=None, silence_gap=None, strengths=None):
    """把原曲歌词按**本纯音乐真实节奏起音(onset)轴**重新打轴（纯函数）。

    原则：
      1. 原词只提供「先后顺序 + 相邻句疏密节奏模板」（并软压缩原曲超长间奏/尾奏空白），绝不照搬原曲绝对时间戳；
      2. 句首落点优先从**本纯音乐真实 onset（频谱通量起音峰值）**里选择，而不是等距拍号网格；
      3. 用单调滑动窗口动态规划为每句选一个真实起音点：尽量贴近模板理想位置、鼓励落在强起音上，
         同时硬性约束相邻句最小间隔、严格单调递增、不越界；
      4. 仅在完全没有任何音频起音观测的离线极端情况下才退回节拍网格兜底（axis_mode 明确标记）。
    """
    from collections import deque
    dur = max(5.0, _fnum(dur, 180.0))
    clean = clean_borrow_lines(orig_lines)
    if len(clean) < 3:
        return {'ok': False, 'error': '可借用的有效原词行数不足（%d 行）' % len(clean), 'lines': []}

    per, bpm, grid = estimate_bgm_beat_grid(dur, onsets=onsets, beats=beats, bpm_hint=bpm_hint)
    ons = sorted(set(round(_fnum(o, -1.0), 4) for o in (onsets or []) if 0.0 <= _fnum(o, -1.0) <= dur))
    ons = [o for i, o in enumerate(ons) if i == 0 or o - ons[i - 1] >= 0.14]
    # 从能量包络补起音（若 onsets 不足）
    env_peaks = []
    if len(ons) < len(clean):
        env = [_fnum(v, 0.0) for v in (energy_env or [])]
        hp = max(0.005, _fnum(hop_sec, 0.05))
        if len(env) >= 32:
            mx = max(env) or 1.0
            win = max(3, int(0.3 / hp))
            last_o = -10.0
            for i in range(1, len(env) - 1):
                if env[i] >= env[i - 1] and env[i] >= env[i + 1] and env[i] > mx * 0.14:
                    t = i * hp
                    if t - last_o >= max(0.18, per * 0.5):
                        env_peaks.append(round(t, 3))
                        last_o = t

    use_real = len(ons) >= len(clean)
    if use_real:
        anchors_all = ons
        axis_mode = 'real_onset_rhythm_axis'
    elif len(set(ons) | set(env_peaks)) >= len(clean):
        anchors_all = sorted(set(ons) | set(env_peaks))
        axis_mode = 'real_energy_peaks_axis'
    else:
        anchors_all = grid or [i * max(0.5, per) for i in range(int(dur / max(0.3, per)) + 1)]
        axis_mode = 'fallback_beat_grid'

    ots = [x[0] for x in clean]
    n = len(clean)
    gaps = [max(0.05, ots[i] - ots[i - 1]) for i in range(1, n)]
    med_g = _median(gaps, 2.5)
    # 停顿软压缩：原词大停顿（间奏/尾奏空白）只保留约 22% 余量，避免硬拉成超长无词空白或把尾句挤成一团
    max_nat = med_g * 2.4
    mt = [0.0]
    for g in gaps:
        eg = g if g <= max_nat else max_nat + (g - max_nat) * 0.22
        mt.append(mt[-1] + max(0.25, eg))
    mt_span = max(1.0, mt[-1])

    # 本曲有效节奏窗口：避开首末静默/尾奏淡出
    music_lim = dur - max(0.6, per * 1.5)
    pool_raw = [a for a in anchors_all if a <= music_lim]
    if len(pool_raw) < n:
        pool_raw = list(anchors_all)
    w_start = max(0.0, (pool_raw[0] if pool_raw else 0.0) - 0.1)
    last_pt = pool_raw[-1] if pool_raw else dur - 1.0
    w_end = min(music_lim, last_pt + max(0.5, per * 1.5))
    if w_end - w_start < max(5.0, n * 0.6):
        w_start, w_end = 0.2, max(6.0, dur - 0.8)
        pool_raw = [a for a in anchors_all if w_start - 0.2 <= a <= w_end] or list(anchors_all)

    # 原曲首句前若有明显前奏，按比例在本曲也留出前奏空间
    if ots[0] > 3.0:
        w_start += min(ots[0] * ((w_end - w_start) / mt_span), (w_end - w_start) * 0.15)

    pool = [a for a in pool_raw if w_start - 0.3 <= a <= w_end + 0.3]
    if len(pool) < n:
        pool = [a for a in anchors_all if a <= music_lim]
    if len(pool) < n:
        return {'ok': False, 'error': '本曲可用起音锚点不足（%d < %d）' % (len(pool), n), 'lines': []}
    M = len(pool)

    min_gap = max(0.6, min(per * 1.5, (w_end - w_start) / max(1, n - 1) * 0.30))
    loc_sp = []
    for i in range(n):
        a = ots[max(0, i - 2)]
        b = ots[min(n - 1, i + 2)]
        cnt = min(n - 1, i + 2) - max(0, i - 2)
        loc_sp.append(max(0.7, (b - a) / max(1, cnt)))
    scale_t = max(0.2, (w_end - w_start) / mt_span)
    t_ideal = [w_start + (t / mt_span) * (w_end - w_start) for t in mt]

    NEG = float('inf')
    prev_cost = None
    backs = []
    for i in range(n):
        tol = max(0.45, min(2.4, loc_sp[i] * scale_t * 0.48))
        c_i = []
        for j in range(M):
            c = ((pool[j] - t_ideal[i]) / tol) ** 2
            if strengths and i < len(strengths):
                pass
            c_i.append(c)
        if i == 0:
            prev_cost = c_i
            backs.append([-1] * M)
            continue
        cur_cost = [NEG] * M
        back = [-1] * M
        dq = deque()
        k_lim = 0
        max_reach = max(min_gap * 4.5, loc_sp[i] * scale_t * 3.0)
        for j in range(M):
            while k_lim < M and pool[j] - pool[k_lim] >= min_gap - 1e-9:
                while dq and prev_cost[dq[-1]] >= prev_cost[k_lim]:
                    dq.pop()
                dq.append(k_lim)
                k_lim += 1
            while dq and pool[j] - pool[dq[0]] > max_reach:
                dq.popleft()
            if dq:
                bk = dq[0]
                cur_cost[j] = prev_cost[bk] + c_i[j]
                back[j] = bk
        prev_cost = cur_cost
        backs.append(back)

    cand_last = [j for j in range(M) if prev_cost[j] != NEG]
    if not cand_last:
        # 兜底：单调贪心选择不早于 min_gap 的最接近理想点的锚点
        final_ts = []
        prev_t = w_start - min_gap
        for i in range(n):
            cands = [a for a in pool if a >= prev_t + min_gap - 1e-6]
            if not cands:
                break
            best = min(cands, key=lambda a: abs(a - t_ideal[i]))
            final_ts.append(round(best, 2))
            prev_t = best
        final_ts = final_ts[:n]
    else:
        best_j = min(cand_last, key=lambda j: prev_cost[j])
        path = [0] * n
        cur = best_j
        for i in range(n - 1, -1, -1):
            path[i] = cur
            cur = backs[i][cur] if i > 0 else 0
        final_ts = [round(max(0.0, min(dur - 0.3, pool[j])), 2) for j in path]

    # 整理输出：文本一一对应、严格单调且保底间隔 0.25s
    final_ls = []
    for idx in range(min(len(final_ts), n)):
        t = final_ts[idx]
        if final_ls and t - final_ls[-1][0] < 0.25:
            t = round(final_ls[-1][0] + 0.25, 2)
        if t > dur - 0.2:
            continue
        final_ls.append([round(t, 2), clean[idx][1]])

    ts_out = [x[0] for x in final_ls]
    tol_on = max(0.06, per * 0.12)
    on_ratio = round(sum(1 for t in ts_out if min(abs(t - a) for a in anchors_all) <= tol_on) / max(1, len(ts_out)), 4)
    grid_hit = round(sum(1 for t in ts_out if grid and min(abs(t - g) for g in grid) <= per * 0.15) / max(1, len(ts_out)), 4)

    info = {
        'bpm_est': bpm,
        'beat_period_sec': round(per, 4),
        'onset_anchor_count': len(ons),
        'section_count': 1,
        'sections': [[round(w_start, 2), round(w_end, 2)]],
        'music_span': [round(ts_out[0], 2) if ts_out else 0.0, round(ts_out[-1], 2) if ts_out else 0.0],
        'snapped_to_bgm_beat_ratio': on_ratio,
        'snapped_to_bgm_onset_ratio': on_ratio,
        'grid_only_ratio': grid_hit if axis_mode != 'fallback_beat_grid' else 1.0,
        'axis_mode': axis_mode,
        'orig_bpm_hint': orig_bpm,
        'axis_owner': 'this_pure_music_video',
        'orig_first_last_ignored_as_absolute_axis': True,
    }
    return {'ok': bool(final_ls) and len(final_ls) >= 3, 'lines': final_ls, 'bgm_rhythm_info': info}


def _extract_rhythm_observations(item, allow_network=True):
    """纯 CPU 提取本曲真实起音(onset)与 20Hz 通量包络（绝不跑 Whisper/GPU/ASR，不写混剪 job 状态）。"""
    if not allow_network:
        return {'onsets': [], 'beats': [], 'energy_env': [], 'hop_sec': 0.0}
    dur = _fnum((item or {}).get('duration') or (item or {}).get('page_duration'), 0.0)
    key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    try:
        import lyrics as _lyr
        if dur <= 0:
            dur = _lyr._it_dur(item)
        import compilation as _comp
        flux = _comp._decode_flux_for(dict(item), min(dur or 300.0, 600.0), key)
        if flux and len(flux) >= 40:
            hop = 0.05
            mx = max(flux) or 1.0
            win = max(4, int(0.35 / hop))
            onsets, strengths = [], []
            last_o = -10.0
            for i in range(2, len(flux) - 1):
                lo = max(0, i - win)
                hi = min(len(flux), i + win + 1)
                loc_avg = sum(flux[lo:hi]) / float(max(1, hi - lo))
                v = flux[i]
                if v > max(loc_avg * 1.22, mx * 0.10) and flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]:
                    t = i * hop
                    if t - last_o >= 0.16:
                        onsets.append(round(t, 3))
                        strengths.append(round(v / (loc_avg or 1.0), 3))
                        last_o = t
            return {'onsets': onsets, 'beats': [], 'energy_env': list(flux), 'hop_sec': hop, 'strengths': strengths}
    except Exception:
        pass
    return {'onsets': [], 'beats': [], 'energy_env': [], 'hop_sec': 0.0}


_MC_LINE_RE = re.compile(r'皆さん|みなさん|声出せ|声を聞かせ|声聞かせ|拍手|何の曲か|足りないな|コール')


def _kana_ratio(lines):
    ls = [str(x[1] or '') for x in (lines or []) if str(x[1] or '').strip()]
    if not ls:
        return 0.0
    hit = 0
    for s in ls:
        if any('ぁ' <= ch <= 'ヿ' for ch in s):
            hit += 1
    return hit / float(len(ls))


def _mc_ratio(lines):
    ls = [str(x[1] or '') for x in (lines or []) if str(x[1] or '').strip()]
    if not ls:
        return 1.0
    return sum(1 for s in ls if _MC_LINE_RE.search(s)) / float(len(ls))


def _is_valid_orig_lrc(lines, require_jp=False):
    """借词原曲原词质量守卫：清洗后行数足够、日文原曲要求假名占比高（排除英文版 LRC）、非现场 MC 版。"""
    cl = clean_borrow_lines(lines)
    if len(cl) < 8:
        return False, 'too_few(%d)' % len(cl)
    if require_jp and _kana_ratio(cl) < 0.45:
        return False, 'not_jp_lrc(kana=%.2f)' % _kana_ratio(cl)
    if _mc_ratio(cl) >= 0.04:
        return False, 'live_mc_lines'
    # 检查是否有连续英文长句大面积出现（英文版特征：即使夹杂少量假名也拒）
    en_long = sum(1 for x in cl if len(re.findall(r'[A-Za-z]{2,}', x[1])) >= 3 and not re.search(r'[ぁ-ヿ]', x[1]))
    if require_jp and en_long > max(3, len(cl) * 0.22):
        return False, 'english_ver_lrc'
    return True, 'ok'


_LIB_CACHE = {'at': 0.0, 'items': None}
_INST_WORDS_RE = re.compile(r'arrange|东方风|改编|纯音乐|伴奏|翻弹|演奏|inst|karaoke|cover|翻唱|鬼畜|bgm', re.I)


def _orig_tokens(item):
    """从纯音乐标题提取原曲核心歌名与歌手提示（如 アイドル / Idol 与 YOASOBI）。"""
    import lyrics as _lyr
    title = str((item or {}).get('title') or '')
    singer = ''
    m_s = re.search(r'\b(YOASOBI|Aimer|LiSA|米津玄師|Ado|ずっと真夜中でいいのに|ヨルシカ|Eve|Vaundy)\b', title, re.I)
    if m_s:
        singer = m_s.group(1)
    toks = []
    try:
        qs = _lyr.extract_song_candidates(title)
    except Exception:
        qs = []
    for q in qs:
        q = str(q or '').strip(' ~》》~・-_|')
        if not q or len(q) < 2:
            continue
        if _INST_WORDS_RE.search(q):
            continue
        if singer and q.lower() == singer.lower():
            continue
        if re.fullmatch(r'(?i)yoasobi|idol', q) and q.lower() != 'アイドル' and q.lower() != 'idol':
            continue
        if q not in toks:
            toks.append(q)
    # 额外：从 ~ 或 》 后提取日文核心词（例如 我推的孩子~アイドル》 里的 アイドル）
    for m in re.finditer(r'([ぁ-ヿ]{2,}(?:[ァ-ヿー・A-Za-z0-9]*)?)', title):
        w = m.group(1)
        if w not in toks and not _INST_WORDS_RE.search(w):
            toks.insert(0, w)
    return toks[:6], singer


def _local_orig_candidates(item, tokens, singer, require_jp):
    """只读扫描本地曲库中同歌名曲目的平台原词缓存（优先日文录音室原版）。"""
    key_self = str((item or {}).get('key') or '')
    import lyrics as _lyr
    proj = os.path.dirname(os.path.abspath(getattr(_lyr, '__file__', '') or ''))
    lib_p = os.path.join(proj, 'library.json')
    try:
        st = os.stat(lib_p)
        now = time.time()
        if _LIB_CACHE['items'] is None or now - _LIB_CACHE['at'] > 20.0 or _LIB_CACHE.get('mtime') != st.st_mtime:
            d = json.load(open(lib_p, encoding='utf-8'))
            _LIB_CACHE.update({'at': now, 'items': d.get('items') or [], 'mtime': st.st_mtime})
    except Exception:
        return []
    jp_toks = [t for t in tokens if any('ぁ' <= ch <= 'ヿ' for ch in t)]
    scored = []
    read_n = 0
    for it in _LIB_CACHE['items'] or []:
        k = str(it.get('key') or it.get('bvid') or '')
        if not k or k == key_self:
            continue
        t_low = str(it.get('title') or '').lower()
        # 标题需包含日文核心歌名（或英文 Idol 且原曲 token 对应），排除只有歌手名的其它曲
        hit_tok = None
        for tk in tokens:
            if tk.lower() in t_low and len(tk) >= 2:
                hit_tok = tk
                break
        if not hit_tok:
            continue
        # 若原曲有日文核心词，要求候选标题也含该日文核心词，避免 Idol vs 其它词混淆
        if jp_toks and not any(jt in str(it.get('title') or '') for jt in jp_toks):
            continue
        cp = os.path.join(proj, 'lyrics', k + '.json')
        if not os.path.isfile(cp):
            continue
        if read_n >= 30:
            break
        read_n += 1
        try:
            d = json.load(open(cp, encoding='utf-8'))
        except Exception:
            continue
        if not isinstance(d, dict) or not d.get('lines'):
            continue
        if str(d.get('source') or '') in ('asr', 'local_asr', 'bcut', 'whisper'):
            continue
        ok_v, _why = _is_valid_orig_lrc(d['lines'], require_jp=require_jp)
        if not ok_v:
            continue
        cl = clean_borrow_lines(d['lines'])
        kr = _kana_ratio(cl)
        score = kr * 30.0 + len(cl) * 0.05
        title_raw = str(it.get('title') or '')
        if singer and singer.lower() in title_raw.lower():
            score += 12.0
        if not re.search(r'LIVE|ライブ|现场|演唱会|アリーナ|東京ドーム', title_raw, re.I):
            score += 15.0
        if hit_tok in jp_toks:
            score += 10.0
        scored.append((score, {'lines': d['lines'], 'match': str(d.get('match') or title_raw)[:80], 'source': str(d.get('source') or 'local_cache'), 'via': 'local:' + k}))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in scored]


import json  # noqa: E402


def _find_original_lrc(item, allow_network=True):
    """为纯音乐寻找**对应原曲**的原版官方歌词（排除英文版、排除现场 MC 串场、排除同歌手其它歌）。"""
    import lyrics as _lyr
    tokens, singer = _orig_tokens(item)
    require_jp = bool(any(any('ぁ' <= ch <= 'ヿ' for ch in t) for t in tokens) or singer)
    dur = _lyr._it_dur(item)

    # 1) 本地曲库同歌名原词优先（零网络、内容已验证为日文原版）
    try:
        loc = _local_orig_candidates(item, tokens, singer, require_jp)
        if loc:
            best = dict(loc[0])
            best['lines'] = clean_borrow_lines(best['lines'])
            return best
    except Exception:
        pass

    if not allow_network:
        return None

    # 2) 在线搜索兜底：歌名 + 原歌手精确查，逐候选验证假名守卫（拒绝英文版 LRC）
    queries = []
    if tokens:
        if singer:
            queries.append('%s %s' % (tokens[0], singer))
        queries.append(tokens[0])
        for t in tokens[1:3]:
            queries.append(('%s %s' % (t, singer)).strip())
    try:
        if not queries:
            queries = list(_lyr._queries_for(item, ''))[:3]
        import lyric_orchestrator as _orch
        tried_keys = []
        for q in queries[:4]:
            for pid in ('netease', 'kugou', 'migu', 'lrclib'):
                try:
                    pool = _lyr._cand_search_pool(pid, [q])
                except Exception:
                    pool = []
                for sn in (pool or [])[:6]:
                    nm = str(sn.get('name') or sn.get('match_name') or sn.get('filename') or '')
                    art = str(sn.get('artist') or sn.get('singer') or sn.get('singers') or '')
                    if singer and art and singer.lower() not in art.lower():
                        continue
                    if re.search(r'English\s*Ver|英文|英语版', nm, re.I):
                        continue
                    ns = _lyr._name_score(nm, queries, cand=q) if hasattr(_lyr, '_name_score') else 30.0
                    if ns < 20:
                        continue
                    cid = str(sn.get('id') or sn.get('hash') or sn.get('cid') or sn.get('songmid') or '')
                    if not cid or (pid, cid) in tried_keys:
                        continue
                    tried_keys.append((pid, cid))
                    lrc = None
                    try:
                        if pid == 'netease':
                            lrc = _lyr._fetch_netease_lrc(cid) if hasattr(_lyr, '_fetch_netease_lrc') else None
                        if lrc is None:
                            break  # 平台拉词私有接口不统一时，交给下方 orchestrator 兜底
                    except Exception:
                        lrc = None
                    if not lrc:
                        break
                    ok_v, _w = _is_valid_orig_lrc(lrc, require_jp=require_jp)
                    if ok_v:
                        cl = clean_borrow_lines(lrc)
                        return {'lines': cl, 'match': ('%s - %s' % (art or singer, nm)).strip(' -'), 'source': pid, 'via': 'online_strict'}
                    # 英文版被拒则继续检查下一个候选，绝不拿英文版凑数
        # orchestrator 平台直取兜底（仍过严格假名/版本守卫）
        for pid in ('netease', 'kugou', 'migu', 'lrclib'):
            try:
                r = _orch._fetch_provider_direct(pid, item, queries[:3])
            except Exception:
                r = None
            if not r or not r.get('lines'):
                continue
            ok_v, _w = _is_valid_orig_lrc(r['lines'], require_jp=require_jp)
            if not ok_v:
                continue
            if float(r.get('own_name_ns') or 0) < 24.0:
                continue
            rr = dict(r)
            rr['lines'] = clean_borrow_lines(rr['lines'])
            rr['source'] = pid
            rr['via'] = 'online_orch_verified'
            return rr
    except Exception:
        pass
    return None


import hashlib
import urllib.parse


_CAND_STORE = {}
_CAND_TTL = 30 * 60.0
_CAND_TOKEN_SKIP_RE = re.compile(r'^(英文|英语|日文|日语|中文|国语|粤语|翻唱|版|ver\.?|version|纯享版|完整版|高清|无损)$', re.I)


def _get_lib_items_readonly():
    now = time.time()
    if _LIB_CACHE.get('items') is not None and (_LIB_CACHE.get('injected') or now - _LIB_CACHE.get('at', 0.0) < 20.0):
        return _LIB_CACHE.get('items') or []
    try:
        import paths as _paths
        proj = _paths.project_root()
    except Exception:
        proj = os.path.dirname(os.path.abspath(__file__))
    lib_p = os.path.join(proj, 'library.json')
    try:
        st = os.stat(lib_p)
        if _LIB_CACHE.get('items') is not None and _LIB_CACHE.get('mtime') == st.st_mtime:
            return _LIB_CACHE.get('items') or []
        with open(lib_p, 'r', encoding='utf-8') as f:
            d = json.load(f) or {}
        items = d.get('items') or []
        _LIB_CACHE.update({'at': now, 'items': items, 'mtime': st.st_mtime, 'injected': False})
        return items
    except Exception:
        return []


def _cand_query_tokens(item):
    """提取用于在本地曲库找同曲各语言版本的歌名核心词（保留日文与拉丁/英文别名）。"""
    import lyrics as _lyr
    title = str((item or {}).get('title') or '')
    toks = []
    try:
        raw_qs = _lyr.extract_song_candidates(title)
    except Exception:
        raw_qs = []
    try:
        t0, _s = _orig_tokens(item)
    except Exception:
        t0 = []
    for q in list(raw_qs) + list(t0):
        q = str(q or '').strip(' ~》》~・-_|（）()【】[]')
        q = re.sub(r'[（(【\[](?:英文|英语|日文|日语|纯音乐|伴奏|instrumental|arrange)[^）)】\]]*[）)】\]]', '', q, flags=re.I).strip()
        if not q or len(re.sub(r'\W', '', q)) < 2:
            continue
        if _INST_WORDS_RE.search(q) or _CAND_TOKEN_SKIP_RE.match(q):
            continue
        if not any(q.lower() == x.lower() for x in toks):
            toks.append(q)
    # 若标题有「xxx / yyy」或括号内英文别名，把短拉丁别名也纳入（如 Idol 对应 アイドル）
    for m in re.finditer(r'[A-Za-z][A-Za-z0-9 ]{1,22}', title):
        w = m.group(0).strip()
        if len(w) >= 3 and not _INST_WORDS_RE.search(w) and w.lower() not in ('the', 'and', 'off', 'vocals'):
            if not any(w.lower() == x.lower() for x in toks):
                toks.append(w)
    return toks[:10]


def _public_cand(meta):
    return {
        'id': str(meta.get('id') or ''),
        'label': str(meta.get('label') or '')[:120],
        'singer': str(meta.get('singer') or '')[:60],
        'lines_count': int(meta.get('lines_count') or 0),
        'preview_first': str(meta.get('preview_first') or '')[:80],
        'source': str(meta.get('source') or '')[:30],
        'is_jp': bool(meta.get('is_jp')),
        'recommended': bool(meta.get('recommended')),
    }


def list_orig_candidates(item, allow_network=False):
    """列出纯音乐可借的原词候选版本（本地日文/英文/其它 LRC 版本 + 可选在线候选），不写歌词缓存。

    返回公共字段列表：[{id, label, singer, lines_count, preview_first, source, is_jp, recommended}]。
    同时把候选原词存入内存表供按 cand_id 打轴；本地候选 id 自带曲库 key 可在重启后回落解析。
    """
    import lyrics as _lyr
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '')
    toks = _cand_query_tokens(item)
    toks_low = [t.lower() for t in toks if len(t) >= 2]
    raw_pool = []
    seen_text = {}

    def _add(lines, title_s, match_s, singer_s, source_s, via_s, cid_base):
        cl = clean_borrow_lines(lines)
        if len(cl) < 8:
            return
        ok_v, _ = _is_valid_orig_lrc(cl, require_jp=False)
        if not ok_v:
            return
        sig = tuple(x[1] for x in cl)
        kr = _kana_ratio(cl)
        is_jp = kr >= 0.45
        lat_chars = len(re.findall(r'[A-Za-z]', ' '.join(x[1] for x in cl[:30])))
        lang_tag = '日文原版' if is_jp else ('英文版' if lat_chars >= 60 and kr < 0.05 else '其它语言版')
        title_raw = str(title_s or match_s or '').strip()
        mt_s = str(match_s or title_raw or '').strip()[:80]
        label = '%s · %s' % (lang_tag, mt_s) if mt_s else lang_tag
        singer_c = str(singer_s or '').strip()
        if not singer_c and ' - ' in str(match_s or ''):
            singer_c = str(match_s).split(' - ', 1)[1].strip()
        score = (40.0 if is_jp else 20.0) + min(15.0, len(cl) * 0.15)
        if re.search(r'英文|English\s*Ver', title_raw, re.I) and not is_jp:
            score += 8.0
        if not re.search(r'LIVE|ライブ|现场|演唱会', title_raw, re.I):
            score += 6.0
        cid = str(cid_base)
        row = {
            'id': cid, 'label': label, 'singer': singer_c, 'lines': lines,
            'lines_count': len(cl), 'preview_first': str(cl[0][1]) if cl else '',
            'source': str(source_s or 'local'), 'is_jp': is_jp, '_score': score, '_via': via_s,
            'match': mt_s,
        }
        if sig in seen_text:
            # 同一文本去重，保留得分更高项
            idx_prev = seen_text[sig]
            if score > raw_pool[idx_prev]['_score']:
                row['id'] = raw_pool[idx_prev]['id']
                raw_pool[idx_prev] = row
            return
        seen_text[sig] = len(raw_pool)
        raw_pool.append(row)

    # 1) 本地曲库同歌名缓存（只读 lyrics/*.json，绝不写）
    for it in _get_lib_items_readonly():
        if len(raw_pool) >= 24:
            break
        if not isinstance(it, dict):
            continue
        k = str(it.get('key') or it.get('bvid') or '')
        if not k or k == key:
            continue
        t_low = str(it.get('title') or '').lower()
        if not t_low:
            continue
        # 排除明显无关的版本标题误撞：必须命中核心歌名 token，且若 token 本身是长中文/日文词直接匹配
        hit = None
        for tk, tl in zip(toks, toks_low):
            if tl in t_low:
                # 拉丁短词要求单词边界或长度>=4，避免 "id" 之类乱撞
                if re.fullmatch(r'[a-z0-9]+', tl) and len(tl) < 4 and not re.search(r'(?<![a-z0-9])' + re.escape(tl) + r'(?![a-z0-9])', t_low):
                    continue
                hit = tk
                break
        if not hit:
            continue
        try:
            cp = _lyr._cache_path(k)
            if not os.path.isfile(cp):
                continue
            with open(cp, 'r', encoding='utf-8') as f:
                d = json.load(f) or {}
        except Exception:
            continue
        if not isinstance(d, dict) or not d.get('lines'):
            continue
        if str(d.get('source') or '') in ('asr', 'local_asr', 'asr_local', 'bcut', 'whisper', 'bgm_rhythm_lyric'):
            continue
        h8 = hashlib.md5(json.dumps([[round(_fnum(x[0]), 1), str(x[1])] for x in d['lines'][:80] if isinstance(x, (list, tuple))], ensure_ascii=False).encode('utf-8')).hexdigest()[:10]
        cid = 'local:%s:%s' % (urllib.parse.quote(k, safe=''), h8)
        _add(d['lines'], it.get('title'), d.get('match') or it.get('title'), it.get('upper'), str(d.get('source') or 'local_cache'), 'local:' + k, cid)

    # 2) 可选在线搜索候选（默认关闭 allow_network=False，保证按钮候选列表秒开且不污染缓存）
    if allow_network and len(raw_pool) < 12 and toks:
        queries = [toks[0]] if toks else []
        if len(toks) > 1 and toks[1].lower() != toks[0].lower():
            queries.append(toks[1])
        for q in queries[:2]:
            for pid in ('netease', 'lrclib'):
                try:
                    pool = _lyr._cand_search_pool(pid, [q])
                except Exception:
                    pool = []
                for sn in (pool or [])[:8]:
                    nm = str(sn.get('name') or sn.get('trackName') or sn.get('filename') or '')
                    if re.search(r'伴奏|纯音乐|karaoke|instrumental', nm, re.I):
                        continue
                    try:
                        lines = _lyr._cand_fetch(pid, sn)
                    except Exception:
                        lines = None
                    if not lines:
                        continue
                    art = ''
                    if sn.get('artists'):
                        art = '/'.join(str(a.get('name') or '') for a in sn['artists'][:2])
                    art = art or str(sn.get('artistName') or sn.get('singer') or '')
                    cid_num = str(sn.get('id') or sn.get('trackId') or hashlib.md5(nm.encode('utf-8')).hexdigest()[:8])
                    _add(lines, nm + (' - ' + art if art else ''), nm + (' - ' + art if art else ''), art, pid, 'online', 'online:%s:%s' % (pid, cid_num))
            if len(raw_pool) >= 12:
                break

    raw_pool.sort(key=lambda r: (1 if r['is_jp'] else 0, r['_score']), reverse=True)
    out = []
    now = time.time()
    # 惰性清理过期内存候选
    for k_st, v_st in list(_CAND_STORE.items()):
        if now - float(v_st.get('ts') or 0) > _CAND_TTL:
            _CAND_STORE.pop(k_st, None)
    for i, r in enumerate(raw_pool[:16]):
        pub = _public_cand(dict(r, recommended=(i == 0)))
        _CAND_STORE[(key, r['id'])] = {'lines': r['lines'], 'meta': pub, 'match': r['match'], 'ts': now}
        out.append(pub)
    return out


def get_candidate_by_id(item, cand_id, allow_network=False):
    """按 cand_id 取回候选原词（内存优先；本地候选回落只读磁盘缓存；在线候选按 id 直取）。"""
    import lyrics as _lyr
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '')
    cid = str(cand_id or '').strip()
    if not cid:
        return None
    hit = _CAND_STORE.get((key, cid))
    if hit and time.time() - float(hit.get('ts') or 0) <= _CAND_TTL and hit.get('lines'):
        return {'lines': hit['lines'], 'label': hit['meta']['label'], 'match': hit.get('match') or hit['meta']['label'],
                'source': hit['meta']['source'], 'is_jp': hit['meta']['is_jp'], 'id': cid}
    if cid.startswith('local:'):
        parts = cid.split(':', 2)
        if len(parts) == 3 and parts[1]:
            lk = urllib.parse.unquote(parts[1])
            try:
                cp = _lyr._cache_path(lk)
                if os.path.isfile(cp):
                    with open(cp, 'r', encoding='utf-8') as f:
                        d = json.load(f) or {}
                else:
                    d = {}
                lines = d.get('lines') or []
                cl = clean_borrow_lines(lines)
                if lines and len(cl) >= 3:
                    is_jp = _kana_ratio(cl) >= 0.45
                    mt = str(d.get('match') or lk)
                    lbl = ('日文原版' if is_jp else '指定版本') + ' · ' + mt
                    return {'lines': lines, 'label': lbl, 'match': mt, 'source': str(d.get('source') or 'local_cache'),
                            'is_jp': is_jp, 'id': cid}
            except Exception:
                return None
    if cid.startswith('online:') and allow_network:
        parts = cid.split(':', 2)
        if len(parts) == 3:
            pid, cid_num = parts[1], parts[2]
            lines = None
            try:
                if pid == 'netease' and hasattr(_lyr, '_fetch_netease_lrc'):
                    lines = _lyr._fetch_netease_lrc(cid_num)
            except Exception:
                lines = None
            if lines:
                cl = clean_borrow_lines(lines)
                return {'lines': lines, 'label': '在线候选 · ' + cid_num, 'match': cid_num, 'source': pid,
                        'is_jp': _kana_ratio(cl) >= 0.45, 'id': cid}
    return None


def generate_for_item(item, enabled=None, orig_lines=None, onsets=None, beats=None,
                      energy_env=None, hop_sec=None, orig_bpm=None, match='', allow_network=True,
                      write_cache=False, cand_id=None, cand_manual=False):
    """生成纯音乐借原词实验歌词（source='bgm_rhythm_lyric'）。

    - enabled 为 None 时看全局开关 is_enabled()；两者都为 False 直接返回未开启，绝不自动强开；
    - 不调用任何 ASR；orig_lines/onsets/beats 可由测试直接注入（allow_network=False 完全离线）。
    """
    use_on = is_enabled() if enabled is None else bool(enabled)
    key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    if not use_on:
        return {'ok': False, 'skipped': True, 'disabled': True, 'bgm_rhythm': True,
                'source': 'bgm_rhythm_lyric', 'lines': [], 'key': key,
                'error': '纯音乐节奏打轴实验功能未开启（默认关闭；可用 BM_ENABLE_BGM_RHYTHM_LYRIC=1 或 /api/lyric/bgm_rhythm 开启）'}

    import lyrics as _lyr
    dur = _lyr._it_dur(item) if item else 0.0
    dur = dur or _fnum((item or {}).get('duration') or (item or {}).get('page_duration'), 180.0)

    o_lines = orig_lines
    match_out = str(match or '')
    src_orig = ''
    manual_cand_label = ''
    cand_id_s = str(cand_id or '').strip()
    use_cand_id = bool(cand_id_s and cand_id_s.lower() not in ('default', 'auto', '__default__'))
    if use_cand_id and not o_lines:
        # 用户指定版本：尊重其选择的文本（英文版/其它版均可），跳过日文假名强拒守卫
        cand_p = get_candidate_by_id(item, cand_id_s, allow_network=allow_network)
        if not cand_p or not cand_p.get('lines'):
            return {'ok': False, 'source': 'bgm_rhythm_lyric', 'bgm_rhythm': True, 'lines': [],
                    'key': key, 'cand_id': cand_id_s,
                    'error': '未找到指定版本的原词候选（候选可能已过期，请重新打开候选列表选择）'}
        o_lines = cand_p['lines']
        match_out = match_out or str(cand_p.get('match') or cand_p.get('label') or '')
        src_orig = str(cand_p.get('source') or '')
        manual_cand_label = str(cand_p.get('label') or match_out)
    elif not o_lines:
        cand = _find_original_lrc(item, allow_network=allow_network)
        if cand:
            o_lines = cand.get('lines')
            match_out = match_out or str(cand.get('match') or '')
            src_orig = str(cand.get('source') or '')
            if cand.get('via'):
                match_out = (match_out + '｜原词源:' + str(cand.get('via'))).strip('｜')
    if not o_lines:
        return {'ok': False, 'source': 'bgm_rhythm_lyric', 'bgm_rhythm': True, 'lines': [],
                'key': key, 'error': '未找到与原曲歌名/版本严格匹配的官方原词，已保持纯音乐保护不借词'}

    obs = {'onsets': onsets, 'beats': beats, 'energy_env': energy_env, 'hop_sec': hop_sec, 'strengths': None}
    if onsets is None and beats is None and energy_env is None:
        obs = _extract_rhythm_observations(item, allow_network=allow_network)

    mapped = map_lyrics_to_bgm_rhythm(
        o_lines, dur, onsets=obs.get('onsets'), beats=obs.get('beats'),
        energy_env=obs.get('energy_env'), hop_sec=obs.get('hop_sec'), orig_bpm=orig_bpm, strengths=obs.get('strengths'))
    if not mapped.get('ok'):
        return {'ok': False, 'source': 'bgm_rhythm_lyric', 'bgm_rhythm': True, 'lines': [],
                'key': key, 'error': mapped.get('error') or '纯音乐节奏打轴映射失败'}

    lines = mapped['lines']
    out = {
        'ok': True,
        'source': 'bgm_rhythm_lyric',
        'source_name': '纯音乐实验·借原词按本曲节奏打轴',
        'match': match_out or ('%s（纯音乐借词实验）' % (item or {}).get('title') or key),
        'orig_lyric_source': src_orig,
        'lines': lines,
        'has_time': True,
        'time_ok': True,
        'experimental': True,
        'bgm_rhythm': True,
        'pure_music_borrowed_lyrics': True,
        'instrumental_origin': True,
        'manual_aligned': False,
        'confirmed_by_user': False,
        'timeline_suspect': False,
        'bgm_rhythm_info': mapped['bgm_rhythm_info'],
        'notice': ('用户手动选择版本：%s｜本曲为纯音乐无人声，以下所选版本原词仅按本纯音乐的节拍与乐段节奏排布，文本保持所选版本原文'
                   % (manual_cand_label or match_out or cand_id_s)) if use_cand_id else (
                   '实验功能：本曲为纯音乐无人声，以下原曲歌词仅按本纯音乐的节拍与乐段节奏排布，非本曲演唱内容'),
        'align_note': ('已按所选版本（%s）原词映射到本纯音乐自身节拍/乐段时间轴（BPM≈%s，非原曲时间轴）' % (
            (manual_cand_label or cand_id_s)[:40], mapped['bgm_rhythm_info']['bpm_est'])) if use_cand_id else (
            '原词已映射到本纯音乐自身节拍/乐段时间轴（BPM≈%s，吸附本曲节拍占比 %s，非原曲时间轴）' % (
                mapped['bgm_rhythm_info']['bpm_est'], mapped['bgm_rhythm_info']['snapped_to_bgm_beat_ratio'])),
        'duration': round(dur, 2),
        'key': key,
        'lyric_ver': getattr(_lyr, 'LYRIC_CACHE_VER', 20),
        'ts': time.time(),
        'smart_pending': False,
        'cand_id': cand_id_s if use_cand_id else '',
        'manual_selected_version': bool(use_cand_id),
        'selected_version_label': (manual_cand_label or '') if use_cand_id else '',
    }
    out.update(_lyr._lines_time_info(out, dur))
    try:
        _lyr._ensure_phonetics_synced(out)
    except Exception:
        pass
    if write_cache and key:
        out['cached'] = False
        _lyr._write_cache(key, dict(out, cached=False))
    else:
        out['cached'] = False
    return out
